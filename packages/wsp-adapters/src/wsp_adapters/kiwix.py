"""``kiwix-opds`` adapter: every ZIM in the Kiwix catalog (PLAN §6.2).

Discovery reads the OPDS v2 catalog, which lists only the newest file of each book and flavour.
The registry selects books with ``access.selector``::

    selector: {name: wikipedia_en_all, flavour: maxi}          # one book
    selector: {names: [ifixit_en_all, wikibooks_en_all]}       # a bundle of books
    selector: {category: stack_exchange, lang: eng}            # every book in a category

Without ``flavour`` one file per book is kept, preferring ``maxi``, then the unflavoured build,
then ``nopic``, ``mini`` and ``nodet``. ``ReleaseRef.version`` is the newest ZIM date in the
selection (``YYYY-MM``).

**Kiwix's own hosts refuse robots since October 2026** (``library.kiwix.org``'s catalog moved to
``opds.library.kiwix.org`` and ``download.kiwix.org``: ``Disallow: /``). The installed adapter
(:class:`KiwixMirrorAdapter`, the ``kiwix-opds`` entry point) therefore lists the ZIMs from an
official mirror (``ftp.fau.de/kiwix``, which carries every directory) and downloads from the mirrors;
the SHA-256 of a file comes only from a ``<file>.sha256`` that is Kiwix's own: one the owner saved by
hand from ``download.kiwix.org`` (owner decision 2026-10-26), or one recorded in the vault manifest
when the file was first downloaded from Kiwix. A newer ZIM whose checksum nobody has saved yet is not
taken: the newest verifiable one is, and the newer one's ``.sha256`` link is offered on the owner's
daily manual page (``wsp_cli.manual``, ``kind: kiwix-checksums``). The catalog path below stays for
the day Kiwix lets robots read it again.

Checksums come from the ``<file>.sha256`` published next to each ZIM. ``plan`` additionally
resolves the ``.meta4`` metalink of every file that will actually be downloaded: it gives the
exact size (the catalog rounds up to KiB), MD5/SHA-1, and the mirror list. The metalink URL is
``RemoteFile.metalink`` so a fetcher can use its per-piece SHA-1 hashes; ``RemoteFile.mirrors`` holds
only full URLs of byte-identical copies.
"""

from __future__ import annotations

import hashlib
import itertools
import logging
import os
import re
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

from libzim.reader import Archive

from wsp_adapters import zimscan
from wsp_adapters._common import (
    DocRow,
    IncompleteGenerationError,
    WorkerPool,
    access,
    doc_from_row,
    doc_row,
    earlier_generations,
    fetch_all,
    holder_of,
    parse_checksum_file,
    plan_missing,
    str_list,
    upstream_dir,
    verify_file,
    workers_for,
)
from wsp_adapters.doccollection.adapter import DEFAULT_PDF_MAX_PAGES, pdf_text
from wsp_adapters.entries import Entry, Redirect
from wsp_adapters.html_text import html_to_text
from wsp_core import fcc, mindtouch, nautilus, youtubezim
from wsp_core.errors import FetchError, OwnerActionRequiredError
from wsp_core.ids import content_hash, make_doc_id
from wsp_core.listing import JunkRule, is_bot_wall_page, prefixes_books, rules_stamp, skip_paths
from wsp_core.metalink import parse_metalink
from wsp_core.model import (
    Checksum,
    DocRecord,
    FetchPlan,
    FetchResult,
    Generation,
    ReleaseRef,
    RemoteFile,
    SourceSpec,
    Verdict,
)
from wsp_core.ports import Ctx, Fetcher
from wsp_core.titles import repaired_title

log = logging.getLogger(__name__)

CATALOG_URL = "https://library.kiwix.org/catalog/v2/entries"
ZIM_FORMAT = "zim"
DEFAULT_MIRRORS = ("https://mirror.download.kiwix.org/",)
FLAVOUR_PREFERENCE = ("maxi", "", "nopic", "mini", "nodet")
_PAGE_SIZE = 500

_ATOM = "{http://www.w3.org/2005/Atom}"
_DC = "{http://purl.org/dc/terms/}"
_ACQUISITION = "http://opds-spec.org/acquisition/open-access"
_ZIM_DATE_RE = re.compile(r"_(\d{4}-\d{2})([a-z]?)\.zim$")  # "_2026-07", "_2026-07a" (a re-release)
# ISO 639-3 (ZIM metadata) to the ISO 639-1 codes used in DocRecord.lang, for common languages.
_LANG3TO1 = {
    "ara": "ar", "ben": "bn", "ceb": "ceb", "ces": "cs", "dan": "da", "deu": "de", "ell": "el",
    "eng": "en", "fas": "fa", "fin": "fi", "fra": "fr", "heb": "he", "hin": "hi", "hun": "hu",
    "ind": "id", "ita": "it", "jpn": "ja", "kor": "ko", "nld": "nl", "nor": "no", "pol": "pl",
    "por": "pt", "ron": "ro", "rus": "ru", "spa": "es", "swe": "sv", "tha": "th", "tur": "tr",
    "ukr": "uk", "vie": "vi", "zho": "zh",
}  # fmt: skip
_LANGS1 = frozenset(_LANG3TO1.values())
# A translated page of a MediaWiki with the Translate extension: "SIRS/de" beside "SIRS"
_TRANSLATION = re.compile(r"(.+)/([a-z]{2,3}(?:-[a-z]{2,4})?)")
_HTML_LANG = re.compile(rb"<html\b[^>]*?\slang=[\"']?([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*)", re.I)


