"""The library's metadata as one immutable snapshot, refreshed in the background (audit 2026-10-11 #4).

Every Navigator page needs the site list, and ``/v1/system`` needs every source's generations, its
``CURRENT`` pointer, the degraded flags, the ledger and the operations status. On the NAS that is
thousands of SMB round trips (2.6-5 s warm, 10-20 s cold, recomputed on every request). Here it is
read by background threads into immutable values that requests only *look at*:

* :class:`LibrarySnapshot`: per source the current generation (and a partitioned source's current
  set), its generations and their directories; plus document counts. Swapped atomically.
* the operations status, the proposals, the ledger tail and the ledger verification: separate
  :class:`Refreshed` values with their own periods. Until the first ledger replay has finished,
  ``ledger_ok`` is ``None`` ("unknown") instead of blocking a request for tens of seconds.
* ZIM landing pages, which never change for a generation, computed once per generation.

With ``background=False`` (tests, the in-process CLI) nothing runs in the background: a value older
than its period is rebuilt by the request that needs it, and the vault is used directly.
"""

from __future__ import annotations

import asyncio
import logging
import os
import pickle
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from types import MethodType
from typing import Protocol, cast

from wsp_api.errors import ApiError, storage_unavailable
from wsp_api.schemas import OpsStatus, ProposalInfo
from wsp_api.seams import OpsProvider, VaultView, load_generation
from wsp_core.ids import make_doc_id
from wsp_core.model import Generation, GenerationStatus, LedgerEvent, SourceSpec
from wsp_core.ports import Catalog, Ledger

log = logging.getLogger(__name__)

MAX_LEDGER_TAIL = 500  # the largest ``ledger_tail`` /v1/system accepts
ZIM_ADAPTER = "kiwix-opds"
# Archives opened right after a start, before the first snapshot build (``LibraryState.open_first``):
# the ones other sources' pages render with (three on 2026-12-03: Wikipedia 118 GB, Wiktionary and
# Wikisource 8 GB each). No more than this many, whatever the registry comes to say.
FIRST_OPENS = 4


class HomeFinder(Protocol):
    def home(self, source_id: str, generation_id: str) -> str | None: ...


# --- values -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SourceState:
    current: Generation | None = None
    members: tuple[Generation, ...] = ()  # a partitioned source's current set (ADR-0010)
    # Oldest first, without their artifacts: every file of every generation held in memory grew with
    # the library (505,000 artifacts, a second copy during each refresh: 2026-10-23). The current one
    # and the members above keep theirs; :meth:`SnapshotVault.full` reads another's when asked.
    generations: tuple[Generation, ...] = ()
    paths: Mapping[str, Path] = field(default_factory=dict[str, Path])
    error: str | None = None  # the last refresh failed; the values are from the one before
    sizes: Mapping[str, tuple[int, int]] = field(default_factory=dict[str, tuple[int, int]])
    """Generation id -> (files, bytes): what the generation lists showed from the artifacts."""


_EMPTY = SourceState()


class _Failed:
    """A landing page that could not be read this time."""


_FAILED = _Failed()


@dataclass(frozen=True, slots=True)
class LibrarySnapshot:
    built_at: float  # time.monotonic()
    sources: Mapping[str, SourceState]
    doc_counts: Mapping[str, int | None]

    def source(self, source_id: str) -> SourceState:
        return self.sources.get(source_id, _EMPTY)

    def degraded(self) -> list[tuple[Generation, bool]]:
        """Degraded generations (with "is it current") of every source, by source id."""
        out: list[tuple[Generation, bool]] = []
        for sid in sorted(self.sources):
            st = self.sources[sid]
            cur = None if st.current is None else st.current.generation_id
            out += [
                (g, g.generation_id == cur) for g in st.generations if g.status is GenerationStatus.DEGRADED
            ]
        return out


