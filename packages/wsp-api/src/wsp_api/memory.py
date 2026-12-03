"""Where the API's memory is: ``GET /v1/system/memory`` (and ``POST /v1/system/memory/trim``).

2026-10-23: the API held 4.3 GB of anonymous memory after 26 hours, with every cache it keeps
bounded, and nothing said which part was growing. The report splits it: the process (resident,
anonymous, swapped), glibc's heap (in use, and free but kept: fragmentation), Arrow's memory pool,
the document readers it holds open and what they are estimated to cost, the garbage collector, and,
when tracing was turned on at start (``WSP_DIAG_TRACEMALLOC=<frames>``), the lines that allocated
the most Python memory. ``trim`` returns glibc's and Arrow's free memory to the system and says how
much the process shrank: a large drop is fragmentation, not a leak.

2026-12-03 (trawl 2026-11-10, M1): the report also says what kind of mapping the resident memory is
in (glibc's main heap, its other arenas, the gigabyte reservations of Arrow's mimalloc, the rest of
the anonymous memory, mapped files), the service's cgroup, the worker processes, the threads and
the open files; the readers are found where the server keeps them (they were ``null`` in
production); and :class:`Keeper` lets idle readers go and trims the heap on a timer.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import gc
import logging
import os
import re
import threading
import time
import tracemalloc
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

log = logging.getLogger(__name__)

TRACE_ENV = "WSP_DIAG_TRACEMALLOC"


def start_tracing_from_env(environ: Mapping[str, str] | None = None) -> bool:
    """Start ``tracemalloc`` when ``WSP_DIAG_TRACEMALLOC`` names a frame count (a few: it costs memory
    and time on every allocation). Only allocations after the start are seen."""
    value = (os.environ if environ is None else environ).get(TRACE_ENV, "").strip()
    if not value.isdigit() or int(value) <= 0 or tracemalloc.is_tracing():
        return False
    tracemalloc.start(min(int(value), 25))
    return True


class _MallInfo2(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_size_t)
        for name in (
            "arena",
            "ordblks",
            "smblks",
            "hblks",
            "hblkhd",
            "usmblks",
            "fsmblks",
            "uordblks",
            "fordblks",
            "keepcost",
        )
    ]


def _libc() -> Any:
    name = ctypes.util.find_library("c")
    return None if name is None else ctypes.CDLL(name)


def _status() -> dict[str, int]:
    """``/proc/self/status`` sizes in MB."""
    out: dict[str, int] = {}
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                if key in ("VmRSS", "RssAnon", "RssFile", "RssShmem", "VmSwap", "VmHWM"):
                    out[key] = int(rest.split()[0]) // 1024
    except OSError:
        pass
    return out


def _glibc() -> dict[str, int] | None:
    libc = _libc()
    fn = getattr(libc, "mallinfo2", None) if libc is not None else None
    if fn is None:
        return None
    fn.restype = _MallInfo2
    info = cast(_MallInfo2, fn())
    mb = 1024 * 1024
    return {
        "heap_mb": int(info.arena) // mb,  # sbrk'd main heap and arenas
        "mmapped_mb": int(info.hblkhd) // mb,  # large blocks mapped on their own
        "in_use_mb": int(info.uordblks) // mb,
        "free_kept_mb": int(info.fordblks) // mb,  # freed but not returned: fragmentation
    }


def _arrow() -> dict[str, Any] | None:
    try:
        import pyarrow as pa
    except ImportError:
        return None
    pool = pa.default_memory_pool()
    return {
        "backend": pool.backend_name,
        "allocated_mb": pa.total_allocated_bytes() // (1024 * 1024),
        "peak_mb": None if (peak := pool.max_memory()) is None else peak // (1024 * 1024),
    }


def _holders(services: Any) -> list[tuple[str, Any]]:
    """What holds Refinery readers open, by name: the document store (the server wraps it:
    ``RefineryDocuments.store``; the report looked for the readers on the wrapper and said ``null``
    in production) and the catalog (random picks)."""
    documents = getattr(services, "documents", None)
    found = [
        ("documents", getattr(documents, "store", documents)),
        ("catalog", getattr(services, "catalog", None)),
    ]
    return [(name, holder) for name, holder in found if callable(getattr(holder, "open_readers", None))]


def _held(holder: Any) -> dict[str, Any]:
    mb = 1024 * 1024
    rows = sorted(
        (
            (cost // mb, source, gen)
            for source, gen, cost in cast(Sequence[tuple[str, str, int]], holder.open_readers())
        ),
        reverse=True,
    )
    return {
        "open": len(rows),
        "estimated_mb": sum(cost for cost, _, _ in rows),
        "largest": [{"source": src, "generation": gen, "estimated_mb": cost} for cost, src, gen in rows[:10]],
    }


def _readers(services: Any) -> dict[str, Any] | None:
    """The open readers of the document store and their estimated cost (an upper estimate:
    ``wsp_index.docstore``), and under ``catalog`` those random picks hold."""
    holders = dict(_holders(services))
    store = holders.get("documents")
    if store is None:
        return None
    out = _held(store)
    out["budget_mb"] = int(getattr(store, "memory_budget", 0)) // (1024 * 1024)
    catalog = holders.get("catalog")
    out["catalog"] = None if catalog is None else _held(catalog)
    return out


_MAP = re.compile(r"^([0-9a-f]+)-([0-9a-f]+) (\S+) \S+ \S+ \S+\s*(.*)$")
_GIB = 1 << 30


def _map_kind(start: int, size: int, name: str) -> str:
    if name == "[heap]":
        return "glibc_main_heap"
    if name.startswith("/"):
        return "shared_memory" if name.startswith(("/dev/zero", "/dev/shm", "/memfd")) else "files"  # noqa: S108 - a name read, not a file made
    if name not in ("", "[anon]") and not name.startswith("[anon:"):
        return "other"  # stacks, vdso
    if size >= _GIB:
        return "anon_gib_reservations"  # mimalloc's arenas (Arrow): 1 GiB each, resident where used
    if start % (64 << 20) == 0 and size <= 64 << 20:
        return "glibc_other_arenas"  # a non-main arena's heaps are 64 MiB, aligned
    return "anon_other"  # Python's small-object arenas, large blocks, thread stacks


def _maps(path: str = "/proc/self/smaps") -> dict[str, dict[str, int]] | None:
    """Resident and swapped MB of the process by kind of mapping (one pass over ``smaps``, which
    walks the page tables: the route runs the report in a worker thread). It is how a later report
    says which allocator the anonymous memory sits in: glibc's counters see only glibc, and Arrow's
    only what is allocated, not what mimalloc keeps. The kinds are an estimate from sizes and
    addresses (:func:`_map_kind`): an arena heap merged with a neighbouring mapping counts as
    ``anon_other``, and any anonymous mapping of 1 GiB or more as a mimalloc arena."""
    kb: dict[str, list[int]] = {}
    kind = "other"
    try:
        with open(path, encoding="ascii", errors="replace") as fh:
            for line in fh:
                m = _MAP.match(line)
                if m is not None:
                    start, end = int(m[1], 16), int(m[2], 16)
                    kind = _map_kind(start, end - start, m[4].strip())
                elif line.startswith(("Rss:", "Swap:")):
                    cell = kb.setdefault(kind, [0, 0])
                    cell[0 if line.startswith("Rss:") else 1] += int(line.split()[1])
    except (OSError, ValueError):
        return None
    return {k: {"resident_mb": v[0] // 1024, "swapped_mb": v[1] // 1024} for k, v in sorted(kb.items())}


def _cgroup(root: Path = Path("/sys/fs/cgroup"), own: str = "/proc/self/cgroup") -> dict[str, int] | None:
    """The service's cgroup in MB (v2): what the unit's ``MemoryHigh`` is compared with. The workers
    and the page cache of the mapped index are charged there too."""
    try:
        rel = next(
            line.split("::", 1)[1].strip()
            for line in Path(own).read_text().splitlines()
            if line.startswith("0::")
        )
        base = root / rel.lstrip("/")
        mb = 1024 * 1024
        out = {"current": int((base / "memory.current").read_text()) // mb}
        for line in (base / "memory.stat").read_text().splitlines():
            key, _, value = line.partition(" ")
            if key in ("anon", "file", "file_mapped", "shmem", "slab"):
                out[key] = int(value) // mb
        for name in ("memory.peak", "memory.swap.current"):
            with contextlib.suppress(OSError, ValueError):
                out[name.removeprefix("memory.").replace(".", "_")] = int((base / name).read_text()) // mb
        return out
    except (OSError, ValueError, StopIteration):
        return None


def _children() -> list[dict[str, Any]]:
    """The worker processes (ZIM readers, the tile worker): their memory is in the cgroup, not in
    this process's numbers."""
    out: list[dict[str, Any]] = []
    try:
        tasks = os.listdir("/proc/self/task")
    except OSError:
        return out
    pids: set[int] = set()
    for task in tasks:
        with contextlib.suppress(OSError, ValueError):  # a worker thread that ended meanwhile
            pids.update(int(pid) for pid in Path(f"/proc/self/task/{task}/children").read_text().split())
    for pid in sorted(pids):
        try:
            status = Path(f"/proc/{pid}/status").read_text()
            words = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            continue  # it ended meanwhile
        sizes = {
            key: int(rest.split()[0]) // 1024
            for key, _, rest in (line.partition(":") for line in status.splitlines())
            if key in ("VmRSS", "RssAnon", "RssFile", "VmSwap")
        }
        module = next((w.decode(errors="replace") for w in words if w.startswith(b"wsp_")), "")
        out.append(
            {"pid": pid, "what": module or words[0].decode(errors="replace").rsplit("/", 1)[-1], **sizes}
        )
    return out