@dataclass(frozen=True, slots=True)
class OpdsEntry:
    """One book as listed in the Kiwix OPDS catalog."""

    name: str
    flavour: str
    category: str
    languages: tuple[str, ...]
    title: str
    issued: datetime | None
    meta4_url: str
    length: int | None
    tags: tuple[str, ...] = ()
    url: str = ""  # the file itself, when it was listed without a metalink (a mirror's directory)

    @property
    def file_url(self) -> str:
        return self.url or self.meta4_url.removesuffix(".meta4")

    @property
    def file_name(self) -> str:
        return self.file_url.rsplit("/", 1)[-1]

    @property
    def zim_date(self) -> str:
        match = _ZIM_DATE_RE.search(self.file_name)
        return match.group(1) if match else ""

    @property
    def release_date(self) -> str:
        """``zim_date`` with its re-release letter: ``2026-07a`` is a newer build than ``2026-07``."""
        match = _ZIM_DATE_RE.search(self.file_name)
        return match.group(1) + match.group(2) if match else ""


@dataclass(frozen=True, slots=True)
class Selector:
    """Catalog filter. A name may pin its own flavour as ``<name>@<flavour>`` (``wikipedia_de_all@nopic``),
    so one bundle can mix flavours (the multilingual plan, D15); ``flavour`` applies to the rest."""

    names: tuple[str, ...] = ()
    flavour: str | None = None
    category: str | None = None
    lang: str | None = None
    tag: str | None = None  # a catalog tag: DevDocs' 243 books have no category, only the "devdocs" tag
    pinned: Mapping[str, str] = field(default_factory=dict[str, str])  # name -> flavour

    @classmethod
    def from_spec(cls, spec: SourceSpec) -> Selector:
        raw = access(spec).get("selector")
        if not isinstance(raw, Mapping):
            raise ValueError(f"{spec.id}: kiwix-opds needs access.selector")
        sel: Mapping[str, object] = raw  # pyright: ignore[reportUnknownVariableType]
        raw_names = str_list(sel.get("name")) + str_list(sel.get("names"))
        names = tuple(n.split("@", 1)[0] for n in raw_names)
        pinned = {n.split("@", 1)[0]: n.split("@", 1)[1] for n in raw_names if "@" in n}
        flavour, category, lang, tag = (
            sel.get("flavour"),
            sel.get("category"),
            sel.get("lang"),
            sel.get("tag"),
        )
        if not names and category is None and tag is None:
            raise ValueError(f"{spec.id}: selector needs name, names, category or tag")
        return cls(
            names=names,
            flavour=None if flavour is None else str(flavour),
            category=None if category is None else str(category),
            lang=None if lang is None else str(lang),
            tag=None if tag is None else str(tag),
            pinned=pinned,
        )

    @property
    def single_book(self) -> bool:
        """True when the source is exactly one book, so native ids need no book prefix."""
        return len(self.names) == 1 and self.category is None and self.tag is None

    def queries(self) -> list[dict[str, str]]:
        base: dict[str, str] = {}
        if self.category is not None:
            base["category"] = self.category
        if self.lang is not None:
            base["lang"] = self.lang
        if self.tag is not None:
            base["tag"] = self.tag
        return [base | {"name": n} for n in self.names] if self.names else [base]

    def matches(self, entry: OpdsEntry) -> bool:
        if self.names and entry.name not in self.names:
            return False
        if entry.name in self.pinned:
            if entry.flavour != self.pinned[entry.name]:
                return False
        elif self.flavour is not None and entry.flavour != self.flavour:
            return False
        if self.category is not None and entry.category != self.category:
            return False
        if self.tag is not None and self.tag not in entry.tags:
            return False
        return self.lang is None or self.lang in entry.languages


def _text(elem: ET.Element, tag: str) -> str:
    found = elem.find(tag)
    return (found.text or "").strip() if found is not None else ""


def _parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def parse_opds(data: bytes) -> tuple[list[OpdsEntry], int]:
    """Parse one OPDS acquisition feed page into ``(entries, totalResults)``."""
    root = ET.fromstring(data)  # noqa: S314 - HTTPS catalog; stdlib expat rejects external entities
    entries: list[OpdsEntry] = []
    for e in root.iter(f"{_ATOM}entry"):
        link = next(
            (ln for ln in e.iter(f"{_ATOM}link") if ln.get("rel") == _ACQUISITION),
            None,
        )
        if link is None or not link.get("href"):
            continue
        length = link.get("length")
        entries.append(
            OpdsEntry(
                name=_text(e, f"{_ATOM}name"),
                flavour=_text(e, f"{_ATOM}flavour"),
                category=_text(e, f"{_ATOM}category"),
                languages=tuple(x for x in _text(e, f"{_ATOM}language").split(",") if x),
                title=_text(e, f"{_ATOM}title"),
                issued=_parse_dt(_text(e, f"{_DC}issued") or _text(e, f"{_ATOM}updated")),
                meta4_url=link.get("href", ""),
                length=int(length) if length and length.isdigit() else None,
                tags=tuple(t for t in _text(e, f"{_ATOM}tags").split(";") if t),
            )
        )
    total_text = _text(root, f"{_ATOM}totalResults")
    total = int(total_text) if total_text.isdigit() else len(entries)
    return entries, total


def select_entries(entries: Iterable[OpdsEntry], selector: Selector) -> list[OpdsEntry]:
    """Apply the selector and keep one file per book (newest; preferred flavour if unspecified)."""
    best: dict[str, OpdsEntry] = {}
    for entry in entries:
        if not selector.matches(entry):
            continue
        current = best.get(entry.name)
        if current is None or _rank(entry) < _rank(current):
            best[entry.name] = entry
    return sorted(best.values(), key=lambda x: x.name)