def build_snapshot(
    vault: VaultView,
    specs: Sequence[SourceSpec],
    catalog: Catalog,
    previous: LibrarySnapshot | None = None,
) -> LibrarySnapshot:
    """Read every source's metadata. A source that fails keeps its previous values, marked with the error."""
    sources: dict[str, SourceState] = {}
    counts: dict[str, int | None] = {}
    for spec in specs:
        try:
            full = sorted(vault.generations(spec.id), key=lambda g: g.generation_id)
            sizes = {g.generation_id: (len(g.artifacts), sum(a.size for a in g.artifacts)) for g in full}
            gens = tuple(replace(g, artifacts=()) for g in full)
            del full
            current = vault.current(spec.id)
            # A partitioned source's current set is light too: CIA's batches alone will be a million
            # files (its sizes are in ``sizes``; :meth:`SnapshotVault.full` reads a member's files).
            members = (
                tuple(replace(g, artifacts=()) for g in vault.current_set(spec.id))
                if spec.partitioned
                else ()
            )
            usable = {g.generation_id for g in gens if g.status is not GenerationStatus.STAGING}
            paths = {gid: vault.generation_path(spec.id, gid) for gid in sorted(usable)}
            sources[spec.id] = SourceState(current, members, gens, paths, sizes=sizes)
        except Exception as exc:
            log.warning("snapshot: cannot read %s: %s", spec.id, exc)
            old = previous.source(spec.id) if previous is not None else _EMPTY
            sources[spec.id] = SourceState(
                old.current, old.members, old.generations, old.paths, str(exc), sizes=old.sizes
            )
        try:
            counts[spec.id] = catalog.doc_count(spec.id)
        except Exception:
            counts[spec.id] = None if previous is None else previous.doc_counts.get(spec.id)
    return LibrarySnapshot(time.monotonic(), sources, counts)


SNAPSHOT_CACHE_VERSION = 2  # 2: generations without artifacts, and their sizes