def _counts(services: Any) -> dict[str, Any]:
    try:
        fds: int | None = len(os.listdir("/proc/self/fd"))
    except OSError:
        fds = None
    connections = getattr(getattr(services, "changes", None), "connections", None)
    return {
        "threads": threading.active_count(),
        "open_files": fds,
        "feed_connections": connections() if callable(connections) else None,
    }


def _python(top: int) -> dict[str, Any]:
    objects = gc.get_objects()
    # Live objects by type: two reports apart show which kind grows, without the cost of tracing
    # (2026-10-23: ~350,000 objects more every 30 minutes while the audit ran).
    by_type = Counter(type(o).__qualname__ for o in objects)
    out: dict[str, Any] = {
        "gc_counts": gc.get_count(),
        "objects": len(objects),
        "types": dict(by_type.most_common(top)),
    }
    del objects
    if tracemalloc.is_tracing():
        current, peak = tracemalloc.get_traced_memory()
        snap = tracemalloc.take_snapshot().filter_traces([tracemalloc.Filter(False, tracemalloc.__file__)])
        out["traced_mb"] = current // (1024 * 1024)
        out["traced_peak_mb"] = peak // (1024 * 1024)
        out["top"] = [
            {"where": str(stat.traceback[0]), "mb": round(stat.size / (1024 * 1024), 1), "blocks": stat.count}
            for stat in snap.statistics("lineno")[:top]
        ]
    else:
        out["tracing"] = f"off (start the API with {TRACE_ENV}=5 to see where Python memory goes)"
    return out