def _rank(entry: OpdsEntry) -> tuple[int, int, int]:
    """Lower is better: preferred flavour first, then the newest date."""
    flavour_rank = (
        FLAVOUR_PREFERENCE.index(entry.flavour)
        if entry.flavour in FLAVOUR_PREFERENCE
        else len(FLAVOUR_PREFERENCE)
    )
    return flavour_rank, -int(entry.zim_date.replace("-", "") or 0), _letter_rank(entry.release_date)


def _letter_rank(release_date: str) -> int:
    """Lower is newer: ``2026-07b`` before ``2026-07a`` before ``2026-07``."""
    letter = release_date[7:8]
    return -(ord(letter) - ord("a") + 1) if letter else 0


def _mirror_urls(file_url: str, bases: Sequence[str]) -> tuple[str, ...]:
    _, sep, rel = file_url.partition("/zim/")
    if not sep:
        return ()
    return tuple(f"{b.rstrip('/')}/zim/{rel}" for b in bases)


# --- release identity and content set (audit 2026-10-11 C1, H3) ------------------------------------

_BUNDLE_ID_RE = re.compile(r"^(?P<date>\d{4}-\d{2}[a-z]?)[-+](?P<digest>[0-9a-f]{8})$")
MAX_DROPPED_BOOKS = 2  # books a bundle may drop between two generations (content-set search bound)


def names_digest(names: Iterable[str]) -> str:
    """First 8 hex digits of the SHA-256 of the sorted file names, one per line."""
    return hashlib.sha256("\n".join(sorted(names)).encode()).hexdigest()[:8]


def release_version(names: Sequence[str], *, bundle: bool) -> str:
    """``ReleaseRef.version`` of a selection of ZIM files.

    A single book is its newest file's date with the re-release letter (``2026-07a``), so a
    re-release is a new version. A bundle is ``<newest date>+<names_digest>``: a re-release or an
    update of *any* book changes the file names and therefore the version (the newest date alone
    missed updates to every book but the newest), and the digest lets :func:`bundle_content`
    check a generation's content set against its id.
    """
    newest = max((d for n in names if (d := file_release_date(n))), default="0000-00")
    return f"{newest}+{names_digest(names)}" if bundle else newest


def file_release_date(file_name: str) -> str:
    """``..._2026-07a.zim`` -> ``2026-07a`` (``""`` when the name carries no date)."""
    m = _ZIM_DATE_RE.search(file_name)
    return m.group(1) + m.group(2) if m else ""


def book_key(file_name: str) -> str:
    """``wikipedia_en_all_maxi_2026-07a.zim`` -> ``wikipedia_en_all_maxi`` (book and flavour)."""
    return _ZIM_DATE_RE.sub("", file_name).removesuffix(".zim")


def _zims(generation_dir: Path) -> dict[str, Path]:
    up = upstream_dir(generation_dir)
    if not up.is_dir():
        return {}
    found: dict[str, Path] = {}
    for path in sorted(up.glob("*.zim"), key=lambda p: (file_release_date(p.name), p.name)):
        found[book_key(path.name)] = path  # the newest build of a book wins
    return found


def bundle_content(generation_dir: Path, *, single_book: bool = False) -> dict[str, Path]:
    """Every ZIM of a generation's release, by book key, in this generation or an earlier one.

    ``plan`` downloads only books the previous generation does not hold, so a bundle generation
    stores the new and changed books and reads the rest from earlier generations. The content set
    is built along the chain of the source's generations (directories with ``upstream/``) up to this
    one, in release order (:func:`~wsp_adapters._common.generation_order_key`): each generation's
    own files, plus its predecessor's content set for books it does not hold itself.
    When a generation id carries the bundle digest (:func:`release_version`), the set must
    reproduce it; books dropped from the bundle since the predecessor (at most
    :data:`MAX_DROPPED_BOOKS`) are found by search. A set that cannot be reproduced raises
    :class:`IncompleteGenerationError`: refining a wrong set would delete or resurrect documents.
    A single-book source's content is its newest generation's file (a flavour change replaces the
    book rather than adding one).
    """
    chain = earlier_generations(generation_dir)
    content: dict[str, Path] = {}
    for gen in [*chain, generation_dir]:
        content = _next_content(gen, content, single_book=single_book)
    return content


def _next_content(gen: Path, previous: Mapping[str, Path], *, single_book: bool) -> dict[str, Path]:
    own = _zims(gen)
    if single_book:
        if not own:
            return dict(previous)
        newest = max(own.values(), key=lambda p: (file_release_date(p.name), p.name))
        return {book_key(newest.name): newest}
    carried = {k: p for k, p in previous.items() if k not in own}
    m = _BUNDLE_ID_RE.match(gen.name)
    if m is None:  # a single book, or a bundle sealed before ids carried the digest: unverifiable
        return dict(sorted({**carried, **own}.items()))
    names = [p.name for p in own.values()]
    keys = sorted(carried)
    for drops in range(min(MAX_DROPPED_BOOKS, len(keys)) + 1):
        for dropped in itertools.combinations(keys, drops):
            kept = [carried[k].name for k in keys if k not in dropped]
            if names_digest([*names, *kept]) == m.group("digest"):
                gone = set(dropped)
                return dict(sorted({**{k: p for k, p in carried.items() if k not in gone}, **own}.items()))
    raise IncompleteGenerationError(
        f"{gen.name}: no set of its {len(own)} own and {len(carried)} carried ZIM(s) matches the "
        f"bundle digest {m.group('digest')} (a carried book is missing from earlier generations, or "
        f"more than {MAX_DROPPED_BOOKS} books were dropped at once)"
    )