def save_snapshot(path: Path, snap: LibrarySnapshot) -> None:
    """Write ``snap`` atomically to ``path`` (local disk; a failure only costs a slower next start)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        with tmp.open("wb") as fh:
            pickle.dump(
                (SNAPSHOT_CACHE_VERSION, snap.sources, snap.doc_counts), fh, protocol=pickle.HIGHEST_PROTOCOL
            )
        tmp.replace(path)
    except Exception as exc:  # never fail a refresh over its cache
        log.warning("could not save the library snapshot to %s: %s", path, exc)


def load_snapshot(path: Path, specs: Sequence[SourceSpec]) -> LibrarySnapshot | None:
    """The snapshot saved by :func:`save_snapshot`, if readable, of this version and these sources.

    The file is the server's own output on local disk (ADR-0002), never data from upstream.
    """
    try:
        with path.open("rb") as fh:
            version, sources, counts = pickle.load(fh)  # noqa: S301 - our own local cache file
    except FileNotFoundError:
        return None
    except Exception as exc:
        log.warning("ignoring an unreadable library snapshot %s: %s", path, exc)
        return None
    if version != SNAPSHOT_CACHE_VERSION:
        return None
    # A source added to the registry since the file was saved is simply not known yet (an empty state
    # until the first fresh build). Refusing the whole file made every request after a restart wait
    # for a full build over the NAS: 15+ minutes of 503s after one new source (2026-10-16).
    ids = {s.id for s in specs}
    return LibrarySnapshot(
        time.monotonic(),
        {k: v for k, v in sources.items() if k in ids},
        {k: v for k, v in counts.items() if k in ids},
    )


# --- a value refreshed on a period ------------------------------------------------------------------


class Refreshed[T]:
    """A value rebuilt every ``every`` seconds: by a background thread (``background``), or by the
    first caller that finds it older than that (single-flight: concurrent callers share one build)."""

    def __init__(self, name: str, build: Callable[[], T], *, every: float, background: bool) -> None:
        self.name = name
        self._build = build
        self.every = every
        self.background = background
        self._value: tuple[float, T] | None = None
        self._ready = threading.Event()
        self._build_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.after: Callable[[T], None] | None = None  # runs after each background build
        self.errors = 0

    @property
    def ready(self) -> bool:
        return self._ready.is_set()

    def peek(self) -> T | None:
        value = self._value
        return None if value is None else value[1]

    def age(self) -> float | None:
        value = self._value
        return None if value is None else time.monotonic() - value[0]

    def seed(self, value: T) -> None:
        """Publish ``value`` (e.g. loaded from disk) as already stale, so the next build replaces it."""
        self._value = (time.monotonic() - self.every - 1.0, value)
        self._ready.set()

    def refresh(self) -> T:
        """Build now (in this thread) and publish the result."""
        with self._build_lock:
            started = time.monotonic()
            value = self._build()
            self._value = (started, value)
            self._ready.set()
            return value

    def get(self) -> T | None:
        """The value. In background mode: the latest one, or ``None`` before the first build. Otherwise
        rebuilt here when older than ``every`` (or never built)."""
        if self.background:
            return self.peek()
        current = self._value
        if current is not None and time.monotonic() - current[0] < self.every:
            return current[1]
        with self._build_lock:  # another caller may have just rebuilt it
            current = self._value
            if current is not None and current[0] >= time.monotonic() - self.every and self.every > 0:
                return current[1]
            started = time.monotonic()
            value = self._build()
            self._value = (started, value)
            self._ready.set()
            return value

    def wait(self, timeout: float) -> T | None:
        """Background mode: wait up to ``timeout`` for the first build."""
        if not self.background:
            return self.get()
        self._ready.wait(timeout)
        return self.peek()

    def poke(self) -> None:
        """Ask the background thread to rebuild now."""
        self._wake.set()

    def start(self) -> None:
        if not self.background or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name=f"refresh-{self.name}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                value = self.refresh()
                if self.after is not None:
                    self.after(value)
            except Exception:
                self.errors += 1
                log.warning("refreshing %s failed", self.name, exc_info=True)
            self._wake.wait(self.every)
            self._wake.clear()


# --- the API's view of the library ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StateSettings:
    background: bool = False
    snapshot_seconds: float = 0.0
    ops_seconds: float = 0.0
    ledger_verify_seconds: float = 300.0
    wait_seconds: float = 20.0  # background: how long a request waits for the very first snapshot
    # Local file holding the last snapshot: a restarted server answers from it at once while the
    # first fresh build (thousands of NAS round trips, a minute or more) runs. None: memory only.
    cache_file: Path | None = None


class LibraryState:
    """Snapshot, ops, proposals and ledger for the routes (see the module docstring)."""

    def __init__(
        self,
        *,
        vault: VaultView,
        specs: Sequence[SourceSpec],
        catalog: Catalog,
        ledger: Ledger,
        ops: OpsProvider | None,
        clock: Callable[[], datetime],
        settings: StateSettings,
        storage_ok: Callable[[], bool] | None = None,
    ) -> None:
        self.settings = settings
        self._storage_ok = storage_ok
        self._catalog = catalog
        self._vault = vault
        self._specs = list(specs)
        self._ledger = ledger
        self._ops_provider = ops
        self._clock = clock
        self._homes: dict[tuple[str, str], str | None] = {}
        self._homes_lock = threading.Lock()
        self.home_finder: HomeFinder | None = None
        self._first_opens: threading.Thread | None = None
        self._stopped = threading.Event()
        bg = settings.background
        self.core = Refreshed(
            "snapshot",
            self._build_snapshot,
            every=settings.snapshot_seconds,
            background=bg,
        )
        self.core.after = self._after_snapshot
        if bg and settings.cache_file is not None:
            cached = load_snapshot(settings.cache_file, self._specs)
            if cached is not None:
                self.core.seed(cached)  # served until the first fresh build replaces it
        self.ops = Refreshed("ops", self._build_ops, every=settings.ops_seconds, background=bg)
        self.proposals = Refreshed(
            "proposals",
            lambda: tuple(ops.proposals(None)) if ops is not None else (),
            every=settings.ops_seconds,
            background=bg,
        )
        self.ledger_tail = Refreshed(
            "ledger-tail",
            lambda: tuple(ledger.tail(MAX_LEDGER_TAIL)),
            every=settings.ops_seconds,
            background=bg,
        )
        self.ledger_ok = Refreshed(
            "ledger-verify", ledger.verify, every=settings.ledger_verify_seconds, background=bg
        )
        self.vault: VaultView = SnapshotVault(self, vault) if bg else vault

    @property
    def parts(self) -> tuple[Refreshed[object], ...]:
        return (self.core, self.ops, self.proposals, self.ledger_tail, self.ledger_ok)  # pyright: ignore[reportReturnType]

    def start(self) -> None:
        for part in self.parts:
            part.start()
        if self.background and self._first_opens is None:
            # The snapshot kept from the last run, looked at here: a first build that is quick must
            # not hand this thread the fresh one, and two openers the same archives.
            seed = self.core.peek()
            self._first_opens = threading.Thread(
                target=self.open_first, args=(seed,), name="zim-first", daemon=True
            )
            self._first_opens.start()

    def stop(self) -> None:
        self._stopped.set()
        for part in self.parts:
            part.stop()

    def open_first(self, seed: LibrarySnapshot | None) -> int:
        """Open the archives readers ask for first, at once after a start: the archives of the
        snapshot kept from the last run that other sources' pages render with (:func:`warm_order`),
        at most :data:`FIRST_OPENS`, one at a time in a thread of its own. How many it opened.

        The opener ahead of readers (:meth:`_find_homes`) follows a snapshot build, and the first
        one after a start takes minutes of the share's time: on 2026-12-03 it began ten minutes
        after the restart, and a reader 12 s after it started the 119 GB Wikipedia's open with
        their own request (49 s, then 503). Nothing waits for this: not the start, not a request
        (one for an archive being opened here waits on the same open), not the snapshot. With no
        snapshot kept (a first start), or a storage that does not answer, it does nothing, and
        :meth:`_find_homes` opens them as before. ``seed``: that snapshot. A source given a new
        generation while the server was down has its old archive opened here (the kept snapshot
        knows no other) and its new one by :meth:`_find_homes`: share time lost, nothing else. A
        stop is seen between two archives, and ends the open under way without a line in the log
        (the reader is closed under it); the thread is a daemon's and holds nothing."""
        opener = getattr(self.home_finder, "open_landing", None)
        if seed is None or not callable(opener):
            return 0
        opened = 0
        for spec in [s for s in rendered_with(self._specs) if s.adapter == ZIM_ADAPTER][:FIRST_OPENS]:
            cur = seed.source(spec.id).current
            if cur is None:
                continue
            if self._stopped.is_set():
                break
            if self._storage_ok is not None and not self._storage_ok():
                log.warning("the storage does not answer: no archive is opened ahead of the first snapshot")
                break
            started = time.monotonic()
            try:
                done = opener(spec.id, cur.generation_id)
            except Exception as exc:  # a share that went away under it: the next snapshot's opener tries
                if self._stopped.is_set():
                    break
                log.warning("could not open %s/%s after the start: %s", spec.id, cur.generation_id, exc)
                continue
            if self._stopped.is_set():
                # The server stopped during the open and closed the reader under it (:meth:`stop`
                # comes first): "not open" is the stop's doing, and a restart must not log an
                # archive that does not open (verification of D1b, 2026-12-03).
                break
            took = time.monotonic() - started
            # A warning so that it is seen: the server's log shows warnings and up, and this line is
            # how a restart tells that its largest archives were open before a reader asked.
            if done:
                opened += 1
                log.warning("opened %s/%s after the start in %.0f s", spec.id, cur.generation_id, took)
            elif done is False:
                log.warning("could not open %s/%s after the start (%.0f s)", spec.id, cur.generation_id, took)
        return opened

    @property
    def background(self) -> bool:
        return self.settings.background

    # --- the snapshot ---

    def snapshot(self) -> LibrarySnapshot:
        snap = self.core.wait(self.settings.wait_seconds) if self.background else self.core.get()
        if snap is None:
            raise ApiError(503, "warming_up", "the library index is still loading; try again shortly")
        return snap

    async def run[R](self, fn: Callable[[], R]) -> R:
        """Run a snapshot-only computation: inline when the snapshot is in memory (server), else in a
        worker thread (it may read the vault)."""
        if self.background and self.core.ready:
            return fn()
        return await asyncio.to_thread(fn)

    def _build_snapshot(self) -> LibrarySnapshot:
        """A snapshot is not built from a share that is away. Not mounted, its folders read as empty
        without an error: the build would publish a library with nothing in it, and save that to the
        cache file a restart serves from (2026-11-26 review). The one in hand stays; with none, the
        answer is "try again"."""
        previous = self.core.peek()
        if self._storage_ok is not None and not self._storage_ok():
            if previous is None:
                raise storage_unavailable()
            return previous
        return build_snapshot(self._vault, self._specs, self._catalog, previous)

    def _build_ops(self) -> OpsStatus | None:
        return None if self._ops_provider is None else self._ops_provider.status(self._clock())

    # --- ZIM landing pages ---

    def home_doc_id(self, spec: SourceSpec, current: Generation | None) -> str | None:
        """Landing page of a Kiwix site (ZIM main page, or a bundle's book list). Cached per generation;
        in the server it is computed by the snapshot refresher, never by a request."""
        if current is None or spec.adapter != ZIM_ADAPTER or self.home_finder is None:
            return None
        key = (spec.id, current.generation_id)
        with self._homes_lock:
            if key in self._homes or self.background:
                return self._homes.get(key)
        native = self._home(spec.id, current.generation_id)
        if isinstance(native, _Failed):
            return None
        with self._homes_lock:
            self._homes[key] = native
        return native

    def _home(self, source_id: str, generation_id: str) -> str | _Failed | None:
        """The landing page's doc id, ``None`` when there is none, :data:`_FAILED` when it could not be
        read (not remembered: the next refresh tries again; a cold open of a 100 GB ZIM over SMB can
        outlast the reader's timeout, and the worker keeps the archive once it is open)."""
        assert self.home_finder is not None
        try:
            native = self.home_finder.home(source_id, generation_id)
        except Exception as exc:
            log.warning("cannot read the landing page of %s/%s yet: %s", source_id, generation_id, exc)
            return _FAILED
        return None if native is None else make_doc_id(source_id, native)

    def _after_snapshot(self, snap: LibrarySnapshot) -> None:
        if self.settings.cache_file is not None:
            save_snapshot(self.settings.cache_file, snap)
        self._find_homes(snap)

    def _find_homes(self, snap: LibrarySnapshot) -> None:
        """After a background snapshot: landing pages of current Kiwix generations not known yet.
        This also opens each current ZIM once, so the first page view does not wait for it."""
        if self.home_finder is None:
            return
        for spec in warm_order(self._specs):
            cur = snap.source(spec.id).current
            if spec.adapter != ZIM_ADAPTER or cur is None:
                continue
            key = (spec.id, cur.generation_id)
            with self._homes_lock:
                if key in self._homes:
                    continue
            opener = getattr(self.home_finder, "open_landing", None)
            if callable(opener):
                opener(*key)  # one cold open at a time, however long (ZimAssetStore.open_landing)
            native = self._home(*key)
            warm = getattr(self.home_finder, "warm_soon", None)
            if callable(warm):
                warm(*key)  # every archive of the generation, in the background
            if isinstance(native, _Failed):
                continue
            with self._homes_lock:
                self._homes[key] = native


