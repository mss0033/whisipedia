"""Refine sealed vault generations into Parquet, then index them (PLAN §9.1-9.3), on local disk.

Layout under ``index.root`` (local disk only, ADR-0002)::

    refinery/<source_id>/<generation_id>/   Refinery Parquet (wsp_index.refinery), CURRENT.txt per source
    refinery/<source_id>/_parts/<gen_id>/   partitioned sources (ADR-0010): one per partition generation,
                                            composed into a set generation <newest>.setNNNNN that is indexed
    lexical/                                Tantivy + suggest tries (TantivyIndex), static_rank.bin,
                                            spelling.bin ("did you mean")
    changes.sqlite                          change feed (SqliteChangeFeed)
    index-state.json                        {source_id: generation indexed last}
    catalog/<source_id>.json                portal/directory/random data (wsp_index.catalog)
    work/<source_id>/<generation_id>/       redirects.sqlite (aliases), adapter scratch
    work/_rank/                             edge list while ``rank`` runs (deleted afterwards)
    work/_diff/<source_id>/                 key files while a large generation is diffed (wsp_index.diskdiff;
                                            deleted afterwards, a killed run's at the next index run)

Every step is resumable: a refined generation is sealed by ``_SUCCESS.json`` and skipped next time
(an unsealed one is rebuilt from scratch); indexing diffs the last indexed generation against the
new one, so re-running after a crash re-applies at most one idempotent batch.

A partitioned source's content is the union of its partitions' current generations
(``Vault.current_set``): each partition generation is refined once, then a set generation hard-links
their Parquet parts and is indexed like any other generation, so search, documents, history and the
catalog see every partition, not only the last one ingested.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import logging
import os
import re
import shutil
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Concatenate, ParamSpec, TextIO, TypeVar, cast

from wsp_adapters.entries import EntrySource, Redirect
from wsp_core.diag import LOG as DIAG
from wsp_core.diag import phase
from wsp_core.errors import FetchError
from wsp_core.memory import MemoryCeilingError, memory_line
from wsp_core.model import (
    DocRecord,
    FetchResult,
    Generation,
    GenerationStatus,
    RemoteFile,
    SourceSpec,
    searchable,
)
from wsp_core.partitions import partition_of
from wsp_core.ports import ChangeFeed, Ctx, SourceAdapter, Vault
from wsp_index import RefineryReader, RefineryWriter, TantivyIndex, ensure_local, refresh
from wsp_index.catalog import (
    CATALOG_DIR,
    CatalogConfig,
    build_source_catalog,
    is_featured_source,
    patch_source_catalog,
    refresh_featured,
)
from wsp_index.linkrank import (
    STATS_FILE,
    RankConfig,
    RankDecision,
    RankInput,
    RankStats,
    compute_static_rank,
    fence_path,
    link_free_sources,
    rank_due,
    write_fence,
)
from wsp_index.refinery import (
    CURRENT_FILE,
    SEAL_RULES,
    SUCCESS_FILE,
    compose_set,
    current_generation,
    ensure_id_map,
    generation_dir,
    id_map_dir,
    is_sealed,
    library_links,
    part_dir,
    seal_stamp,
    set_members,
)
from wsp_index.spelling import SPELL_FILE, SPELL_INPUTS, SpellCache, SpellConfig, VocabStats, build_vocabulary
from wsp_index.titles import IndexedSource, TitleSources
from wsp_orchestrator.errors import FailureKind, ResourceBusyError, StepCancelledError, classify
from wsp_orchestrator.pipeline import RefineResult
from wsp_vault.canary import MountUnavailableError
from wsp_vault.cancel import Interrupted
from wsp_vault.ratelimit import RateLimiter

PROGRESS_EVERY = 10_000
STATE_FILE = "index-state.json"
CATALOG_DOMAIN = "catalog"  # registry domain of catalogue sources (records about books, not their text)
REPLACED_DIR = "_replaced"  # <refinery>/<source>/_replaced/: refined copies a refine-again replaced
PENDING_FILE = "PENDING"  # in REPLACED_DIR: the replaced copy a refine-again still diffs from
DIFF_DIR = "_diff"  # <index>/work/_diff/<source>: the diff's files for a large copy (wsp_index.diskdiff)
STAGING_DIR = "_staging"  # <refinery>/<source>/_staging/<gid>: a refine-again waiting for its swap


class IndexStateError(RuntimeError):
    """``index-state.json`` names a generation the lexical index does not hold."""


class OfflineFetcher:
    """Fetcher for steps that must not touch the network (refining reads only sealed files)."""

    def get_bytes(self, url: str, *, max_bytes: int = 64 * 1024 * 1024) -> bytes:
        raise FetchError(f"network access is not allowed while indexing: {url}")

    def download(self, remote: RemoteFile, dest: Path) -> FetchResult:
        raise FetchError(f"network access is not allowed while indexing: {remote.url}")


PROGRESS = logging.getLogger("wsp.index.progress")
log = logging.getLogger(__name__)
# What ends a build however many sources are left: a stop asked for (an interrupt, a cancelled step),
# a lock held elsewhere, memory running out (the next source would only fail the same way), and an
# index that does not hold what its state says (rebuilt alone: the operator decides, audit 2026-10-12).
# Not a :class:`~wsp_core.memory.MemoryCeilingError`: a step refused for the size of *its* source,
# before the structure that would not fit was built, says little about the next source (only those of a
# million documents or more ask at all). Ending the run there would leave every later source unindexed
# night after night, until someone raised the ceiling for that one. The source is reported as failed:
# the run exits non-zero and, as after any failed source, leaves rank, suggest and spell as they were.
_STOPS: tuple[type[BaseException], ...] = (
    MemoryError,
    ResourceBusyError,
    StepCancelledError,
    Interrupted,
    IndexStateError,
    MountUnavailableError,
)
# A failure of the machine or its storage, not of one source: the NAS gone (ESTALE, ENOTCONN...), the
# disk full, memory out, a lock held. Every source after it would "fail" the same way, and the shared
# phases after the build (rank, suggest, spell) would rebuild from what was still readable.
_MACHINE_KINDS = frozenset({FailureKind.BUSY, FailureKind.UNAVAILABLE, FailureKind.RESOURCE})


def _stops_the_run(exc: BaseException) -> bool:
    """Whether ``exc`` (or an exception it was raised from) ends the whole build, not one source."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if not isinstance(cur, MemoryCeilingError) and (
            isinstance(cur, _STOPS) or classify(cur) in _MACHINE_KINDS
        ):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _timed(name: str) -> Callable[[Callable[Concatenate[Any, _P], _R]], Callable[Concatenate[Any, _P], _R]]:
    """Time an indexer step in the run log (wsp_core.diag.phase), with the source and generation it was
    given: the nightly build ran 28 hours on 2026-10-21 and nothing said which step took them."""

    def wrap(fn: Callable[Concatenate[Any, _P], _R]) -> Callable[Concatenate[Any, _P], _R]:
        @functools.wraps(fn)
        def timed(self: Any, *args: _P.args, **kwargs: _P.kwargs) -> _R:
            fields: dict[str, str] = {}
            for a in (*args, *kwargs.values()):
                if isinstance(a, SourceSpec):
                    fields["source"] = a.id
                elif isinstance(a, Generation):
                    fields["generation"] = a.generation_id
                elif isinstance(a, str) and "source" in fields and "generation" not in fields:
                    fields["generation"] = a
                elif isinstance(a, str) and not fields:
                    fields["source"] = a
            with phase(name, **fields):
                return fn(self, *args, **kwargs)

        return timed

    return wrap