def prefix_books(spec: SourceSpec) -> bool:
    """Whether native ids carry ``<book>/`` (audit 2026-10-11 H4).

    ``access.prefix_books`` pins it in the registry, so adding a book to a source never renames
    every id of the books it already had (millions of removals and additions in the diff). Without
    it the old rule holds: no prefix for a one-name selector, a prefix otherwise. Pin it for every
    Kiwix source: ``false`` for a single book, ``true`` for a bundle.
    """
    pinned = access(spec).get("prefix_books")
    if pinned is None:
        Selector.from_spec(spec)  # a source without a usable selector is refused here, as ever
    elif not isinstance(pinned, bool):
        raise ValueError(f"{spec.id}: access.prefix_books must be true or false")
    # Decided in wsp_core.listing, where the rule that reads these ids (JunkRule) decides it too.
    return prefixes_books(access(spec))


class KiwixOpdsAdapter:
    """Reference ``SourceAdapter`` for Kiwix ZIM files."""

    id = "kiwix-opds"

    def __init__(self, catalog_url: str = CATALOG_URL) -> None:
        self.catalog_url = catalog_url

    # --- discovery -------------------------------------------------------------------------------

    def catalog(self, ctx: Ctx, selector: Selector) -> list[OpdsEntry]:
        """Every catalog entry returned for the selector's queries (unfiltered, paginated)."""
        found: list[OpdsEntry] = []
        for query in selector.queries():
            start = 0
            while True:
                url = f"{self.catalog_url}?{urlencode(query | {'count': _PAGE_SIZE, 'start': start})}"
                page, total = parse_opds(ctx.fetcher.get_bytes(url))
                found.extend(page)
                start += len(page)
                if not page or start >= total:
                    break
        return found

    def discover(self, ctx: Ctx) -> Iterable[ReleaseRef]:
        spec = ctx.source
        selector = Selector.from_spec(spec)
        chosen = select_entries(self.catalog(ctx, selector), selector)
        if not chosen:
            return []
        mirrors = str_list(access(spec).get("mirrors")) or DEFAULT_MIRRORS
        files: list[RemoteFile] = []
        meta: dict[str, str] = {"books": ",".join(e.name for e in chosen)}
        for entry in chosen:
            sums = parse_checksum_file(
                ctx.fetcher.get_bytes(entry.file_url + ".sha256", max_bytes=64 * 1024).decode(),
                entry.file_name,
            )
            digest = sums.get(entry.file_name)
            files.append(
                RemoteFile(
                    url=entry.file_url,
                    name=entry.file_name,
                    size=None,  # the catalog length is rounded up to KiB; plan() fills the exact size
                    checksums=(Checksum("sha256", digest),) if digest else (),
                    mirrors=_mirror_urls(entry.file_url, mirrors),
                    metalink=entry.meta4_url,
                )
            )
            if entry.length is not None:
                meta[f"approx_size:{entry.file_name}"] = str(entry.length)
        issued = [e.issued for e in chosen if e.issued is not None]
        release = ReleaseRef(
            source_id=spec.id,
            version=release_version([e.file_name for e in chosen], bundle=not selector.single_book),
            published=max(issued) if issued else None,
            files=tuple(files),
            meta=meta,
            format=ZIM_FORMAT,
        )
        return [release]

    def upstream_checksums(self, ctx: Ctx, file_url: str) -> tuple[Checksum, ...]:
        """The SHA-256 Kiwix publishes next to a ZIM (``<file>.sha256``); empty if there is none."""
        name = file_url.rsplit("/", 1)[-1]
        try:
            data = ctx.fetcher.get_bytes(file_url + ".sha256", max_bytes=64 * 1024)
        except FetchError:
            return ()
        digest = parse_checksum_file(data.decode("utf-8", "replace"), name).get(name)
        return (Checksum("sha256", digest),) if digest else ()

    def plan(self, ctx: Ctx, have: Generation | None, want: ReleaseRef) -> FetchPlan:
        """Plan missing files and enrich each with its metalink (exact size, more hashes, mirrors)."""
        base = plan_missing(have, want)
        return FetchPlan(
            release=want,
            files=tuple(self._resolve(ctx, f, want) for f in base.files),
            previous_generation=base.previous_generation,
        )

    def _resolve(self, ctx: Ctx, remote: RemoteFile, release: ReleaseRef) -> RemoteFile:
        meta4_url = remote.metalink
        if meta4_url is None:
            return remote
        files = parse_metalink(ctx.fetcher.get_bytes(meta4_url))  # MetalinkError (a FetchError) if unusable
        link = next((f for f in files if f.name == remote.name), files[0])
        algs = {c.algorithm for c in remote.checksums}
        extra = tuple(c for c in link.checksums if c.algorithm not in algs and c.hexdigest)
        for c in link.checksums:
            for mine in remote.checksums:
                if c.algorithm == mine.algorithm and c.hexdigest != mine.hexdigest.lower():
                    raise ValueError(f"{remote.name}: metalink {c.algorithm} disagrees with .sha256")
        mirrors = tuple(dict.fromkeys((*link.mirror_urls(), *remote.mirrors)))
        return RemoteFile(
            url=remote.url,
            name=remote.name,
            size=link.size,
            checksums=remote.checksums + extra,
            mirrors=tuple(m for m in mirrors if m != remote.url),
            metalink=meta4_url,
        )

    def fetch(self, ctx: Ctx, plan: FetchPlan) -> Iterable[FetchResult]:
        return fetch_all(ctx, plan)

    def verify(self, ctx: Ctx, remote: RemoteFile, local: Path) -> Verdict:
        return verify_file(remote, local)

    # --- documents -------------------------------------------------------------------------------

    def documents(self, ctx: Ctx, generation_dir: Path) -> Iterator[DocRecord]:
        return (e for e in self.entries(ctx, generation_dir) if isinstance(e, DocRecord))

    def refine_stamp(self, spec: SourceSpec) -> str:
        """The rule a refine of ``spec`` runs under (:func:`refine_stamp`); the indexer seals it."""
        return refine_stamp(spec)

    def content(self, ctx: Ctx, generation_dir: Path) -> dict[str, Path]:
        """The generation's ZIMs by book key, in it or in earlier generations (:func:`bundle_content`)."""
        return bundle_content(generation_dir, single_book=Selector.from_spec(ctx.source).single_book)

    def depends_on(self, ctx: Ctx, generation_dir: Path) -> frozenset[str]:
        """Earlier generations holding ZIMs this generation reads (``GenerationDependencies``)."""
        holders = {holder_of(p) for p in self.content(ctx, generation_dir).values()}
        return frozenset(holders - {generation_dir.name})

    def entries(self, ctx: Ctx, generation_dir: Path) -> Iterator[Entry]:
        spec = ctx.source
        prefix = prefix_books(spec)
        zims = self.content(ctx, generation_dir)
        if not prefix and len(zims) > 1:
            raise ValueError(
                f"{spec.id}: access.prefix_books is false but the generation holds {len(zims)} books "
                "(their ids would collide); pin prefix_books: true for a bundle"
            )
        with WorkerPool(workers_for(spec)) as pool:
            for _, zim in sorted(zims.items()):
                params = zim_params(zim, spec.id, spec.license, prefix, skip_pattern(spec))
                yield from read_zim(zim, params, workdir=ctx.workdir, pool=pool)