def warm_order(specs: Sequence[SourceSpec]) -> list[SourceSpec]:
    """Sources in the order their archives are opened after a start: first the ones other sources'
    pages render with (``access.rendition``: the Wikipedia, Wiktionary and Wikisource ZIMs), then the
    rest in registry order. In registry order the 127 GB Wikipedia ZIM opened after Stack Exchange's
    181 archives, and every encyclopedia page timed out for an hour after each restart (2026-10-16)."""
    served = {s.id for s in rendered_with(specs)}
    return sorted(specs, key=lambda s: s.id not in served)  # stable: registry order within each group


def rendered_with(specs: Sequence[SourceSpec]) -> list[SourceSpec]:
    """The sources other sources' pages render with (``access.rendition``), in registry order."""
    served: set[str] = set()
    for spec in specs:
        access = spec.raw.get("access")
        rules = cast(Mapping[str, object], access).get("rendition") if isinstance(access, Mapping) else None
        for rule in cast(list[object], rules) if isinstance(rules, list) else []:
            if isinstance(rule, Mapping):
                served.add(str(cast(Mapping[str, object], rule).get("source", "")))
    return [s for s in specs if s.id in served]


class SnapshotVault:
    """:class:`VaultView` answered from the latest snapshot: no NAS access on the request path."""

    def __init__(self, state: LibraryState, vault: VaultView) -> None:
        self._state = state
        self._vault = vault
        self._full: OrderedDict[tuple[str, str], Generation] = OrderedDict()
        self._full_lock = threading.Lock()

    @property
    def root(self) -> object:
        return getattr(self._vault, "root", None)

    def _source(self, source_id: str) -> SourceState:
        return self._state.snapshot().source(source_id)

    def current(self, source_id: str) -> Generation | None:
        return self._source(source_id).current

    def current_set(self, source_id: str) -> Sequence[Generation]:
        st = self._source(source_id)
        return st.members or ([st.current] if st.current is not None else [])

    def generations(self, source_id: str) -> Sequence[Generation]:
        """Every generation, without its artifacts (:meth:`full` has them)."""
        return self._source(source_id).generations

    def full(self, gen: Generation) -> Generation:
        """``gen`` with its artifacts: a source's current generation as the snapshot keeps it, any other
        (an older one, a partitioned source's member) read once from the vault (its manifest) and kept
        while it is among the recent."""
        st = self._source(gen.source_id)
        if st.current is not None and st.current.generation_id == gen.generation_id:
            return st.current  # the source's current generation keeps its artifacts
        if gen.artifacts or not st.sizes.get(gen.generation_id, (0, 0))[0]:
            return gen  # it lists no files: nothing to read
        key = (gen.source_id, gen.generation_id)
        with self._full_lock:
            hit = self._full.get(key)
            if hit is not None:
                self._full.move_to_end(key)
                return hit
        loaded = load_generation(self._vault, gen.source_id, gen.generation_id) or gen
        with self._full_lock:
            self._full[key] = loaded
            self._full.move_to_end(key)
            while len(self._full) > 1 and sum(len(g.artifacts) for g in self._full.values()) > FULL_ARTIFACTS:
                self._full.popitem(last=False)
        return loaded

    def generation_path(self, source_id: str, generation_id: str) -> Path:
        found = self._source(source_id).paths.get(generation_id)
        return found if found is not None else self._vault.generation_path(source_id, generation_id)


