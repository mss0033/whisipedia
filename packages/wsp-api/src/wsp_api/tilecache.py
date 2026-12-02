"""The bounded local-disk cache of what is made from stored map scans: previews and tiles.

Tiles are cheap to make again (3-60 ms each); the cache exists to spare the NAS, where every sheet
opened costs a read of the whole file. Previews are dear (a whole-sheet render, a second or more
and up to 1.6 GB) and were kept without any bound before 2026-12-02 (552 MB in 678 files then).
Both now live under one bound, ``max_bytes`` (``[api] tile_cache_mb``, 5 GB by default):

* ``<root>/previews/<key>.jpg``: one file a sheet or image.
* ``<root>/tiles/v<N>/<key[:2]>/<key>/<z>-<x>-<y>.jpg``: a directory a sheet. ``N`` is the tile
  version; directories of other versions are removed when the cache is first read.

``key`` is the stored file's identity (:func:`wsp_api.tileroutes.file_key`): 32 hex digits, made
here, never taken from a request. Nothing a client sends becomes part of a path.

The index is in memory, one entry a preview and one a sheet (not one a tile): built by one walk of
the cache when it is first used, kept current by the writes, never by walking again. The least
recently used entry goes first, a sheet's tiles all at once. Order survives a restart through the
files' times: a sheet's directory is touched when its tiles are used (at most once a minute), and a
preview's place is its file's time. An entry used in the last :data:`PROTECTED` seconds is spared
while the cache is within :data:`HARD` times its bound, so a sheet being read keeps its preview and
tiles; past that the bound wins (see :meth:`DerivedCache._add`). The cache is therefore never larger
than ``HARD * max_bytes`` plus what was used in the last five seconds.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_MAX_BYTES = 5 * 1024**3
PROTECTED = 120.0  # seconds an entry is safe after it was last used
TOUCH_EVERY = 60.0  # a sheet's directory time is renewed at most this often
IN_FLIGHT = 5.0  # seconds an entry is safe whatever the cache's size: its file is being sent
HARD = 1.25  # past this many times the bound, being in use (PROTECTED) no longer spares an entry
RECOUNT_EVERY = 6 * 3600.0  # seconds between two walks of the cache (see DerivedCache._load)
STALE_TMP = 3600.0  # a temporary file older than this was left by a write that was cut off
EVICT_TO = 0.9  # an eviction goes down to this share of the bound, so the next write is not another
MAX_TILE_BYTES = 2 * 1024 * 1024  # a tile file larger than this is not ours

Entry = tuple[str, str]  # ("preview" | "sheet", key)


def _is_key(name: str) -> bool:
    return len(name) == 32 and all(c in "0123456789abcdef" for c in name)


class DerivedCache:
    def __init__(
        self,
        root: Callable[[], Path],
        max_bytes: int = DEFAULT_MAX_BYTES,
        *,
        version: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._root_of = root
        self.max_bytes = max(0, max_bytes)
        self._version = version
        self._clock = clock
        self._lock = threading.Lock()
        self._loaded = False
        self._counted_at = 0.0
        self._entries: OrderedDict[Entry, int] = OrderedDict()  # bytes; least recently used first
        self._used: dict[Entry, float] = {}  # when (this clock) an entry was last used
        self._touched: dict[str, float] = {}  # when a sheet's directory time was last renewed
        self.total = 0
        self.evictions = 0

    # --- where things are ---

    def preview_path(self, key: str) -> Path:
        return self._root_of() / "previews" / f"{self._key(key)}.jpg"

    def _tiles_root(self) -> Path:
        return self._root_of() / "tiles" / f"v{self._version}"

    def sheet_dir(self, key: str) -> Path:
        key = self._key(key)
        return self._tiles_root() / key[:2] / key

    @staticmethod
    def _key(key: str) -> str:
        if not _is_key(key):  # made by file_key, so this is a bug, not a request
            raise ValueError("not a cache key")
        return key

    @staticmethod
    def _tile_name(z: int, x: int, y: int) -> str:
        if min(z, x, y) < 0 or max(z, x, y) > 99:
            raise ValueError("not a tile address")
        return f"{z}-{x}-{y}.jpg"

    # --- the index ---

    def _load(self) -> None:
        """Lock held. A walk of the cache: what is there, how large, in what order it was used. Once
        when the cache is first used, and again every :data:`RECOUNT_EVERY` seconds: another process
        on the same directory (a restart's overlap, the in-process CLI) writes what this one did not
        count, and a count kept by adding drifts."""
        now = self._clock()
        if self._loaded and now - self._counted_at < RECOUNT_EVERY:
            return
        found: list[tuple[float, Entry, int]] = []
        root = self._root_of()
        for f in _scan(root / "previews"):
            with contextlib.suppress(OSError):  # one entry gone meanwhile is one entry, not the walk
                if f.name.endswith(".tmp"):
                    _remove_stale(f)
                elif f.name.endswith(".jpg") and _is_key(f.name[:-4]) and f.is_file(follow_symlinks=False):
                    st = f.stat(follow_symlinks=False)
                    found.append((max(st.st_mtime, st.st_atime), ("preview", f.name[:-4]), st.st_size))
        for version in _scan(root / "tiles"):
            if version.name != f"v{self._version}":
                _remove_tree(Path(version.path))  # tiles of another version: other pixels
        for fan in _scan(self._tiles_root()):
            for sheet in _scan(Path(fan.path)):
                with contextlib.suppress(OSError):
                    if not _is_key(sheet.name) or not sheet.is_dir(follow_symlinks=False):
                        continue
                    size = 0
                    for f in _scan(Path(sheet.path)):
                        with contextlib.suppress(OSError):
                            if f.name.endswith(".tmp"):
                                _remove_stale(f)
                            elif f.is_file(follow_symlinks=False):
                                size += f.stat(follow_symlinks=False).st_size
                    found.append((sheet.stat(follow_symlinks=False).st_mtime, ("sheet", sheet.name), size))
        found.sort(key=lambda item: item[0])
        recent = [e for e in self._entries if e in self._used]  # this process's own order, kept
        self._entries.clear()
        self.total = 0
        for _when, entry, size in found:
            self._entries[entry] = size
            self.total += size
        for entry in recent:
            if entry in self._entries:
                self._entries.move_to_end(entry)
        self._loaded = True
        self._counted_at = now

    def _use(self, entry: Entry) -> None:
        """Lock held."""
        if entry in self._entries:
            self._entries.move_to_end(entry)
        self._used[entry] = self._clock()

    def _add(self, entry: Entry, size: int) -> list[Entry]:
        """Lock held. Count ``size`` more bytes for ``entry``; the entries to remove for it.

        Over the bound, what was not used in the last :data:`PROTECTED` seconds goes first, down to
        :data:`EVICT_TO` of the bound. If that is not enough (everything is in use: many sheets read
        at once, a crawler) the bound still holds: past :data:`HARD` times the bound the least
        recently used goes whatever its age, but for what was used in the last :data:`IN_FLIGHT`
        seconds (a response being sent from that very file)."""
        self._entries[entry] = self._entries.get(entry, 0) + size
        self.total += size
        self._use(entry)
        if self.total <= self.max_bytes:
            return []
        now = self._clock()
        victims: list[Entry] = []
        for spared, down_to in ((PROTECTED, self.max_bytes * EVICT_TO), (IN_FLIGHT, self.max_bytes * HARD)):
            if spared == IN_FLIGHT and self.total <= self.max_bytes * HARD:
                break
            for candidate in list(self._entries):
                if self.total <= down_to:
                    break
                if candidate == entry or now - self._used.get(candidate, -PROTECTED) < spared:
                    continue
                self.total -= self._entries.pop(candidate)
                self._used.pop(candidate, None)
                self._touched.pop(candidate[1], None)
                victims.append(candidate)
        self.evictions += len(victims)
        # What is left of `_used` only matters for PROTECTED seconds.
        for old in [e for e, when in self._used.items() if now - when > PROTECTED and e not in self._entries]:
            del self._used[old]
        return victims

    def _remove(self, victims: list[Entry]) -> None:
        """Not under the lock: deleting a sheet's few hundred files takes a moment."""
        for kind, key in victims:
            if kind == "preview":
                _remove_file(self.preview_path(key))
            else:
                _remove_tree(self.sheet_dir(key))
        if victims:
            log.info(
                "tile cache: removed %d least recently used entr(ies); %d MB kept",
                len(victims),
                self.total >> 20,
            )

    # --- previews ---

    def preview_used(self, key: str) -> None:
        """A cached preview is about to be served. Called on the event loop: never waits for the
        lock. The time of use is always noted (one dictionary write: that is what keeps the file
        from being removed while it is sent); its place in the order only if the lock is free."""
        entry = ("preview", key)
        self._used[entry] = self._clock()
        if self._lock.acquire(blocking=False):
            try:
                if entry in self._entries:
                    self._entries.move_to_end(entry)
            finally:
                self._lock.release()

    def preview_made(self, key: str) -> None:
        """A preview was written to :meth:`preview_path`: count it, and make room if need be."""
        try:
            size = self.preview_path(key).stat().st_size
        except OSError:
            return
        with self._lock:
            self._load()
            entry = ("preview", key)
            known = self._entries.get(entry)
            if known is not None:  # the walk saw it already, or it was made twice
                self.total -= known
                self._entries[entry] = 0
            victims = self._add(entry, size)
        self._remove(victims)

    # --- tiles ---

    def read_tile(self, key: str, z: int, x: int, y: int) -> bytes | None:
        path = self.sheet_dir(key) / self._tile_name(z, x, y)
        try:
            with open(path, "rb") as fh:
                data = fh.read(MAX_TILE_BYTES + 1)
        except OSError:
            return None
        if not data or len(data) > MAX_TILE_BYTES:
            return None
        now = self._clock()
        touch = False
        with self._lock:
            self._load()
            entry = ("sheet", key)
            if entry not in self._entries:  # written by another process, or cleared and written again
                self._entries[entry] = 0
            self._use(entry)
            if now - self._touched.get(key, -TOUCH_EVERY) >= TOUCH_EVERY:
                self._touched[key] = now
                touch = True
        if touch:
            with contextlib.suppress(OSError):
                os.utime(path.parent)
        return data

    def write_tile(self, key: str, z: int, x: int, y: int, data: bytes) -> None:
        """Keep a tile. A failure to keep it (a full disk) is the cache's trouble, not the reader's:
        it is logged and the tile is served all the same."""
        if not data or len(data) > MAX_TILE_BYTES or self.max_bytes <= 0:
            return
        folder = self.sheet_dir(key)
        path = folder / self._tile_name(z, x, y)
        with self._lock:
            self._load()  # before the file is there: the walk must not count what is added below
        tmp = folder / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        recount = False
        try:
            with contextlib.suppress(OSError):
                if 0 < path.stat().st_size <= MAX_TILE_BYTES:  # made twice at once: one copy is counted
                    return
                recount = True  # a file that is no tile (cut short, not ours): replaced below
            folder.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError as exc:
            _remove_file(tmp)
            log.warning("tile cache: a tile was not kept: %s: %s", type(exc).__name__, exc)
            return
        with self._lock:
            victims = self._add(("sheet", key), len(data))
            if recount:  # what was counted for the file replaced is not known: walk again next time
                self._loaded = False
        self._remove(victims)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "bytes": self.total,
                "max_bytes": self.max_bytes,
                "entries": len(self._entries),
                "evictions": self.evictions,
            }


def _scan(folder: Path) -> list[os.DirEntry[str]]:
    """What is in ``folder`` now ([] if it is not there)."""
    try:
        with os.scandir(folder) as entries:
            return list(entries)
    except OSError:
        return []


def _remove_stale(tmp: os.DirEntry[str]) -> None:
    """Remove a temporary file a write left behind, not one another process is writing now."""
    if time.time() - tmp.stat(follow_symlinks=False).st_mtime > STALE_TMP:
        _remove_file(Path(tmp.path))


def _remove_file(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()


def _remove_tree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