def report(services: Any, *, top: int = 25) -> dict[str, Any]:
    return {
        "process_mb": _status(),
        "glibc": _glibc(),
        "arrow": _arrow(),
        "readers": _readers(services),
        "maps": _maps(),
        "cgroup": _cgroup(),
        "children": _children(),
        "counts": _counts(services),
        "python": _python(top),
    }


def trim() -> dict[str, Any]:
    """Give back what glibc and Arrow hold free; the process's size before and after."""
    before = _status()
    started = time.monotonic()
    libc = _libc()
    trimmed = bool(libc.malloc_trim(0)) if libc is not None and hasattr(libc, "malloc_trim") else None
    try:
        import pyarrow as pa

        pool = pa.default_memory_pool()
        # Arrow on glibc (the API's unit: ARROW_DEFAULT_MEMORY_POOL=system) releases with the very
        # malloc_trim just done: a second walk of the heap for nothing.
        if pool.backend_name != "system" or not trimmed:
            pool.release_unused()
    except (ImportError, AttributeError):
        pass
    after = _status()
    return {
        "before_mb": before,
        "after_mb": after,
        "released": trimmed,
        "seconds": round(time.monotonic() - started, 3),
    }


KEEP_FREE_MB = 256
"""The heap is trimmed when glibc keeps this much more free than after the last trim (:class:`Keeper`)."""
SLOW_TRIM_SECONDS = 0.5
"""A trim that took this long is logged as a warning: the whole server waited for it."""


