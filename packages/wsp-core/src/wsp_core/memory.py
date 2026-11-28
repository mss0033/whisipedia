"""Memory as the kernel accounts it to a job, and page-cache hygiene for big sequential files.

A systemd unit's ``MemoryHigh`` counts the file pages a job reads or writes, not only its heap.
The 2026-10-14 nightly build spent 3 CPU minutes in 70 and was still charged 8.2 GB against a
6 GB ceiling: every vault file read and every Refinery part written on the NAS stayed in the
page cache of its cgroup, and the kernel swapped the job's heap to make room. :func:`drop_file_cache`
hands a file's clean pages back once a job is done with them; :func:`memory_line` says what the
cgroup holds, heap and cache apart, so a run's log diagnoses itself.

A structure sized by a source's document count, built at the end of a step, does not fail at such a
ceiling: the kernel throttles the job at ``MemoryHigh`` and it stands still with no error (open-library,
2026-11-16: 114.1 M documents refined, then 31 minutes with 7 s of CPU until the orchestrator's stall
watch killed it; a job started by hand has no such watch). :func:`require_memory` is asked before such a
structure is built and raises :class:`MemoryCeilingError`, naming the ceiling, when it cannot fit.
"""

from __future__ import annotations

import os
import resource
from contextlib import suppress
from pathlib import Path

CEILING_CHECK_ENV = "WSP_MEMORY_CEILING_CHECK"  # "off": never refuse (the estimate is then the caller's risk)
CGROUP_ROOT = Path("/sys/fs/cgroup")
PROC_CGROUP = Path("/proc/self/cgroup")
_STAT_KEYS = ("anon", "file", "file_dirty")


def drop_file_cache(path: Path | str) -> None:
    """Best effort: release the page cache of ``path`` (clean pages only; dirty ones stay).

    Harmless for a file another process still maps or reads: it only re-reads from storage.
    """
    if not hasattr(os, "posix_fadvise"):
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        with suppress(OSError):
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def own_cgroup(cgroup_root: Path = CGROUP_ROOT, proc: Path = PROC_CGROUP) -> Path | None:
    """This process's cgroup v2 directory, or ``None`` when there is none to read."""
    try:
        own = proc.read_text(encoding="utf-8").strip().split("::", 1)[-1].lstrip("/")
    except OSError:
        return None
    return cgroup_root / own


def cgroup_memory(cgroup: Path | None = None) -> dict[str, int]:
    """``anon``, ``file``, ``file_dirty``, ``current`` and ``swap`` of the cgroup, in bytes.

    Empty when the cgroup cannot be read (no cgroup v2, a container without the files).
    """
    here = own_cgroup() if cgroup is None else cgroup
    if here is None:
        return {}
    out: dict[str, int] = {}
    try:
        for line in (here / "memory.stat").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition(" ")
            if key in _STAT_KEYS and value.isdigit():
                out[key] = int(value)
    except OSError:
        return {}
    for name, key in (("memory.current", "current"), ("memory.swap.current", "swap")):
        with suppress(OSError, ValueError):
            out[key] = int((here / name).read_text(encoding="utf-8").strip())
    return out


def peak_rss_mib() -> float:
    """This process's peak resident set size so far (MiB)."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def memory_line(cgroup: Path | None = None) -> str:
    """One log line: this process's peak RSS, then the cgroup's heap, cache, dirty cache and swap.

    ``mem: peak rss 2,809 MiB; cgroup anon 1,581 file 5,440 file_dirty 2 current 7,167 swap 575 MiB``
    """
    parts = [f"peak rss {peak_rss_mib():,.0f} MiB"]
    mem = cgroup_memory(cgroup)
    if mem:
        parts.append("cgroup " + " ".join(f"{k} {v / 2**20:,.0f}" for k, v in mem.items()) + " MiB")
    return "mem: " + "; ".join(parts)


class MemoryCeilingError(MemoryError):
    """A step would need more memory than its cgroup's ceiling leaves: refused before it stalls there.
    A ``MemoryError``, so the orchestrator files a step's under resources, not under the source's
    attempts; ``wsp index build`` treats it as that source's failure and goes on with the others."""


def _limit(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding="ascii").strip()
    except OSError:
        return None
    return int(raw) if raw.isdigit() else None  # "max": no limit at this level


def memory_ceiling(
    cgroup_root: Path = CGROUP_ROOT, proc: Path = PROC_CGROUP
) -> tuple[str, str, int, int] | None:
    """The memory ceiling that binds this process first: ``(cgroup name, "MemoryHigh" or "MemoryMax",
    its bytes, the heap bytes already counted against it)``; ``None`` when no level sets one.

    Looked for from the process's own cgroup up to the root: a job's unit, then the slices it is in.
    ``MemoryHigh`` is the line that counts where one is set (the kernel throttles there: the silent
    stall), ``MemoryMax`` where it is the lower or the only one; the heap is ``anon`` of that level,
    since file pages are given back under pressure. An estimate both ways: another job's heap in a
    slice counts though the kernel could swap it, shared and kernel memory do not. cgroup v2 only."""
    here = own_cgroup(cgroup_root, proc)
    best: tuple[str, str, int, int] | None = None
    while here is not None and here != cgroup_root and cgroup_root in here.parents:
        high, hard = _limit(here / "memory.high"), _limit(here / "memory.max")
        hard_binds = hard is not None and (high is None or hard < high)
        limit = hard if hard_binds else high
        if limit is not None:
            anon = cgroup_memory(here).get("anon", 0)
            if best is None or limit - anon < best[2] - best[3]:
                best = (here.name, "MemoryMax" if hard_binds else "MemoryHigh", limit, anon)
        here = here.parent
    return best


def require_memory(
    need: int, what: str, *, cgroup_root: Path = CGROUP_ROOT, proc: Path = PROC_CGROUP
) -> None:
    """Raise :class:`MemoryCeilingError` when ``need`` more bytes of heap do not fit under this
    process's memory ceiling (:func:`memory_ceiling`); silent when they fit or no ceiling is set.

    ``what`` names the work and its size for the message. ``WSP_MEMORY_CEILING_CHECK=off`` skips the
    check (the estimate is a measurement of the code as it was, not a guarantee)."""
    if os.environ.get(CEILING_CHECK_ENV, "").strip().lower() in ("off", "0", "no"):
        return
    ceiling = memory_ceiling(cgroup_root, proc)
    if ceiling is None:
        return
    name, kind, limit, anon = ceiling
    if anon + need <= limit:
        return
    mib = 2**20
    raise MemoryCeilingError(
        f"{what} needs about {need / mib:,.0f} MiB more memory, but {name} has {kind}="
        f"{limit / mib:,.0f} MiB and {anon / mib:,.0f} MiB of it is in use: it would stand still at that "
        f"ceiling with no error. Raise the ceiling of {name} (or run less beside it) and run again; "
        f"{CEILING_CHECK_ENV}=off skips this check. {memory_line()}"
    )