# --- the official mirrors (Kiwix's own hosts refuse robots, 2026-10) ---------------------------------

LISTING_BASE = "https://ftp.fau.de/kiwix/"
"""An official Kiwix mirror that carries every directory (robots.txt disallows only ``/cgi-bin/``)."""
MIRROR_BASES = ("https://ftp.fau.de/kiwix/", "https://dumps.wikimedia.org/kiwix/")
WIKIMEDIA_DIRS = frozenset(
    {
        "wikibooks",
        "wikinews",
        "wikipedia",
        "wikiquote",
        "wikisource",
        "wikiversity",
        "wikivoyage",
        "wiktionary",
    }
)
"""The directories ``dumps.wikimedia.org/kiwix`` mirrors (Wikimedia projects only)."""
OFFICIAL_BASE = "https://download.kiwix.org/"
"""Where a browser fetches Kiwix's own ``.sha256`` (robots may not: the owner does, by hand)."""
CHECKSUMS_ENV = "WSP_KIWIX_CHECKSUMS"
"""Folders (``os.pathsep``-separated) of ``<file>.sha256`` files: the owner's and the seeded ones."""
LISTING_TTL = 3600.0
_FILE_RE = re.compile(
    r"^(?P<book>.+?)(?:_(?P<flavour>maxi|nopic|mini|nodet))?_(?P<date>\d{4}-\d{2}[a-z]?)\.zim$"
)
_HREF_RE = re.compile(r'href="(?P<href>[^"?/:][^"?:]*)"')
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LANG1TO3 = {v: k for k, v in _LANG3TO1.items()}
_listings: dict[str, tuple[float, list[OpdsEntry]]] = {}
_listings_lock = threading.Lock()


def parse_listing(html: str, base: str, directory: str) -> list[OpdsEntry]:
    """The ZIMs of one mirror directory page (an Apache or nginx index)."""
    out: list[OpdsEntry] = []
    for m in _HREF_RE.finditer(html):
        name = m.group("href")
        f = _FILE_RE.match(name)
        if f is None:
            continue
        book = f.group("book")
        parts = book.split("_")
        lang = parts[1] if len(parts) > 1 else ""
        out.append(
            OpdsEntry(
                name=book,
                flavour=f.group("flavour") or "",
                category=directory,
                languages=(_LANG1TO3.get(lang, lang),),
                title=book,
                issued=None,
                meta4_url="",
                length=None,
                tags=(directory,),
                url=f"{base}zim/{directory}/{name}",
            )
        )
    return out


def mirror_listing(fetcher: Fetcher, base: str = LISTING_BASE) -> list[OpdsEntry]:
    """Every ZIM the mirror lists, one directory page each; kept an hour (a daemon discovers ~130
    Kiwix sources from the same listing)."""
    now = time.monotonic()
    with _listings_lock:
        hit = _listings.get(base)
        if hit is not None and now - hit[0] < LISTING_TTL:
            return hit[1]
    top = fetcher.get_bytes(f"{base}zim/", max_bytes=4 * 1024 * 1024).decode("utf-8", "replace")
    hrefs = (m.group("href") for m in _HREF_RE.finditer(top))
    dirs = sorted({h.rstrip("/") for h in hrefs if h.endswith("/") and not h.startswith(".")})  # not "../"
    entries: list[OpdsEntry] = []
    for d in dirs:
        page = fetcher.get_bytes(f"{base}zim/{d}/", max_bytes=64 * 1024 * 1024).decode("utf-8", "replace")
        entries.extend(parse_listing(page, base, d))
    with _listings_lock:
        _listings[base] = (now, entries)
    return entries