@dataclass(frozen=True, slots=True)
class SourceReport:
    source_id: str
    refined: tuple[tuple[str, int], ...] = ()  # (generation_id, documents) newly refined
    indexed: str | None = None  # generation now indexed
    upserted: int = 0
    deleted: int = 0
    skipped: str | None = None  # reason the source was skipped
    left_out: int = 0  # documents its refine left out (an id that cannot be made valid)
    error: str | None = None  # why its build failed (the run goes on, and exits non-zero)


def _write_durably(path: Path, text: str) -> None:
    """Replace ``path`` atomically and durably (unique temp name, file and directory fsync)."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.partial")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# A language ("en/", "zh-yue/") or ZIM book prefix, or an old-style ZIM namespace ("A/").
_ID_PREFIX = re.compile(r"^(?:[a-z][a-z0-9._-]*|[A-Z])/")


def refine_stamp(adapter: SourceAdapter, spec: SourceSpec) -> str | None:
    """The rule ``adapter`` refines ``spec`` under today, where it names one (``refine_stamp(spec)``:
    the Kiwix adapter's patterns of pages that are not documents and its recipe number), else ``None``."""
    stamp = getattr(adapter, "refine_stamp", None)
    return str(stamp(spec)) if callable(stamp) else None


def refine_seal(adapter: SourceAdapter, spec: SourceSpec) -> dict[str, object]:
    """What a refine of ``spec`` records in the seal of its copy: the rule it ran under, so
    ``wsp index stale`` can tell which sources an older rule refined (trawl 2026-11-10: adapter fixes
    had not reached 120 of 124 Kiwix sources and nothing on disk said which)."""
    stamp = refine_stamp(adapter, spec)
    return {} if stamp is None else {SEAL_RULES: stamp}


def _alias_title(native_id: str, target: str = "") -> str:
    """The title of a redirect: its native id without the source's prefixes.

    A prefix is a leading segment the redirect and its ``target`` share that looks like one: lower
    case (``en/``, ``wikipedia_de_all/``) or a single capital letter (an old ZIM namespace,
    ``A/``); at most two (a book and its namespace). A title's own "/" is kept (``en/AC/DC_(album)``
    -> ``AC/DC (album)``, not ``DC (album)``). Ambiguous by construction: a title of a source
    without prefixes that starts like one ("A/B testing" redirecting to "A/B_testing" in a new-style
    ZIM) loses that start, as every title did before.
    """
    title, tgt = native_id, target
    for _ in range(2):
        m = _ID_PREFIX.match(title)
        if not m or not tgt.startswith(m.group(0)):
            break
        title, tgt = title[m.end() :], tgt[m.end() :]
    return title.replace("_", " ").strip()


def _has_rows(table: Path) -> bool:
    """Whether a generation's ``redirects.sqlite`` holds any redirect. :meth:`Indexer.refine` creates
    the table for every generation, so its mere existence marked the trie stale on every release
    (review 2026-10-14 #1b). Unreadable: assumed to hold some."""
    if not table.is_file():
        return False
    try:
        with closing(sqlite3.connect(f"file:{table}?mode=ro", uri=True)) as db:
            return db.execute("SELECT 1 FROM redirects LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return True


class Indexer:
    """Owns the local index stores for one run (``close()`` when done)."""

    def __init__(
        self,
        vault: Vault,
        specs: Sequence[SourceSpec],
        adapters: Mapping[str, SourceAdapter],
        root: Path,
        index: TantivyIndex | Callable[[], TantivyIndex],
        feed: ChangeFeed | Callable[[], ChangeFeed],
        *,
        user_agent: str = "Whisipedia indexer",
        out: TextIO | None = None,
        clock: Callable[[], float] = time.monotonic,
        refinery: Path | None = None,
        map_root: Path | None = None,
        read_pace: Callable[[int], None] | None = None,
        storage_available: Callable[[], bool] | None = None,
    ) -> None:
        self.vault = vault
        # A cheap probe of the vault and Refinery mounts (wiring.storage_probes): asked after any
        # failure of a source, whatever its type. A soft mount's EIO, a pyarrow OSError without an
        # errno or a tantivy ValueError built from text is a storage outage when the mounts are gone,
        # and each later source would fail the same way, slowly, holding the index lock (2026-11-06).
        self.storage_available = storage_available
        # The refine's long reads of the vault (COD's 26.6 GB archive) share the library's NAS budget
        # (:func:`wsp_cli.bootstrap.ingest_pace`) through :attr:`Ctx.read_pace` (2026-11-06 review).
        self.read_pace = read_pace
        self.specs = {s.id: s for s in specs}
        self.adapters = adapters
        self.root = ensure_local(root)
        self.refinery = refinery or root / "refinery"  # [index] refinery_root: may be the NAS (ADR-0011)
        # Local id-map sidecars (ADR-0011): every reader here maps the id index from local disk, and a
        # generation's map is written as it goes live, so the API never builds one in a request.
        self.map_root = map_root
        self.work = root / "work"
        # Opened on first use: refining needs neither, and opening the index is not free.
        self._index = index if isinstance(index, TantivyIndex) else None
        self._open_index = None if isinstance(index, TantivyIndex) else index
        if hasattr(feed, "publish"):
            self._feed: ChangeFeed | None = cast(ChangeFeed, feed)
            self._open_feed: Callable[[], ChangeFeed] | None = None
        else:
            self._feed, self._open_feed = None, cast(Callable[[], ChangeFeed], feed)
        self._changed = False  # anything indexed this run (suggest is rebuilt once, in finish())
        # A batch of builds (one source each) leaves the rebuild to its last one: a full rebuild reads
        # every indexed title, about 30 minutes whatever the source (2026-10-16).
        self.defer_suggest = False
        self.user_agent = user_agent
        self.out = out
        self.clock = clock

    # --- stores --------------------------------------------------------------------------------

    @property
    def index(self) -> TantivyIndex:
        if self._index is None:
            assert self._open_index is not None
            self._index = self._open_index()
        return self._index

    @property
    def feed(self) -> ChangeFeed:
        if self._feed is None:
            assert self._open_feed is not None
            self._feed = self._open_feed()
        return self._feed

    def close(self) -> None:
        """Close whatever was opened (idempotent)."""
        try:
            if self._index is not None:
                self._index.close()
        finally:
            if self._feed is not None:
                self._feed.close()

    @_timed("index-finish")
    def finish(self, *, release_step: bool = False) -> None:
        """Rebuild the suggest trie once (bulk commits defer it) when a rebuild is due
        (:meth:`TantivyIndex.suggest_rebuild_due`); a small overlay on a fresh trie waits for a later
        run. Checked even when this run changed nothing, so a nightly build that finds everything
        indexed still folds a dirty trie once it is old (review 2026-10-14 #1c). With
        :attr:`defer_suggest` the changes are committed and the rebuild is left for a later run.
        ``release_step`` (the orchestrator's index step for one release): a fresh trie is not rebuilt
        for a large overlay; the nightly build folds it once the trie is old."""
        if self.defer_suggest:
            if self._changed:
                self.index.commit(rebuild_suggest=False)
                self._say("suggest: rebuild deferred (--no-suggest); left for a later run")
        elif self.index.suggest_rebuild_due(overlay=not release_step):
            started = self.clock()
            self.index.rebuild_suggest()
            self._say(f"suggest: rebuilt in {self.clock() - started:.1f}s; {memory_line()}")
        elif self._changed:
            # A release step leaves even a stale trie (a large overlay) to the nightly build.
            self.index.commit(rebuild_suggest=not release_step)
            self._say("suggest: rebuild not due (fresh trie); left for a later run")
        self._changed = False

    # --- helpers -------------------------------------------------------------------------------

    def _say(self, text: str) -> None:
        PROGRESS.info(text)  # the run log has every progress line, timestamped
        if self.out is not None:
            self.out.write(text + "\n")
            self.out.flush()

    def adapter_for(self, spec: SourceSpec) -> SourceAdapter | None:
        for key in (spec.adapter, spec.id):
            if key is not None and key in self.adapters:
                return self.adapters[key]
        return None

    def ctx(self, spec: SourceSpec, generation_id: str) -> Ctx:
        work = self.work / spec.id / generation_id
        work.mkdir(parents=True, exist_ok=True)
        return Ctx(
            source=spec,
            fetcher=OfflineFetcher(),
            workdir=work,
            user_agent=self.user_agent,
            read_pace=self.read_pace,
        )

    def _state(self) -> dict[str, str]:
        path = self.root / STATE_FILE
        return dict(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else {}

    def _save_state(self, state: Mapping[str, str]) -> None:
        _write_durably(self.root / STATE_FILE, json.dumps(dict(state), indent=1, sort_keys=True) + "\n")

    # --- refine --------------------------------------------------------------------------------

    def refined_dir(self, spec: SourceSpec, generation_id: str) -> Path:
        """Where a vault generation is refined: ``_parts/<gid>`` for a partitioned source (ADR-0010)."""
        if spec.partitioned:
            return part_dir(self.refinery, spec.id, generation_id)
        return generation_dir(self.refinery, spec.id, generation_id)

    @_timed("refine")
    def refine(
        self,
        spec: SourceSpec,
        generation: Generation,
        generation_path: Path,
        *,
        directory: Path | None = None,
    ) -> RefineResult:
        """Write the generation's documents to Refinery Parquet (skipped if already sealed), in its
        refined directory or ``directory``."""
        gid = generation.generation_id
        out_dir = directory or self.refined_dir(spec, gid)
        if is_sealed(out_dir):
            meta = json.loads((out_dir / SUCCESS_FILE).read_text(encoding="utf-8"))
            return RefineResult(int(meta.get("docs", 0)))
        adapter = self.adapter_for(spec)
        if adapter is None:
            raise LookupError(f"no adapter installed for {spec.id} ({spec.adapter})")
        if out_dir.exists():
            shutil.rmtree(out_dir)  # derived, local and unsealed: rebuild from the vault
        left_out = [0]  # documents the adapter left out (each logged by it, with its id)

        def note(_native: str, _why: str) -> None:
            left_out[0] += 1

        ctx = dataclasses.replace(self.ctx(spec, gid), on_skip=note)
        redirects = ctx.workdir / "redirects.sqlite"
        redirects.unlink(missing_ok=True)
        started, n = self.clock(), 0
        with (
            closing(sqlite3.connect(redirects)) as db,
            RefineryWriter(
                self.refinery, spec.id, gid, directory=out_dir, seal=refine_seal(adapter, spec)
            ) as writer,
        ):
            db.execute("CREATE TABLE redirects (target TEXT NOT NULL, alias TEXT NOT NULL)")
            for doc in self._documents(adapter, ctx, generation_path, db):
                writer.write([doc])
                n += 1
                if n % PROGRESS_EVERY == 0:
                    rate = n / max(self.clock() - started, 1e-6)
                    self._say(f"  refine {spec.id}/{gid}: {n:,} documents ({rate:,.0f}/s)")
            db.commit()
        dropped = f" ({left_out[0]:,} left out: invalid ids)" if left_out[0] else ""
        self._say(
            f"  refined {spec.id}/{gid}: {n:,} documents{dropped} in {self.clock() - started:.1f}s; "
            + memory_line()
        )
        return RefineResult(n, left_out=left_out[0])

    @staticmethod
    def _documents(
        adapter: SourceAdapter, ctx: Ctx, generation_path: Path, db: sqlite3.Connection
    ) -> Iterator[DocRecord]:
        if not isinstance(adapter, EntrySource):
            yield from adapter.documents(ctx, generation_path)
            return
        batch: list[tuple[str, str]] = []
        for entry in adapter.entries(ctx, generation_path):
            if isinstance(entry, Redirect):
                batch.append((entry.target, _alias_title(entry.native_id, entry.target)))
                if len(batch) >= 5_000:
                    db.executemany("INSERT INTO redirects VALUES (?, ?)", batch)
                    batch.clear()
            else:
                yield entry
        db.executemany("INSERT INTO redirects VALUES (?, ?)", batch)

    # --- index ---------------------------------------------------------------------------------

    @_timed("index-generation")
    def index_generation(
        self,
        spec: SourceSpec,
        generation_id: str,
        *,
        alias_generations: Sequence[str] = (),
        since: Path | None = None,
    ) -> SourceReport:
        """Bring the search index from the last indexed generation of ``spec`` to ``generation_id``.

        Order (each step idempotent, so a crash anywhere re-runs into the same result):

        1. the Refinery ``CURRENT`` pointer moves first, so the document store serves every document
           search can return (until the refresh ends, a removed document may 404; an added one never);
        2. the resumable refresh (index commits and feed records, part by part);
        3. redirect aliases of this generation and of ``alias_generations`` (set members);
        4. the indexed-generation state, last: until it is saved, a re-run resumes the refresh.

        The suggest trie is rebuilt once per run, in :meth:`finish`.

        ``since``: the refined copy the index holds, when it is not the indexed generation's own
        directory (:meth:`refine_again` replaced it): diff from it even if the generation id is the same.
        """
        state = self._state()
        previous = state.get(spec.id)
        new_dir = generation_dir(self.refinery, spec.id, generation_id)
        # The copy the index was built from: the replaced one when refine-again re-read the generation
        # (its own directory now holds the new copy: MedlinePlus, indexed with no documents and refined
        # again with 2,033, was refused, 2026-10-19).
        indexed_from = (
            since
            if since is not None
            else generation_dir(self.refinery, spec.id, previous)
            if previous
            else None
        )
        if (
            previous is not None
            and indexed_from is not None
            and _holds_documents(indexed_from)
            and not self.index.has_source(spec.id)
        ):
            # The state is trusted to diff from: with ``lexical/`` rebuilt alone, the run "indexed"
            # nothing (or only the changes) and reported success (audit 2026-10-12 #11).
            raise IndexStateError(
                f"{STATE_FILE} says {spec.id} is indexed at {previous}, but the lexical index holds none of "
                f"its documents (was {self.index.path} rebuilt alone?). Remove {self.root / STATE_FILE} "
                f"too (or only {spec.id!r} in it) to index again from the start "
                "(docs/runbooks/rebuild-indexes.md)"
            )
        if previous == generation_id and since is None:
            if not (self.root / CATALOG_DIR / f"{spec.id}.json").is_file():
                self.build_catalog(spec, generation_id)
            return SourceReport(spec.id, indexed=generation_id)
        new = self._reader(new_dir)
        old_dir = since or (generation_dir(self.refinery, spec.id, previous) if previous else None)
        old = self._reader(old_dir) if old_dir is not None and is_sealed(old_dir) else None
        if self.map_root is not None and ensure_id_map(new_dir, id_map_dir(self.map_root, new_dir)):
            self._say(f"  {spec.id}/{generation_id}: id map written")
        _write_durably(self.refinery / spec.id / CURRENT_FILE, generation_id + "\n")
        # A refine-again's old copy was refined by older code, perhaps without index fingerprints: derive
        # them, so a title it repaired reaches the index (2026-11-06: 739 Encyclopédie de
        # l'environnement titles did not). Only here: the nightly diff of a new generation from an old
        # one without them compares content alone, not reading every title of the library.
        # A large copy is diffed in files under the local work directory, not in memory: Stack Exchange's
        # 46.9 M documents needed 7.2 GB for it under a 4 GB ceiling (plan E, 2026-11-27).
        stats = refresh(
            self.index,
            self.feed,
            old,
            new,
            progress=self._say,
            derive_old=since is not None,
            work_dir=self.work / DIFF_DIR,
        )
        if any(_has_rows(p) for p in self._redirect_tables(spec.id, (generation_id, *alias_generations))):
            # Its redirects join the trie at the next due rebuild (within a day), not at once: a full
            # scan per Kiwix release (they all carry redirects) took 1.5 h each (review 2026-10-14).
            self.index.mark_suggest_dirty()
        self.index.commit(rebuild_suggest=False)
        self._changed = True
        state[spec.id] = generation_id
        self._save_state(state)
        live_map = id_map_dir(self.map_root, new_dir).name if self.map_root is not None else ""
        if (freed := self._prune_maps(spec.id, {previous or ""}, live_map)) > 0:
            self._say(f"  {spec.id}: {freed / 1e6:,.0f} MB of id maps of older generations removed")
        self.build_catalog(spec, generation_id, changed=stats.upserted + stats.deleted)
        self._say(
            f"  indexed {spec.id}/{generation_id}: +{stats.upserted:,} upserted, -{stats.deleted:,} removed; "
            + memory_line()
        )
        return SourceReport(spec.id, indexed=generation_id, upserted=stats.upserted, deleted=stats.deleted)

    def _prune_maps(self, source_id: str, keep: set[str], live_map: str) -> int:
        """Remove the local id maps of ``source_id`` other than ``live_map`` (the generation just
        indexed, as refined now) and those of the generations in ``keep`` (the one before it); returns
        the bytes freed. Every indexed PubMed update left a 787 MB map behind on the local disk
        (2026-10-26 review #10)."""
        if self.map_root is None:
            return 0
        root = self.map_root / source_id
        freed = 0
        for d in sorted(root.iterdir()) if root.is_dir() else ():
            gen, _, stamp = d.name.rpartition("-")
            if not d.is_dir() or not gen or len(stamp) != 16 or gen in keep or d.name == live_map:
                continue
            size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            shutil.rmtree(d, ignore_errors=True)
            freed += size
        return freed

    def _documents_in(self, source_id: str, generation_id: str) -> bool:
        """Whether a refined generation holds documents (unknown, e.g. deleted since: assumed so)."""
        return _holds_documents(generation_dir(self.refinery, source_id, generation_id))

    def purge(self, spec: SourceSpec) -> int:
        """Remove from the search index a source the registry no longer indexes (``index: false``).

        Its documents stay in the library (served as stored), so no change records are published; the
        source leaves ``index-state.json``. Idempotent: a crash leaves the rest for the next run.
        Before, such a source was only skipped, and what it had indexed stayed searchable for good
        (audit 2026-10-12 #13).
        """
        state = self._state()
        removed = 0
        if self.index.has_source(spec.id):
            removed = self._indexed_count(spec.id)
            self.index.delete_source(spec.id)
            self.index.commit(rebuild_suggest=False)
            self._changed = True
        if spec.id in state:
            del state[spec.id]
            self._save_state(state)
        if removed:
            self._say(
                f"{spec.id}: not indexed (registry index: false): {removed:,} documents removed from search"
            )
        return removed

    @_timed("index-partitioned")
    def index_partitioned(self, spec: SourceSpec, include: str | None = None) -> SourceReport:
        """Index the union of a partitioned source's current partitions (ADR-0010).

        The members are the vault's current set; ``include`` (a sealed generation about to be
        promoted, from the release pipeline) replaces the current generation of its partition. Members
        not refined yet are refined first; the set generation is composed (or reused) and indexed.
        """
        ids = [g.generation_id for g in self.vault.current_set(spec.id)]
        if include is not None:
            ids = [g for g in ids if partition_of(g) != partition_of(include)] + [include]
        if not ids:
            return SourceReport(spec.id, skipped="no current generation")
        sealed = {g.generation_id: g for g in self.vault.generations(spec.id)}
        members: list[Path] = []
        for gid in sorted(ids):
            out_dir = part_dir(self.refinery, spec.id, gid)
            if not is_sealed(out_dir):
                gen = sealed.get(gid)
                if gen is None or gen.status is not GenerationStatus.SEALED:
                    raise LookupError(f"{spec.id}/{gid} is not a sealed generation")
                self.refine(spec, gen, self.vault.generation_path(spec.id, gid))
            members.append(out_dir)
        set_id = compose_set(self.refinery, spec.id, members)
        self._say(f"  {spec.id}: set {set_id} of {len(members)} partition(s)")
        # Every member's aliases are applied before the state is saved (a crash cannot lose them).
        return self.index_generation(spec, set_id, alias_generations=sorted(ids))

    def build_catalog(
        self, spec: SourceSpec, generation_id: str, *, changed: int | None = None
    ) -> Path | None:
        """Precompute the portal/directory/random data of one indexed generation (derived, local).

        ``changed``: documents the generation upserted and removed against the one the catalog was
        built for; a small change is patched in (:func:`~wsp_index.catalog.patch_source_catalog`), a
        large or old one scanned again. ``None`` (``wsp index catalog``, a first catalog): scanned."""
        started = self.clock()
        if changed is not None:
            try:
                patched = patch_source_catalog(
                    self.refinery,
                    spec.id,
                    generation_id,
                    self.root / CATALOG_DIR,
                    changed,
                    map_root=self.map_root,
                )
            except Exception as exc:  # derived data: a full scan instead
                self._say(f"  catalog {spec.id}/{generation_id}: patch failed ({type(exc).__name__}: {exc})")
                patched = None
            if patched is not None:
                self._say(
                    f"  catalog {spec.id}/{generation_id}: patched ({changed:,} changed) in "
                    f"{self.clock() - started:.1f}s"
                )
                return patched
        cfg = CatalogConfig(featured=is_featured_source(spec), rank=self.index.static_rank())
        try:
            path = build_source_catalog(
                self.refinery, spec.id, generation_id, self.root / CATALOG_DIR, cfg, map_root=self.map_root
            )
        except Exception as exc:  # derived data: never fail an index build over it
            self._say(f"  catalog {spec.id}/{generation_id}: FAILED ({type(exc).__name__}: {exc})")
            return None
        self._say(f"  catalog {spec.id}/{generation_id}: built in {self.clock() - started:.1f}s")
        return path

    def _redirect_tables(self, source_id: str, generation_ids: Iterable[str]) -> list[Path]:
        """The ``redirects.sqlite`` of each refined generation (written by :meth:`refine`)."""
        return [self.work / source_id / gid / "redirects.sqlite" for gid in dict.fromkeys(generation_ids)]

    def _indexed_count(self, source_id: str) -> int:
        """Documents of ``source_id`` in its indexed generation (0 when unknown)."""
        gen = self._state().get(source_id)
        path = generation_dir(self.refinery, source_id, gen) / SUCCESS_FILE if gen else None
        try:
            return int(json.loads(path.read_text(encoding="utf-8")).get("docs", 0)) if path else 0
        except (OSError, ValueError):
            return 0

    def title_sources(self) -> TitleSources:
        """Titles and aliases of the indexed generations (the suggest trie's and the rank's inputs)."""
        return indexed_title_sources(self.refinery, self.work, self._state())

    # --- static rank (PageRank) ---------------------------------------------------------------

    def rank_due(self, config: RankConfig | None = None, *, now: float | None = None) -> RankDecision:
        """Whether :meth:`rank` would change the kept rank (:func:`wsp_index.linkrank.rank_due`): read
        from the seals and redirect tables of the current generations, not from their documents."""
        if not self.index.rank_path.is_file():
            return RankDecision(True, "no rank yet")
        try:
            current = self._rank_inputs(self._current_readers())
        except (OSError, ValueError) as exc:  # a seal the share refused for a moment: rank, as before
            return RankDecision(True, f"the current seals could not be read ({type(exc).__name__}: {exc})")
        stats = self.index.rank_path.with_name(STATS_FILE)
        return rank_due(stats, current, config=config or RankConfig(), now=now)

    def _rank_inputs(self, readers: Sequence[tuple[str, RefineryReader]]) -> dict[str, RankInput]:
        """What each of ``readers`` would bring to the link graph, from its seals and redirect tables
        (``OSError``/``ValueError`` when the share refuses one: the caller decides)."""
        current: dict[str, RankInput] = {}
        for sid, reader in readers:
            gen_dir = reader.dir
            members = set_members(gen_dir) or ()
            # A set's own seal knows its links only when every member's does: counted per member,
            # the ones sealed before the count are named instead.
            seals = [(m, part_dir(self.refinery, sid, m)) for m in members] or [
                (reader.generation_id, gen_dir)
            ]
            counts = [(name, library_links(d)) for name, d in seals]
            current[sid] = RankInput(
                generation=reader.generation_id,
                seal=seal_stamp(gen_dir),
                links=sum(n for _, n in counts if n is not None),
                aliases=any(
                    _has_rows(p) for p in self._redirect_tables(sid, (reader.generation_id, *members))
                ),
                unknown=tuple(name for name, n in counts if n is None),
                members=tuple(members),
            )
        return current

    def _link_free(self, readers: Sequence[tuple[str, RefineryReader]]) -> frozenset[str]:
        """The sources among ``readers`` whose links :meth:`rank` need not read
        (:func:`wsp_index.linkrank.link_free_sources`), judged for these very readers: the same list
        the rank then scans, so the rule is never applied to one generation and the scan to another.
        Anything unreadable: none (every source is read)."""
        try:
            inputs = self._rank_inputs(readers)
            free = link_free_sources(self.index.rank_path.with_name(STATS_FILE), inputs)
        except (OSError, ValueError):
            return frozenset()
        return frozenset(
            sid for sid, reader in readers if sid in free and inputs[sid].generation == reader.generation_id
        )

    def rank_if_due(self, config: RankConfig | None = None) -> bool:
        """:meth:`rank` when :meth:`rank_due` says so (the nightly build); returns whether it ran.
        ``wsp index rank`` always computes it."""
        decision = self.rank_due(config)
        if not decision.due:
            self._say(f"rank: kept ({decision.reason})")
            return False
        self._say(f"rank: due ({decision.reason})")
        self.rank(config)
        return True

    @_timed("rank")
    def rank(
        self, config: RankConfig | None = None, *, reuse: bool = False, full_scan: bool = False
    ) -> RankStats | None:
        """PageRank over every indexed source's current generation (``wsp index rank``).

        Writes ``lexical/static_rank.bin``, then uses it for suggest priors and the portal's
        featured articles. Re-runnable on its own; it reads only the Refinery and the index's aliases.

        The links of the sources the kept rank found link-free are not read again (:meth:`_link_free`),
        unless ``full_scan`` (``wsp index rank --full-scan``): the way to distrust that record.
        """
        readers = self._current_readers()
        if not readers:
            self._say("rank: nothing indexed")
            return None
        started = self.clock()
        stats: RankStats | None = None
        if reuse and self.index.rank_path.is_file():
            self._say(f"rank: reusing {self.index.rank_path.name} (computed earlier)")
            if not fence_path(self.index.rank_path).is_file():
                write_fence(self.index.rank_path)
        else:
            stats = compute_static_rank(
                readers,
                self.index.rank_path,
                self.work / "_rank",
                aliases=self.title_sources().iter_aliases(),
                config=config or RankConfig(),
                progress=self._say,
                link_free=frozenset() if full_scan else self._link_free(readers),
            )
            self._say(f"rank: {stats.line()}")
        rank = self.index.reload_static_rank()
        if rank is not None:
            # Suggest priors are the rank's features, read from the rank file: one trie rebuild.
            started_suggest = self.clock()
            self.index.mark_suggest_stale()
            self.index.commit()
            self._changed = False  # committed and in the trie: a finish() after this has nothing to do
            self._say(f"rank: suggest rebuilt in {self.clock() - started_suggest:.1f}s")
            for sid, reader in readers:
                spec = self.specs[sid]
                if is_featured_source(spec):
                    cfg = CatalogConfig(featured=True, rank=rank)
                    refresh_featured(
                        self.refinery,
                        sid,
                        reader.generation_id,
                        self.root / CATALOG_DIR,
                        cfg,
                        map_root=self.map_root,
                        progress=self._say,
                    )
        self._say(f"rank: done in {self.clock() - started:.1f}s")
        return stats

    # --- "did you mean" vocabulary ------------------------------------------------------------

    def _current_readers(self) -> list[tuple[str, RefineryReader]]:
        readers: list[tuple[str, RefineryReader]] = []
        for sid in sorted(self.specs):
            gen = current_generation(self.refinery, sid)
            if gen is not None and is_sealed(generation_dir(self.refinery, sid, gen)):
                readers.append((sid, self._reader(generation_dir(self.refinery, sid, gen))))
        return readers

    def _reader(self, gen_dir: Path) -> RefineryReader:
        map_dir = None if self.map_root is None else id_map_dir(self.map_root, gen_dir)
        return RefineryReader(gen_dir, map_dir=map_dir)

    def _spell_readers(self) -> list[tuple[str, RefineryReader]]:
        return [
            (sid, r) for sid, r in self._current_readers() if CATALOG_DOMAIN not in self.specs[sid].domain
        ]

    @staticmethod
    def _spell_inputs(readers: Sequence[tuple[str, RefineryReader]], config: SpellConfig) -> dict[str, Any]:
        """What a vocabulary is built from: each source's generation and the stamp of its seal (a
        generation refined again under the same id gets a new one), and the settings."""
        return {
            "config": repr(config),
            "sources": {sid: f"{r.generation_id}@{seal_stamp(r.dir)}" for sid, r in readers},
        }

    def spell_due(self, config: SpellConfig | None = None) -> tuple[bool, str]:
        """Whether :meth:`spell` would build a vocabulary other than the kept one, and why: compared
        with what it was built from (:data:`SPELL_INPUTS`), as :meth:`rank_due` compares the rank's.

        The nightly build skipped spell when its own run changed no document; a spell run that failed
        the night the documents changed was then never run again while the next nights changed
        nothing, and searches kept the old vocabulary (2026-11-06 review)."""
        path = self.index.path / SPELL_FILE
        if not path.is_file():
            return True, "no vocabulary yet"
        try:
            recorded = json.loads((self.index.path / SPELL_INPUTS).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return True, "what it was built from was not recorded"
        except (OSError, ValueError) as exc:
            return True, f"its record could not be read ({type(exc).__name__}: {exc})"
        try:
            current = self._spell_inputs(self._spell_readers(), config or SpellConfig())
        except (OSError, ValueError) as exc:  # a seal the share refused for a moment: build, as before
            return True, f"the current seals could not be read ({type(exc).__name__}: {exc})"
        if recorded != current:
            return True, "the indexed generations changed since it was built"
        return False, "built from the current generations"

    def spell_if_due(self, config: SpellConfig | None = None) -> bool:
        """:meth:`spell` when :meth:`spell_due` says so (the nightly build); returns whether it ran."""
        due, why = self.spell_due(config)
        if not due:
            self._say(f"spell: kept ({why})")
            return False
        self._say(f"spell: due ({why})")
        self.spell(config)
        return True

    @_timed("spell")
    def spell(self, config: SpellConfig | None = None) -> VocabStats | None:
        """Rebuild the spelling vocabulary from every indexed source (``wsp index spell``), except
        catalogues (registry domain ``catalog``): their records are book titles in hundreds of
        languages, not the words people search the library's text for. What it was built from is
        recorded once it is built (:data:`SPELL_INPUTS`, :meth:`spell_due`)."""
        readers = self._spell_readers()
        if not readers:
            self._say("spell: no indexed source to read")
            return None
        config = config or SpellConfig()
        inputs = self._spell_inputs(readers, config)  # the seals as read, not as they are after
        path = self.index.path / SPELL_FILE
        # Local disk, beside the index, not inside it: a full relex carries the index files over and
        # the kept counts stay valid for it (the same generations).
        cache = SpellCache(self.root / "spell-cache")
        stats = build_vocabulary(readers, path, config, progress=self._say, cache=cache)
        _write_durably(self.index.path / SPELL_INPUTS, json.dumps(inputs, indent=1, sort_keys=True) + "\n")
        self._say(
            f"spell: {stats.line()}; {cache.kept} vocabularies unchanged ({cache.near} of them changed "
            f"a little); {memory_line()}"
        )
        return stats

    # --- whole runs ----------------------------------------------------------------------------

    @_timed("reindex")
    def reindex(self, source_id: str) -> SourceReport:
        """Write every document of the indexed generation of a source to the search index again, in
        place, without change records: the index learned to read more of the same Refinery rows (long
        documents as passages, the byline of a book; 2026-10-16), which the content diff never sees."""
        spec = self.specs.get(source_id)
        if spec is None:
            return SourceReport(source_id, skipped="not in the registry")
        if spec.partitioned:
            return SourceReport(source_id, skipped="reindex is for unpartitioned sources")
        gid = self._state().get(source_id)
        gen_dir = generation_dir(self.refinery, source_id, gid) if gid else None
        if gid is None or gen_dir is None or not is_sealed(gen_dir):
            return SourceReport(source_id, skipped="not indexed yet")
        stats = refresh(self.index, None, None, self._reader(gen_dir), progress=self._say)
        self.index.commit(rebuild_suggest=False)
        self._changed = True
        self._say(f"{source_id}: {gid} written again ({stats.upserted:,} documents)")
        return SourceReport(source_id, indexed=gid, upserted=stats.upserted, deleted=stats.deleted)

    @_timed("refine-again")
    def refine_again(self, source_id: str, *, swap: bool = False, finish: bool = True) -> SourceReport:
        """Refine the current generation of a source once more and index what changed: the adapter
        learned to read more of the same files (LibreTexts pages were app stubs, 2026-10-16).

        The sealed refined copy is moved to ``<source>/_replaced/<generation>-<stamp>`` (the diff base;
        never deleted here) and ``_replaced/PENDING`` names it until the index has the new copy, so an
        interrupted run resumes from the same base instead of replacing the new copy again.

        A copy the library is reading cannot be moved: the NAS share refuses to rename a directory
        with a file open in it, and the API holds Gutenberg's open (2026-10-16). Then the new copy is
        refined into ``<source>/_staging/<generation>`` and the run stops there; ``swap=True`` (with
        the API stopped, a matter of seconds) moves the old copy aside and the staged one in, and the
        next run indexes it. ``finish=False``: as in :meth:`build`."""
        spec = self.specs.get(source_id)
        if spec is None:
            return SourceReport(source_id, skipped="not in the registry")
        if spec.partitioned or not searchable(spec):
            return SourceReport(source_id, skipped="refine-again is for indexed, unpartitioned sources")
        current = self.vault.current(source_id)
        if current is None:
            return SourceReport(source_id, skipped="no current generation")
        gid = current.generation_id
        out_dir = self.refined_dir(spec, gid)
        replaced = out_dir.parent / REPLACED_DIR
        pending = replaced / PENDING_FILE
        staged = out_dir.parent / STAGING_DIR / gid
        old_dir: Path | None = None
        if swap:
            if pending.is_file() or not is_sealed(staged):
                return SourceReport(source_id, skipped="nothing staged to swap in")
            old_dir = self._move_aside(out_dir, replaced, gid)
            staged.rename(out_dir)
            self._say(f"{source_id}: the staged copy of {gid} swapped in; the next run indexes it")
            return SourceReport(source_id, skipped="swapped; run --refine-again again to index it")
        if pending.is_file():
            old_dir = replaced / pending.read_text(encoding="utf-8").strip()
            self._say(f"{source_id}: resuming the refine-again from {old_dir.name}")
        elif is_sealed(out_dir):
            # Into _staging first, then a quick swap: moving the live copy aside before refining left
            # the source's documents unreadable for the whole refine (2026-10-26 review #9).
            result = self.refine(spec, current, self.vault.generation_path(source_id, gid), directory=staged)
            try:
                old_dir = self._move_aside(out_dir, replaced, gid)
            except PermissionError:
                self._say(
                    f"{source_id}: {gid} is in use and cannot be moved; the new copy is in {STAGING_DIR}"
                )
                return SourceReport(
                    source_id, skipped="staged; stop the API, run --refine-again --swap, start it again"
                )
            staged.rename(out_dir)
            self._say(f"{source_id}: {gid} refined again; the old copy is {REPLACED_DIR}/{old_dir.name}")
        result = self.refine(spec, current, self.vault.generation_path(source_id, gid))  # sealed: as is
        base = old_dir if old_dir is not None and is_sealed(old_dir) else None
        rep = self.index_generation(spec, gid, since=base)
        pending.unlink(missing_ok=True)
        if finish:
            self.finish()
        return SourceReport(
            source_id, ((gid, result.doc_count or 0),), rep.indexed, rep.upserted, rep.deleted
        )

    @staticmethod
    def _move_aside(out_dir: Path, replaced: Path, gid: str) -> Path:
        """Move a sealed refined copy to ``_replaced/`` and name it in ``PENDING``."""
        replaced.mkdir(parents=True, exist_ok=True)
        old_dir = replaced / f"{gid}-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}"
        out_dir.rename(old_dir)
        _write_durably(replaced / PENDING_FILE, old_dir.name + "\n")
        return old_dir

    def build(self, source_ids: Sequence[str] | None = None, *, finish: bool = True) -> list[SourceReport]:
        """Refine and index the vault's current generation of each source (for a partitioned source,
        every current partition). Older generations are not refined: nothing reads them until the
        history view asks, and refining them costs as much as the current one. Ends with
        :meth:`finish` (one suggest rebuild), unless ``finish=False``: the caller calls it after
        :meth:`rank`, whose new priors rebuild the trie anyway. The nightly build rebuilt it in finish()
        and again in rank, 50-115 min of NAS reads wasted a night (2026-11-05 deep dive)."""
        reports: list[SourceReport] = []
        wanted = list(source_ids) if source_ids else sorted(self.specs)
        for sid in wanted:
            # One source's failure is its own: an invalid id in Aozora Bunko ended the whole nightly
            # build after 45 minutes, and no other source was indexed (2026-11-06). It is reported
            # (a failed report, the run log's phase-error) and the caller exits non-zero; a stop
            # (interrupt, lock, memory) still ends the run.
            try:
                report = self._build_source(sid, explicit=bool(source_ids))
            except Exception as exc:
                if _stops_the_run(exc) or not self._storage_answers(sid):
                    raise
                report = self._source_failed(sid, exc)
            if report is not None:
                reports.append(report)
        if finish:
            self.finish()
        return reports

    def _build_source(self, sid: str, *, explicit: bool) -> SourceReport | None:
        """:meth:`build` for one source: None when there is nothing to say (a source not asked for by
        name that has no sealed generation, or that was never indexed)."""
        spec = self.specs.get(sid)
        if spec is None:
            return SourceReport(sid, skipped="not in the registry")
        if not searchable(spec):
            removed = self.purge(spec)
            if explicit or removed:
                return SourceReport(sid, deleted=removed, skipped="not indexed (registry index: false)")
            return None
        # CURRENT is read once, before the sealed generations are listed: a lane that promotes a new
        # generation while this source refines (a 16-minute crs-reports refine, 2026-11-07) leaves this
        # run on the one it refined, not on one with no Refinery copy (FileNotFoundError on its
        # _SUCCESS.json); the next run takes the new one.
        current = None if spec.partitioned else self.vault.current(sid)
        gens = [g for g in self.vault.generations(sid) if g.status is GenerationStatus.SEALED]
        if not gens:
            return SourceReport(sid, skipped="no sealed generation") if explicit else None
        if self.adapter_for(spec) is None:
            return SourceReport(sid, skipped=f"no adapter installed for {spec.adapter!r}")
        wanted = self.vault.current_set(sid) if spec.partitioned else [current] if current else []
        wanted_ids = {g.generation_id for g in wanted}
        self._say(f"{sid}: {len(gens)} sealed generation(s), {len(wanted_ids)} current")
        refined: list[tuple[str, int]] = []
        left_out = 0
        for g in gens:
            if g.generation_id not in wanted_ids or is_sealed(self.refined_dir(spec, g.generation_id)):
                continue
            result = self.refine(spec, g, self.vault.generation_path(sid, g.generation_id))
            refined.append((g.generation_id, result.doc_count or 0))
            left_out += result.left_out
        if spec.partitioned:
            rep = self.index_partitioned(spec)
            return SourceReport(
                sid, tuple(refined), rep.indexed, rep.upserted, rep.deleted, rep.skipped, left_out=left_out
            )
        if current is None:
            return SourceReport(sid, tuple(refined), skipped="no current generation", left_out=left_out)
        # A refine-again that was interrupted after its new copy was in place: the index still holds
        # the old one, and the generation id did not change. It diffs from the replaced copy named
        # in PENDING, not "already indexed" (2026-10-26 review #8).
        gid = current.generation_id
        pending = self.refined_dir(spec, gid).parent / REPLACED_DIR / PENDING_FILE
        base = None
        if pending.is_file():
            named = pending.parent / pending.read_text(encoding="utf-8").strip()
            base = named if named.name.startswith(f"{gid}-") and is_sealed(named) else None
        rep = self.index_generation(spec, gid, since=base)
        if base is not None and rep.indexed == gid:
            pending.unlink(missing_ok=True)
        return SourceReport(
            sid, tuple(refined), rep.indexed, rep.upserted, rep.deleted, rep.skipped, left_out=left_out
        )

    def _storage_answers(self, sid: str) -> bool:
        """Whether the storage still answers after ``sid`` failed (no probe: assumed so)."""
        if self.storage_available is None:
            return True
        try:
            ok = bool(self.storage_available())
        except Exception:  # a probe that cannot tell: the storage is not answering
            ok = False
        if not ok:
            log.error("%s failed and the storage does not answer: the build stops", sid)
        return ok

    def _source_failed(self, sid: str, exc: Exception) -> SourceReport:
        """Report a source whose build raised, and discard the index writes it left uncommitted (the
        next source's commit would publish them); its unsealed refine is rebuilt by the next run."""
        error = f"{type(exc).__name__}: {exc}"
        log.error("%s: build failed; going on with the other sources", sid, exc_info=exc)
        DIAG.error(
            f"index-source {sid} failed",
            extra={
                "fields": {"event": "phase-error", "phase": "index-source", "source": sid, "error": error}
            },
        )
        if self._index is not None:
            # Not caught: writes that cannot be discarded would be published by the next source's
            # commit, so a rollback that fails ends the run.
            self._index.rollback()
        self._say(f"{sid}: FAILED ({error})")
        return SourceReport(sid, error=error)


def indexed_title_sources(
    refinery: Path, work: Path, state: Mapping[str, str], *, read_mb_per_sec: float = 0.0
) -> TitleSources:
    """:class:`TitleSources` of the generations ``state`` (``index-state.json``) records as indexed: each
    one's Refinery reader and redirect tables (a set generation's are its members').
    ``read_mb_per_sec`` > 0 paces the scans (the Refinery on the NAS shares the site's link)."""
    sources: list[IndexedSource] = []
    for sid in sorted(state):
        gen_dir = generation_dir(refinery, sid, state[sid])
        if not is_sealed(gen_dir):
            continue
        gens = (state[sid], *(set_members(gen_dir) or ()))
        tables = tuple(work / sid / g / "redirects.sqlite" for g in dict.fromkeys(gens))
        sources.append(IndexedSource(sid, RefineryReader(gen_dir, map_ids=False), tables))
    limiter = RateLimiter(read_mb_per_sec * 1e6, burst_seconds=5.0) if read_mb_per_sec > 0 else None
    return TitleSources(sources, limiter=limiter)


def _holds_documents(refined: Path) -> bool:
    """Whether a refined copy holds documents (unknown, e.g. deleted since: assumed so)."""
    try:
        return int(json.loads((refined / SUCCESS_FILE).read_text(encoding="utf-8")).get("docs", 1)) > 0
    except (OSError, ValueError):
        return True