class Keeper:
    """Every ``every`` seconds: the readers nobody asked for are let go, and the freed memory goes
    back to the system when a reader went or glibc keeps ``min_free_mb`` free.

    Why (the memory log of 2026-10-23 to 12-03, 19 runs of the API): glibc kept 0.7-1.1 GB free
    but resident in nine of them, with two arenas (``MALLOC_ARENA_MAX=2``), and nothing ever trimmed
    it; and the caches' bounds were ceilings no reader's absence lowered.

    The price: ``malloc_trim`` holds each arena's lock while it walks it. A thread that allocates
    meanwhile waits, and when it waits holding the interpreter's lock every Python thread and the
    event loop wait with it: 0.11 s for a 0.6 GB heap half free, measured in review (2026-12-03);
    expect a few tenths of a second on the API's 2-3 GB. ``seconds`` is in the log line, as a
    warning from :data:`SLOW_TRIM_SECONDS`. So it is done at most once a period, and only when
    glibc's free memory has grown by ``min_free_mb`` since the last trim (a quarter of it in a
    round that let a reader go):
    a trim gives the pages back but the chunks stay free in glibc's count, so the count alone
    would ask for a trim every period for ever.

    ``releasers``: callables that let idle things go and say how many went. ``free_mb``, ``trimmer``:
    glibc's free-but-kept MB and the trim, as :func:`trim` (seams for tests)."""

    def __init__(
        self,
        releasers: Sequence[Callable[[], int]],
        *,
        every: float,
        min_free_mb: int = KEEP_FREE_MB,
        free_mb: Callable[[], int | None] | None = None,
        trimmer: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self._releasers = tuple(releasers)
        self.every = every
        self._min_free_mb = min_free_mb
        self._free_mb = free_mb or _free_kept_mb
        self._trim = trimmer or trim
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._free_after_trim = 0  # glibc's free MB as the last trim left it
        self.trims = 0

    def tick(self) -> dict[str, Any]:
        """One round: what was let go, and the trim's report when there was one."""
        released = 0
        for release in self._releasers:
            try:
                released += int(release())
            except Exception:  # a cache that cannot be asked must not end the rounds
                log.warning("memory keeper: a release failed", exc_info=True)
        free = self._free_mb()
        out: dict[str, Any] = {"released": released, "free_kept_mb": free, "trim": None}
        # Readers that went left free memory behind, so less of it is asked for; but one small
        # reader going every round must not walk the whole heap every round (review 2026-12-03).
        wanted = self._min_free_mb // 4 if released else self._min_free_mb
        if free is not None and free - self._free_after_trim >= wanted:
            out["trim"] = self._trim()
            self.trims += 1
            self._free_after_trim = self._free_mb() or 0
        elif free is not None:
            self._free_after_trim = min(self._free_after_trim, free)  # the heap shrank by itself
        return out

    def start(self) -> None:
        if self.every <= 0 or self._thread is not None:
            return
        self._stop = threading.Event()  # a keeper stopped before starts again (a second lifespan)
        self._thread = threading.Thread(
            target=self._loop, args=(self._stop,), name="memory-keeper", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        thread, self._thread = self._thread, None
        self._stop.set()
        if thread is not None:
            thread.join(timeout=5.0)  # a round under way ends first; a daemon thread, if it does not

    def _loop(self, stop: threading.Event) -> None:
        while not stop.wait(self.every):
            try:
                done = self.tick()
            except Exception:
                log.warning("memory keeper: the round failed", exc_info=True)
                continue
            report = done["trim"]
            if report is not None:
                before, after = report.get("before_mb", {}), report.get("after_mb", {})
                slow = float(report.get("seconds") or 0.0) >= SLOW_TRIM_SECONDS
                log.log(
                    logging.WARNING if slow else logging.INFO,
                    "memory keeper: %d readers let go, %s MB kept free, anonymous %s -> %s MB in %s s",
                    done["released"],
                    done["free_kept_mb"],
                    before.get("RssAnon"),
                    after.get("RssAnon"),
                    report.get("seconds"),
                )


def _free_kept_mb() -> int | None:
    info = _glibc()
    return None if info is None else info["free_kept_mb"]


def keeper_for(services: Any, *, every: float) -> Keeper:
    """The :class:`Keeper` of the server: over the document store's and the catalog's readers."""
    return Keeper(
        [
            holder.release_idle
            for _, holder in _holders(services)
            if callable(getattr(holder, "release_idle", None))
        ],
        every=every,
    )