def checksum_dirs(environ: Mapping[str, str] | None = None) -> list[Path]:
    raw = (os.environ if environ is None else environ).get(CHECKSUMS_ENV, "")
    return [Path(p) for p in raw.split(os.pathsep) if p.strip()]


def saved_checksum(file_name: str, dirs: Sequence[Path]) -> str | None:
    """Kiwix's SHA-256 of ``file_name`` from a saved ``<file>.sha256``, or ``None``. A file that does
    not name ``file_name`` with a 64-digit hex digest is not trusted (a saved error page, another file)."""
    for d in dirs:
        try:
            text = (d / f"{file_name}.sha256").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        digest = parse_checksum_file(text, file_name).get(file_name, "")
        if _SHA256_RE.fullmatch(digest):
            return digest
    return None


CHECKSUM_CAUSE = "kiwix-checksum"
CHECKSUM_STANDING = (
    "Kiwix's own hosts are closed to crawlers by robots.txt (since 2026-10), so a ZIM is taken from an"
    " official mirror only against Kiwix's own .sha256, which a robot may not fetch: the owner saves it"
    " by hand from the daily manual page (kind kiwix-checksums). A source leaves this list when its"
    " checksum is saved and its next discovery goes through."
)
"""The standing condition every Kiwix source without a saved checksum is in (one alert for all)."""


def official_checksum_url(entry: OpdsEntry) -> str:
    return f"{OFFICIAL_BASE}zim/{entry.category}/{entry.file_name}.sha256"


@dataclass(frozen=True, slots=True)
class MirrorChoice:
    """A source's books as the mirror lists them: the newest verifiable file of each, and the newer
    files waiting for the owner's checksum."""

    chosen: tuple[OpdsEntry, ...]
    waiting: tuple[OpdsEntry, ...]
    unverifiable: tuple[str, ...]  # books with no file whose checksum is known


def choose_verifiable(entries: Iterable[OpdsEntry], selector: Selector, dirs: Sequence[Path]) -> MirrorChoice:
    listed = [e for e in entries if selector.matches(e)]
    best_all = select_entries(listed, selector)
    want = {e.name: e for e in best_all}
    # Only an older build of the same flavour stands in for the newest: never maxi swapped for nopic
    # because only the nopic file's checksum happens to be known.
    known = [
        e
        for e in listed
        if e.flavour == want[e.name].flavour and saved_checksum(e.file_name, dirs) is not None
    ]
    best_known = {e.name: e for e in select_entries(known, selector)}
    waiting = tuple(e for e in best_all if best_known.get(e.name) is not e)
    missing = tuple(e.name for e in best_all if e.name not in best_known)
    return MirrorChoice(tuple(best_known.values()), waiting, missing)


class KiwixMirrorAdapter(KiwixOpdsAdapter):
    """``kiwix-opds`` as installed: the mirror listing for discovery, the owner's saved or the vault's
    recorded Kiwix checksums for verification (see the module notes)."""

    def __init__(self, listing_base: str = LISTING_BASE, dirs: Sequence[Path] | None = None) -> None:
        super().__init__()
        self.listing_base = listing_base
        self.dirs = list(dirs) if dirs is not None else None

    def _dirs(self) -> list[Path]:
        return self.dirs if self.dirs is not None else checksum_dirs()

    def choice(self, ctx: Ctx) -> MirrorChoice:
        selector = Selector.from_spec(ctx.source)
        return choose_verifiable(mirror_listing(ctx.fetcher, self.listing_base), selector, self._dirs())

    def discover(self, ctx: Ctx) -> Iterable[ReleaseRef]:
        spec = ctx.source
        selector = Selector.from_spec(spec)
        pick = self.choice(ctx)
        for e in pick.waiting:
            log.info(
                "%s: %s waits for its Kiwix checksum (%s)", spec.id, e.file_name, official_checksum_url(e)
            )
        if pick.unverifiable:
            # Never a release without a book it had: the owner's checksum is needed first.
            raise OwnerActionRequiredError(
                f"{spec.id}: no Kiwix checksum saved for any listed file of {', '.join(pick.unverifiable)};"
                " it is on the owner's daily manual page",
                cause=CHECKSUM_CAUSE,
                standing=CHECKSUM_STANDING,
            )
        if not pick.chosen:
            return []
        dirs = self._dirs()
        files: list[RemoteFile] = []
        for entry in pick.chosen:
            digest = saved_checksum(entry.file_name, dirs)
            assert digest is not None  # chosen only when known
            mirrors = tuple(
                f"{b}zim/{entry.category}/{entry.file_name}"
                for b in MIRROR_BASES
                if b != self.listing_base
                and (b != "https://dumps.wikimedia.org/kiwix/" or entry.category in WIKIMEDIA_DIRS)
            )
            files.append(
                RemoteFile(
                    url=entry.file_url,
                    name=entry.file_name,
                    size=None,
                    checksums=(Checksum("sha256", digest),),
                    mirrors=mirrors,
                    metalink=None,
                )
            )
        return [
            ReleaseRef(
                source_id=spec.id,
                version=release_version([e.file_name for e in pick.chosen], bundle=not selector.single_book),
                published=None,
                files=tuple(files),
                meta={"books": ",".join(e.name for e in pick.chosen), "listed_by": self.listing_base},
                format=ZIM_FORMAT,
            )
        ]

    def upstream_checksums(self, ctx: Ctx, file_url: str) -> tuple[Checksum, ...]:
        """The saved Kiwix SHA-256 of a ZIM (never fetched: Kiwix's hosts refuse robots)."""
        digest = saved_checksum(file_url.rsplit("/", 1)[-1], self._dirs())
        return (Checksum("sha256", digest),) if digest else ()


