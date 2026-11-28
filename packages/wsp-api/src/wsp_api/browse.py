"""Navigator resources: start page, directory, random page, document assets and gap reports (PLAN §10.2)."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import random
import secrets
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import StreamingResponse

from wsp_api import sites
from wsp_api.addresses import address_of, resolve
from wsp_api.errors import ApiError, error_response, errors
from wsp_api.offload import RETRY_AFTER
from wsp_api.ranges import (
    Unsatisfiable,
    disposition,
    etag_of,
    if_range_holds,
    is_byte_range,
    is_code,
    is_plain,
    is_sliced,
    kind_of,
    none_match,
    parse_range,
    sent_type,
)
from wsp_api.schemas import (
    Change,
    DirectoryCategory,
    DirectoryCrumb,
    DirectoryEntry,
    DirectoryPage,
    DocKind,
    DocRef,
    FeaturedDoc,
    GapReport,
    LinkCheck,
    LinkCheckResult,
    OnThisDay,
    OutsideCopy,
    Portal,
    SourceInfo,
)
from wsp_api.views import Library
from wsp_api.zimread import MAX_SEND_BYTES, RANGE_CHUNK, EntryStat, ZimError, ZimUnavailable
from wsp_core.ids import DocId, parse_doc_id
from wsp_core.model import ChangeKind, ChangeRecord, Gap, SourceSpec
from wsp_core.ports import PortalSource

log = logging.getLogger(__name__)

RANDOM_DRAWS = 20  # catalog picks until one is a document by the library's rule (Library.junk)
LINK_CHECK_SECONDS = 5.0  # a page's link check answers within this, with what it has checked

# Only images are served from containers: never HTML or scripts at our origin.
SERVED_MIMETYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/avif",
        "image/bmp",
        "image/svg+xml",
        "image/x-icon",
        "image/vnd.microsoft.icon",
    }
)
# Shown by the browser too, not saved: a PDF the archive holds (FAS's military-medicine handbooks, a
# song's lyrics and score) opened in the Navigator's PDF view, under the policy a stored original's
# PDF has (security.asset_csp); every "view" was a download to the Downloads folder (2026-11-05 deep
# dive). So are the recordings and films a browser plays (ranges.INLINE_MEDIA), for the players in a
# page. A page, a script or a stylesheet is never an asset (ranges.is_code): the API serves pages
# through the page route, and code from an upstream container must not run (or style) at our origin.
# Every other type a page links to (htmlrewrite.FILES: EPUBs, sheet music, data) is sent as a download.
#
# Recordings, films, PDFs and compressed files (ranges.is_sliced) are read from the archive in slices
# and sent as they are read, with ``Range``: a request holds one slice. At most this many slices are
# being read at once, so a film playing in three tabs leaves the ZIM workers and the ``nas`` pool to
# the pages; a read waits this long for its turn.
MAX_RANGE_READS = 2
RANGE_READ_WAIT = 20.0
_BLURB = 280


def _blurb(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= _BLURB:
        return flat
    cut = flat[:_BLURB].rsplit(" ", 1)[0]
    return cut + "…"


_LANG_TAG = r"^[A-Za-z]{2,8}([-_][A-Za-z0-9]{1,8})*$"


def portal_day(now: datetime, asked: date | None) -> date:
    """The start page's day: the reader's own date when within a day of ``now``'s UTC date (the
    Navigator sends its local date), else ``now`` in the server's time zone.

    It was ``now``'s UTC date: from 7 pm in New York the start page showed tomorrow's anniversaries
    and picks (2026-11-05 deep dive)."""
    if asked is not None and abs((asked - now.astimezone(UTC).date()).days) <= 1:
        return asked
    return now.astimezone().date()


def is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


CATEGORY_LIMIT = 200  # entries per directory category page; the catalog keeps a bounded list anyway


def browse_router(lib: Library) -> APIRouter:
    r = APIRouter(prefix="/v1")
    s = lib.s

    def doc_ref(did: DocId | None) -> DocRef | None:
        """A link to a document by its title: a projected lookup, never the article text (audit #9)."""
        title = None if did is None else lib.title(did)
        if did is None or title is None:
            return None
        source_id, native_id = parse_doc_id(did)
        return DocRef(doc_id=did, source_id=source_id, title=title, address=address_of(source_id, native_id))

    def _random_id(sources: Sequence[str] | None, rng: random.Random) -> DocId | None:
        """A random document of the catalog, drawn again while the draw is a page the library's rule
        says is no document (``lib.junk``: a profile, a listing, a third-party frame an older refine
        kept; three in ten of Stack Exchange's pages, trawl 2026-11-10). The id alone decides, so a
        draw that is thrown away costs no read. ``None``: nothing to draw, or only such pages in
        :data:`RANDOM_DRAWS` draws. "Random page", the start page's pick and its featured page when
        no pick was precomputed all draw here."""
        for _ in range(RANDOM_DRAWS):
            drawn = lib.catalog.random_doc(sources=sources, rng=rng)
            if drawn is None:
                return None
            if not lib.junk.is_junk(drawn):
                return drawn
        return None

    def _random_ref(sources: Sequence[str] | None, rng: random.Random) -> DocRef | None:
        return doc_ref(_random_id(sources, rng))

    # --- Portal ---------------------------------------------------------------------------------

    @r.get("/portal", tags=["navigator"], responses=errors(503))
    async def portal(
        lang: Annotated[
            str,
            Query(
                max_length=35,
                pattern=_LANG_TAG,
                description="The reader's language (BCP-47): the featured article is one in it.",
            ),
        ] = "en",
        day: Annotated[
            date | None,
            Query(
                alias="date",
                description="The reader's own calendar date: the day's picks and anniversaries follow it. "
                "Used when within a day of the server's date (every time zone is); else the server's "
                "local date.",
            ),
        ] = None,
    ) -> Portal:
        # The random pick and the featured document read the Refinery (the NAS since ADR-0011).
        return await lib.nas.run(lambda: _portal(lang, day))

    def _portal(lang: str, day: date | None) -> Portal:
        today = portal_day(s.clock(), day)
        portal_source = lib.catalog if isinstance(lib.catalog, PortalSource) else None
        pick = portal_source.featured(today, lang=lang) if portal_source is not None else None
        if pick is None:  # no precomputed picks: a random encyclopedia page, fixed for the day
            encyclopedic = [x.id for x in s.sources if sites.kind_of(x) is DocKind.ENCYCLOPEDIA]
            pick = _random_id(
                encyclopedic or None,
                random.Random(today.toordinal()),  # noqa: S311 - not security
            )
        featured_doc = None if pick is None else s.documents.get(pick)
        featured = (
            None
            if featured_doc is None
            else FeaturedDoc(
                doc_id=featured_doc.doc_id,
                title=featured_doc.title,
                address=address_of(featured_doc.source_id, featured_doc.native_id),
                blurb=_blurb(featured_doc.text),
            )
        )
        newest = _presentable_recent(lib, limit=8)
        rng = random.Random(secrets.randbits(64))  # noqa: S311 - picking a page to read, not a secret
        infos = lib.source_infos()  # from the library snapshot
        return Portal(
            date=today,
            featured=featured,
            on_this_day=[
                OnThisDay(year=e.year, text=e.text, doc_id=e.doc_id)
                for e in (portal_source.on_this_day(today) if portal_source is not None else ())
            ],
            did_you_know=[],  # TODO: Wikipedia "Did you know" pages are not in the dumps or ZIMs
            newest=(
                news := _site_news(
                    [i for i in infos if lib.is_readable(i)],
                    limit=6,
                    is_new=lambda sid: len(lib.vault.generations(sid)) <= 1,
                )
            )
            + [lib.change(c) for c in newest][: 8 - len(news)],
            random=_random_ref(None, rng),
            random_sources=[i.id for i in infos if i.doc_count],
            sites=[i for i in infos if lib.is_readable(i)],
        )

    # --- Directory ------------------------------------------------------------------------------

    @r.get("/directory", tags=["navigator"], responses=errors(404, 503))
    async def directory(
        path: Annotated[
            str, Query(max_length=500, description="`''` (Top), `<domain>`, `<domain>/<source>`, …")
        ] = "",
    ) -> DirectoryPage:
        # A category page looks up to 200 titles in the Refinery (the NAS since ADR-0011): in the
        # bounded NAS pool like the other NAS routes, not the shared thread pool (review 2026-10-14).
        return await lib.nas.run(lambda: _directory(path))

    def _directory(path: str) -> DirectoryPage:
        parts = [p for p in path.strip("/").split("/") if p]
        # Only sites a reader can open (Library.readable_sources); a planned source's address still
        # opens a page saying so, and a directory path to it still resolves, for old bookmarks.
        held = lib.readable_sources()
        specs = sorted(s.sources, key=lambda x: x.name.casefold())
        listed = [x for x in specs if x.id in held]
        domains = sorted({d for x in specs for d in x.domain})

        def not_found() -> ApiError:
            return ApiError(404, "category_not_found", f"no such category: {path}")

        if not parts:
            children = [
                DirectoryCategory(path=d, name=sites.domain_name(d), count=sum(d in x.domain for x in listed))
                for d in domains
                if any(d in x.domain for x in listed)
            ]
            children.sort(key=lambda c: c.name)
            return DirectoryPage(path="", name="Top", trail=[], children=children, entries=[])

        domain = parts[0]
        if domain not in domains:
            raise not_found()
        trail = [DirectoryCrumb(path=domain, name=sites.domain_name(domain))]
        members = [x for x in specs if domain in x.domain]
        if len(parts) == 1:
            counts = lib.state.snapshot().doc_counts
            children = [
                DirectoryCategory(
                    path=f"{domain}/{x.id}",
                    name=x.name,
                    count=counts.get(x.id) or 0,
                    crosslink=x.domain[0] != domain,
                )
                for x in members
                if x.id in held
            ]
            return DirectoryPage(path=domain, name=trail[0].name, trail=trail, children=children, entries=[])

        spec: SourceSpec | None = next((x for x in members if x.id == parts[1]), None)
        if spec is None or len(parts) > 3:
            raise not_found()
        here = f"{domain}/{spec.id}"
        trail.append(DirectoryCrumb(path=here, name=spec.name))
        cats = lib.catalog.categories(spec.id)
        if len(parts) == 2:
            site = DirectoryEntry(
                title=spec.name,
                address=address_of(spec.id),
                source_id=spec.id,
                doc_id=sites.raw_str(spec, "home_doc_id"),
                description=sites.raw_str(spec, "description"),
            )
            children = [DirectoryCategory(path=f"{here}/{c.slug}", name=c.name, count=c.count) for c in cats]
            return DirectoryPage(path=here, name=spec.name, trail=trail, children=children, entries=[site])

        cat = next((c for c in cats if c.slug == parts[2]), None)
        if cat is None:
            raise not_found()
        trail.append(DirectoryCrumb(path=f"{here}/{cat.slug}", name=cat.name))
        entries: list[DirectoryEntry] = []
        for did in lib.catalog.category_docs(spec.id, cat.slug, limit=CATEGORY_LIMIT):
            ref = doc_ref(did)
            if ref is not None:
                entries.append(
                    DirectoryEntry(
                        title=ref.title, address=ref.address, source_id=ref.source_id, doc_id=ref.doc_id
                    )
                )
        return DirectoryPage(
            path=f"{here}/{cat.slug}",
            name=cat.name,
            trail=trail,
            children=[],
            entries=entries,
            total=cat.count if cat.count > len(entries) else None,
        )

    # --- Random ---------------------------------------------------------------------------------

    @r.get("/random", tags=["navigator"], responses=errors(404, 503))
    async def random_page(
        source: Annotated[str | None, Query(description="Pick from this source only.")] = None,
        seed: Annotated[int | None, Query(description="Make the pick reproducible.")] = None,
    ) -> DocRef:
        return await lib.nas.run(lambda: _random_page(source, seed))

    def _random_page(source: str | None, seed: int | None) -> DocRef:
        if source is not None:
            lib.source(source)
        rng = random.Random(secrets.randbits(64) if seed is None else seed)  # noqa: S311 - not security
        ref = _random_ref([source] if source else None, rng)
        if ref is None and source is not None:
            ref = lib.random_zim_page(source)  # a site served straight from its ZIM archive
        if ref is None:
            raise ApiError(404, "empty", "no pages to pick from")
        return ref

    # --- Assets ---------------------------------------------------------------------------------

    range_reads = asyncio.Semaphore(MAX_RANGE_READS)

    async def read_slice(file: str, entry: EntryStat, start: int, length: int) -> bytes:
        """``length`` bytes (at most one chunk) of an entry, when one of the few read turns is free.

        The turn is given back when the read itself ends, not when this request stops waiting for
        it: a reader who hangs up (or a read that times out) leaves a thread in the archive, and
        giving the turn back then let six such threads run against two turns (2026-11-27 review)."""
        zim = lib.zim
        assert zim is not None
        try:
            await asyncio.wait_for(range_reads.acquire(), RANGE_READ_WAIT)
        except TimeoutError:
            raise ApiError(
                503, "busy", "too many files are being read; try again shortly", retry_after=RETRY_AFTER
            ) from None
        loop = asyncio.get_running_loop()
        state = {"started": False, "released": False}

        def release() -> None:  # on the event loop only
            if not state["released"]:
                state["released"] = True
                range_reads.release()

        def work() -> bytes:
            state["started"] = True
            try:
                return zim.read_range(file, entry, start, length)
            finally:
                with contextlib.suppress(RuntimeError):  # the loop is gone: so is the semaphore
                    loop.call_soon_threadsafe(release)

        try:
            return await lib.nas.run(work)
        finally:
            if not state["started"]:  # shed, or cancelled while it waited for a thread: it never runs
                release()

    async def slices(file: str, entry: EntryStat, first: bytes, start: int, end: int) -> AsyncIterator[bytes]:
        """``first`` (already read: a failure before it is an error answer), then the rest up to
        ``end``, one chunk at a time and only as fast as the reader takes them."""
        yield first
        at = start + len(first)
        while at < end:
            try:
                block = await read_slice(file, entry, at, min(RANGE_CHUNK, end - at))
            except (ApiError, ZimError) as exc:  # the answer has begun: break it off, the player asks again
                log.warning("asset %s broke off at byte %d: %s", entry.path, at, exc)
                raise
            at += len(block)
            yield block

    async def sliced(request: Request, kind: str, name: str, file: str, entry: EntryStat) -> Response:
        """A recording, film, PDF or compressed file: ``Range``, validators, ``HEAD``."""
        if entry.size > MAX_SEND_BYTES:
            # Each slice costs libzim a pass over the whole entry (zimread.RANGE_CHUNK), so the size
            # an archive file may have to be sent at all holds here too.
            raise ApiError(
                404,
                "asset_too_large",
                f"{name} is {entry.size} bytes: larger than this server reads out of an archive",
            )
        etag = etag_of(entry.archive, entry.path, entry.size)
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable",
            "ETag": etag,
            "Accept-Ranges": "bytes",
            "Content-Disposition": f"{disposition(kind)}; filename*=UTF-8''{name}",
        }
        media_type = sent_type(kind)
        if none_match(request.headers.get("if-none-match"), etag):
            # With its type: the policy a PDF is framed under is chosen by it (security.asset_csp).
            return Response(status_code=304, media_type=media_type, headers=headers)
        start, length, status = 0, entry.size, 200
        # A range is for GET (RFC 9110 14.2), in bytes: HEAD and other units are answered whole.
        asked = request.headers.get("range") if request.method == "GET" else None
        if asked is not None and not is_byte_range(asked):
            asked = None
        if asked is not None and if_range_holds(request.headers.get("if-range"), etag):
            try:
                start, length = parse_range(asked, entry.size)
            except Unsatisfiable:
                refused = error_response(
                    416, "range_not_satisfiable", f"one byte range within {entry.size} bytes, please"
                )
                # Not the file's year-long cache header: a cache keyed by the address alone would
                # answer everyone with this refusal.
                refused.headers.update(
                    {
                        "Cache-Control": "no-store",
                        "Accept-Ranges": "bytes",
                        "Content-Range": f"bytes */{entry.size}",
                    }
                )
                return refused
            status = 206
            headers["Content-Range"] = f"bytes {start}-{start + length - 1}/{entry.size}"
        headers["Content-Length"] = str(length)
        if request.method == "HEAD" or length == 0:
            return Response(status_code=status, media_type=media_type, headers=headers)
        try:
            first = await read_slice(file, entry, start, min(RANGE_CHUNK, length))
        except ZimUnavailable:
            raise
        except ZimError as exc:  # the archive refused the read (the NAS having a moment): try again
            log.warning("asset %s could not be read: %s", entry.path, exc)
            raise ApiError(
                503, "zim_unavailable", "the archive did not answer; try again", retry_after=RETRY_AFTER
            ) from None
        return StreamingResponse(
            slices(file, entry, first, start, start + length),
            status_code=status,
            media_type=media_type,
            headers=headers,
        )

    @r.head("/assets/{source_id}/{generation_id}/{path:path}", include_in_schema=False)
    @r.get(
        "/assets/{source_id}/{generation_id}/{path:path}",
        tags=["navigator"],
        response_class=Response,
        responses={
            200: {
                "description": "The image, PDF, recording or film, with a long-lived cache header "
                "(generations are immutable); any other file a page links to (EPUB, sheet music) is "
                "sent as an attachment. Recordings, films, PDFs and compressed files answer `Range` "
                "(one range, at most 8 MiB a response) and carry an `ETag`. Pages, scripts and "
                "stylesheets are never served here.",
                "content": {
                    "image/*": {"schema": {"type": "string", "format": "binary"}},
                    "audio/*": {"schema": {"type": "string", "format": "binary"}},
                    "video/*": {"schema": {"type": "string", "format": "binary"}},
                    "application/epub+zip": {"schema": {"type": "string", "format": "binary"}},
                    "application/pdf": {"schema": {"type": "string", "format": "binary"}},
                },
            },
            206: {"description": "The bytes asked for with `Range` (see `Content-Range`)."},
            304: {"description": "`If-None-Match` named the file as it is."},
        }
        | errors(404, 416, 503),
    )
    async def asset(request: Request, source_id: str, generation_id: str, path: str) -> Response:
        lib.source(source_id)
        gone = ApiError(404, "asset_not_found", f"no image or download at {source_id}/{generation_id}/{path}")
        name = quote(path.rsplit("/", 1)[-1], safe="")
        zim = lib.zim if lib.zim is lib.assets else None
        if zim is not None:
            # What it is, before any of it is read: a recording is never read whole.
            where = await lib.nas.run(lambda: zim.stat(source_id, generation_id, path))
            if where is None:
                raise gone
            kind = kind_of(where[1].mimetype)
            if is_code(kind):
                raise gone
            if is_sliced(kind):
                return await sliced(request, kind, name, *where)
        found = await lib.nas.run(lambda: lib.assets.asset(source_id, generation_id, path))
        kind = kind_of(found.mimetype) if found is not None else ""
        if found is None or is_code(kind):
            raise gone
        headers = {"Cache-Control": "public, max-age=31536000, immutable"}
        # The type as the archive wrote it (its charset too) when that is a plain header value.
        media_type = (
            found.mimetype if sent_type(kind) == kind and is_plain(found.mimetype) else sent_type(kind)
        )
        if kind not in SERVED_MIMETYPES:
            headers["Content-Disposition"] = f"{disposition(kind)}; filename*=UTF-8''{name}"
        if request.method == "HEAD":
            headers["Content-Length"] = str(len(found.content))
            return Response(media_type=media_type, headers=headers)
        return Response(content=found.content, media_type=media_type, headers=headers)

    # --- Outside links ----------------------------------------------------------------------------

    @r.get("/outside", tags=["navigator"], responses=errors(404, 422))
    def outside_copy(
        url: Annotated[str, Query(min_length=1, max_length=2048, description="An outside (http/https) URL.")],
    ) -> OutsideCopy:
        """The library's copy of an outside URL (``wsp_api.outside``): a Wikipedia article, an RFC, a
        page of a website the library archives. 404 ``not_held`` when the library has none."""
        address = lib.outside_url(url)
        hit = lib.outside().target(url)
        if address is None or hit is None:
            raise ApiError(404, "not_held", "the library holds no copy of this address")
        return OutsideCopy(url=url, address=address, source_id=hit[0][0])

    # --- Links that lead nowhere ------------------------------------------------------------------

    @r.post("/links/missing", tags=["navigator"], responses=errors(422, 503))
    async def missing_links(body: LinkCheck) -> LinkCheckResult:
        """Which of a page's links the library holds no page for, so the Navigator can mark them before
        they are followed. 2026-10-19 audit: 71 links on 32 sites opened Not Found, pages their own
        archives never captured (a site's "contact" page, a wiki's Talk: pages). Each is resolved as
        ``/go`` resolves it (a trailing slash, a stand-in from another source). Checking stops after
        :data:`LINK_CHECK_SECONDS`; the rest are not listed."""
        missing, unchecked = await asyncio.to_thread(_missing, body.addresses)
        return LinkCheckResult(missing=missing, unchecked=unchecked)

    def _missing(addresses: Sequence[str]) -> tuple[list[str], list[str]]:
        def gone(a: str) -> bool | None:
            try:
                resolve(s, a, {}, exists=lib.exists, stand_in=lib.stand_in)
            except ApiError as exc:
                if exc.status == 503:
                    return None  # busy: unknown, asked again by the reader
                return exc.status == 404
            except ZimUnavailable:
                return None  # busy: unknown, not missing
            return False

        # Answers are remembered and lookups shared (LinkChecks): a lookup that ends after this
        # request's deadline answers the reader's next round at once.
        return lib.link_answers.missing(list(dict.fromkeys(addresses)), gone, LINK_CHECK_SECONDS)

    # --- Gaps -----------------------------------------------------------------------------------

    @r.post("/gaps", tags=["navigator"], status_code=204, responses=errors(403, 422, 501))
    def report_gap(body: GapReport, request: Request) -> Response:
        """Record a "not in library" link for the gap miner. Accepted from loopback clients only."""
        if not is_loopback(request):
            raise ApiError(403, "local_only", "gap reports are accepted from this computer only")
        if s.gaps is None:
            raise ApiError(501, "not_configured", "no gap log is configured")
        s.gaps.record(Gap(at=s.clock(), href=body.href, from_doc_id=body.from_doc_id))
        return Response(status_code=204)

    return r