FULL_ARTIFACTS = 100_000  # artifacts of older generations kept read (about 70 MB)


# --- source -> domain memo (until FileVault caches it itself) ----------------------------------------


def memoize_domains(vault: object, *, ttl: float = 300.0) -> bool:
    """Cache ``vault.domain_of`` for ``ttl`` seconds per source.

    ``FileVault.domain_of`` lists every domain directory of the library and staging trees on each call
    (an SMB round trip per domain), and every path helper calls it: about 3 s per pass over 79 sources
    (audit #4). The domain of a source changes only when an operator moves it, so a few minutes of
    staleness is harmless. Returns whether a memo was installed. TODO(vault): cache in FileVault.
    """
    original = getattr(vault, "domain_of", None)
    if not isinstance(original, MethodType) or not hasattr(vault, "__dict__"):
        return False
    lookup: Callable[[str], str] = original
    memo: dict[str, tuple[float, str]] = {}
    lock = threading.Lock()

    def domain_of(source_id: str) -> str:
        now = time.monotonic()
        with lock:
            hit = memo.get(source_id)
        if hit is not None and now - hit[0] < ttl:
            return hit[1]
        domain = lookup(source_id)
        with lock:
            memo[source_id] = (now, domain)
        return domain

    vault.__dict__["domain_of"] = domain_of
    return True


def proposals_with(items: Iterable[ProposalInfo], status: str | None) -> list[ProposalInfo]:
    return sorted(
        (p for p in items if status is None or p.status == status), key=lambda p: p.id, reverse=True
    )


def tail(events: Sequence[LedgerEvent], n: int) -> list[LedgerEvent]:
    return list(events[-n:]) if n > 0 else []