@dataclass(frozen=True, slots=True)
class ZimParams:
    """What every document of one ZIM shares."""

    source_id: str
    license: str
    prefix: str  # "" or "<book>/"
    lang: str
    revision: str
    timestamp: datetime | None
    skip: str = ""  # regex of entry paths that are not documents (listing pages)


REFINE_RECIPE = 1
"""What this adapter writes for a given ZIM, as a number: raise it with every change that gives the
same archive other documents (a language, a title, a source link, a page left out by its text), so
the sources refined before the change are listed as stale (:func:`refine_stamp`, ``wsp index stale``).
A change of the patterns needs no bump: they are in the stamp themselves."""


def skip_pattern(spec: SourceSpec) -> str:
    """One regex (full match) of the entry paths a source's refine leaves out: its rule's
    (:class:`wsp_core.listing.JunkRule`), the one search and Random ask."""
    return JunkRule.of(access(spec)).regex


def refine_stamp(spec: SourceSpec) -> str:
    """The rule ``spec`` is refined under today (:func:`wsp_core.listing.rules_stamp`): its patterns
    and :data:`REFINE_RECIPE`. Written into the seal of its refined copy."""
    return rules_stamp(skip_paths(access(spec)), REFINE_RECIPE)


def book_name(archive: Archive, path: Path) -> str:
    """The stable book name (``Name`` metadata, else the file name without its date)."""
    if "Name" in archive.metadata_keys:
        name = archive.get_metadata("Name").decode("utf-8", errors="replace").strip()
        if name:
            return name
    return book_key(path.name)


def _metadata(archive: Archive, key: str) -> str:
    if key not in archive.metadata_keys:
        return ""
    return archive.get_metadata(key).decode("utf-8", errors="replace").strip()


def zim_params(path: Path, source_id: str, license_: str, prefix_books: bool, skip: str = "") -> ZimParams:
    archive = Archive(path)  # metadata only; entries are read by wsp_adapters.zimscan
    lang3 = _metadata(archive, "Language").split(",")[0]
    return ZimParams(
        source_id=source_id,
        license=license_,
        prefix=f"{book_name(archive, path)}/" if prefix_books else "",
        lang=_LANG3TO1.get(lang3, lang3 or "und"),
        revision=path.stem,
        timestamp=_parse_dt(_metadata(archive, "Date")),
        skip=skip,
    )


def _stable(path: str) -> bool:
    """Representable as a stable id (PLAN §9.2): non-empty, no leading or trailing whitespace."""
    return bool(path) and path == path.strip()


@dataclass(frozen=True, slots=True)
class _HtmlTask:
    clusters: zimscan.ClusterTask
    params: ZimParams


_MINDTOUCH: dict[Path, Archive] = {}  # per worker process: the archive of the task at hand
_PAGES: dict[Path, mindtouch.Pages] = {}  # and its MindTouch page list (reuse widgets)


def _mindtouch_page(zim: Path, path: str, stub: bytes) -> str | None:
    """The page a MindTouch (:mod:`wsp_core.mindtouch`) or YouTube-scraper (:mod:`wsp_core.youtubezim`)
    app stub stands for, read from its content entry by random access (the stub's own bytes are only
    the title), or ``None``."""
    entry = mindtouch.content_entry(path, stub)
    video = None if entry is not None else youtubezim.content_entry(path, stub)
    challenge = None if entry is not None or video is not None else fcc.content_entry(path, stub)
    want = entry or video or challenge
    if want is None:
        return None
    archive = _MINDTOUCH.get(zim)
    if archive is None:
        _MINDTOUCH.clear()
        archive = _MINDTOUCH[zim] = Archive(zim)
    if not archive.has_entry_by_path(want):
        return None
    content = bytes(archive.get_entry_by_path(want).get_item().content)
    if video is not None:  # a YouTube-scraper stub (wsp_core.youtubezim): the video's description
        return youtubezim.page_html(content)
    if challenge is not None:  # a freeCodeCamp-scraper stub (wsp_core.fcc): the challenge
        return fcc.page_html(content)
    pages = _PAGES.get(zim)
    if pages is None:
        _PAGES.clear()
        shared = mindtouch.SHARED
        raw = (
            bytes(archive.get_entry_by_path(shared).get_item().content)
            if archive.has_entry_by_path(shared)
            else b"{}"
        )
        pages = _PAGES[zim] = mindtouch.Pages(mindtouch.page_ids(raw))

    def load(page_id: str) -> bytes | None:
        path = mindtouch.content_path(page_id)
        return (
            bytes(archive.get_entry_by_path(path).get_item().content)
            if archive.has_entry_by_path(path)
            else None
        )

    # links do not matter for the text; the pages a widget reuses do
    return mindtouch.page_html(stub, content, {}, pages=pages, load=load)