def _readable(title: str) -> bool:
    """A title worth showing on the start page: printable, with a letter or digit from a common script."""
    if not title or not title.isprintable():
        return False
    return any(ch.isalnum() and ord(ch) < 0x3000 for ch in title)


def _presentable_recent(lib: Library, *, limit: int) -> list[ChangeRecord]:
    """Newest additions for the start page: readable titles, mixed across sources (round-robin), so one
    huge new generation (millions of dictionary entries) does not fill the box with obscure glyphs."""
    pool, _ = lib.catalog.recent(limit=limit * 50)
    by_source: dict[str, list[ChangeRecord]] = {}
    for c in pool:
        if c.kind is ChangeKind.REMOVED or not _readable(lib.title(c.doc_id) or ""):
            continue
        by_source.setdefault(c.doc_id.removeprefix("wsp:").partition("/")[0], []).append(c)
    out: list[ChangeRecord] = []
    queues = list(by_source.values())
    while queues and len(out) < limit:
        for q in list(queues):
            if q:
                out.append(q.pop(0))
            if not q:
                queues.remove(q)
            if len(out) >= limit:
                break
    return out


def _site_news(infos: Sequence[SourceInfo], *, limit: int, is_new: Callable[[str], bool]) -> list[Change]:
    """Recently sealed readable sites, newest first, linked to each site (PLAN §10.2 What's New). A site
    with no landing page has no ``doc_id``; clients follow ``address``. ``is_new``: its first generation."""
    fresh = sorted(
        (i for i in infos if i.as_of is not None and i.current_generation),
        key=lambda i: i.as_of or 0,
        reverse=True,
    )
    out: list[Change] = []
    for info in fresh[:limit]:
        when = info.as_of.strftime("%b %d") if info.as_of else ""
        out.append(
            Change(
                doc_id=info.home_doc_id or "",
                kind="added" if is_new(info.id) else "modified",
                generation_id=info.current_generation or "",
                source_id=info.id,
                title=f"{info.name} ({when})" if when else info.name,  # the kind says new or updated
                address=info.address,
            )
        )
    return out