def _read_html(task: _HtmlTask) -> list[DocRow]:
    """Worker: the documents of one run of clusters, as :func:`doc_row` tuples (separate process)."""
    p = task.params
    rule = JunkRule(p.skip, bundle=False)  # asked with the entry path: the book prefix is added below
    out: list[DocRow] = []
    for blob in zimscan.read_clusters(task.clusters):
        if not _stable(blob.path) or rule.is_junk_path(blob.path):
            continue
        native_id = p.prefix + blob.path
        page = _mindtouch_page(task.clusters.scan.zim, blob.path, blob.content)
        if page is None and is_bot_wall_page(blob.content):  # a bot check in the page's place (2026-11-05)
            continue
        text = html_to_text(blob.content if page is None else page)
        lang = (
            page_lang(blob.content, p.lang) or _translation_lang(task.clusters.scan.zim, blob.path) or p.lang
        )
        out.append(
            doc_row(
                DocRecord(
                    doc_id=make_doc_id(p.source_id, native_id),
                    source_id=p.source_id,
                    native_id=native_id,
                    # warc2zim cuts a title at its first character reference (2026-11-05 deep dive)
                    title=repaired_title(blob.title, blob.content),
                    lang=lang,
                    license=p.license,
                    text=text,
                    revision=p.revision,
                    timestamp=p.timestamp,
                    html_ref=f"zim:{native_id}",
                    content_hash=content_hash(text),
                )
            )
        )
    return out


def page_lang(content: bytes, archive_lang: str) -> str | None:
    """The language a page declares (``<html lang="ru">``) when it is not the archive's, or ``None``.

    A website archive tags every page with one language: ready.gov's Russian and Chinese pages
    ranked as English above the English ones (2026-10-17 field exam).
    """
    m = _HTML_LANG.search(content[:4096])
    if m is None:
        return None
    tag = m.group(1).decode("ascii").lower()
    return None if tag.split("-")[0] == archive_lang.split("-")[0] or tag == "und" else tag


def _translation_lang(zim: Path, path: str) -> str | None:
    """The language of a translated page ("SIRS/de" beside "SIRS"), or ``None``.

    MediaWiki's Translate extension keeps each translation as a subpage named by its language code,
    and the archive tags every page with the wiki's language: WikEM's machine translations ranked as
    English beside the English pages, five of eight hits for "sepsis qsofa" (2026-10-17 field exam).
    """
    m = _TRANSLATION.fullmatch(path)
    if m is None or m.group(2).split("-")[0] not in _LANGS1:
        return None
    archive = _MINDTOUCH.get(zim)
    if archive is None:
        _MINDTOUCH.clear()
        archive = _MINDTOUCH[zim] = Archive(zim)
    return m.group(2) if archive.has_entry_by_path(m.group(1)) else None


def read_zim(path: Path, params: ZimParams, *, workdir: Path, pool: WorkerPool) -> Iterator[Entry]:
    """Every HTML document of a ZIM (cluster order), then every redirect (entry order).

    The directory is scanned once into ``workdir`` (local disk; removed afterwards), then clusters
    are decoded in runs of up to ``zimscan.TASK_BYTES`` compressed bytes, each once.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=f"zimscan-{path.stem[:40]}-", dir=workdir))
    try:
        scan, tasks = zimscan.scan_tasks(path, root)
        for _ in pool.map(zimscan.scan_window, tasks):
            pass
        with path.open("rb") as fh:
            offsets = zimscan.cluster_offsets(fh, scan.header, dirents_at=scan.dirents_at())
        html = (_HtmlTask(t, params) for t in zimscan.content_tasks(scan, offsets))
        # window: results in flight; each is at most zimscan.TASK_BYTES of compressed HTML as text
        for rows in pool.map(_read_html, html, window=pool.workers + 1):
            yield from map(doc_from_row, rows)
        for pairs in pool.map(zimscan.read_redirects, zimscan.redirect_tasks(scan)):
            for source, target in pairs:
                if _stable(source):
                    yield Redirect(params.prefix + source, params.prefix + target)
        yield from nautilus_documents(path, params, root)
    finally:
        zimscan.remove_scan(root)


def nautilus_documents(path: Path, params: ZimParams, workdir: Path) -> Iterator[DocRecord]:
    """The documents of a nautilus archive's catalogue (:mod:`wsp_core.nautilus`), each with the text
    of its files: they are PDFs, not the archive's web pages, so nothing else would read them."""
    archive = Archive(path)
    if not _metadata(archive, "Scraper").startswith(nautilus.SCRAPER) or not archive.has_entry_by_path(
        nautilus.DATABASE
    ):
        return
    catalogue = nautilus.items(bytes(archive.get_entry_by_path(nautilus.DATABASE).get_item().content))
    for item in catalogue:
        texts: list[str] = []
        for name in item.files:
            entry_path = nautilus.FILES + name
            if not archive.has_entry_by_path(entry_path):
                continue
            entry = archive.get_entry_by_path(entry_path)
            if not entry.get_item().mimetype.startswith("application/pdf"):
                continue
            tmp = workdir / f"nautilus-{item.id}.pdf"
            tmp.write_bytes(bytes(entry.get_item().content))
            try:
                texts.append(pdf_text(tmp, DEFAULT_PDF_MAX_PAGES))
            except Exception as exc:  # an unreadable PDF: the document keeps its catalogue text
                log.warning("%s: %s unreadable: %s", path.name, entry_path, exc)
            finally:
                tmp.unlink(missing_ok=True)
        head = [item.heading]
        if item.description and item.description not in item.heading:
            head.append(item.description)
        if item.author:
            head.append(f"By {item.author}")
        text = "\n\n".join(["\n".join(head), *texts])
        native_id = params.prefix + item.path
        yield DocRecord(
            doc_id=make_doc_id(params.source_id, native_id),
            source_id=params.source_id,
            native_id=native_id,
            title=item.heading,
            lang=params.lang,
            license=params.license,
            text=text,
            revision=params.revision,
            timestamp=params.timestamp,
            html_ref=f"zim:{native_id}",
            content_hash=content_hash(text),
        )
