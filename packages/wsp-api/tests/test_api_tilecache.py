"""The bounded cache of previews and tiles: what is kept, what goes first, what a restart finds."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from wsp_api import tilecache
from wsp_api.tilecache import DerivedCache

A, B, C, D = (letter * 32 for letter in "abcd")
KB = 1024


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def pass_(self, seconds: float) -> None:
        self.now += seconds


def cache_at(root: Path, max_bytes: int, clock: Clock | None = None) -> DerivedCache:
    return DerivedCache(lambda: root, max_bytes, clock=clock or Clock())


def on_disk(root: Path) -> int:
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file())


def test_a_tile_kept_is_read_back_and_counted(tmp_path: Path) -> None:
    cache = cache_at(tmp_path, 100 * KB)
    assert cache.read_tile(A, 5, 11, 8) is None
    cache.write_tile(A, 5, 11, 8, b"t" * 3000)
    assert cache.read_tile(A, 5, 11, 8) == b"t" * 3000
    assert (tmp_path / "tiles" / "v1" / "aa" / A / "5-11-8.jpg").read_bytes() == b"t" * 3000
    assert cache.stats()["bytes"] == 3000 == on_disk(tmp_path)
    cache.write_tile(A, 5, 11, 8, b"u" * 3000)  # made twice at once: kept and counted once
    assert cache.read_tile(A, 5, 11, 8) == b"t" * 3000
    assert cache.stats()["bytes"] == 3000
    assert list(tmp_path.rglob("*.tmp")) == []


def test_over_the_bound_the_sheet_used_longest_ago_goes_whole(tmp_path: Path) -> None:
    clock = Clock()
    cache = cache_at(tmp_path, 100 * KB, clock)
    for key in (A, B, C):
        for x in range(3):
            cache.write_tile(key, 4, x, 0, b"t" * (10 * KB))
        clock.pass_(300)
    assert cache.stats()["bytes"] == 90 * KB
    assert cache.read_tile(A, 4, 0, 0) is not None  # A is used again: B is now the oldest
    clock.pass_(300)
    cache.write_tile(D, 4, 0, 0, b"t" * (20 * KB))  # 110 kB: over
    assert not cache.sheet_dir(B).exists()  # all of B, not a tile of it
    assert cache.read_tile(B, 4, 0, 0) is None
    assert cache.read_tile(A, 4, 2, 0) is not None
    assert cache.read_tile(C, 4, 2, 0) is not None
    assert cache.read_tile(D, 4, 0, 0) is not None
    assert cache.stats() == {"bytes": 80 * KB, "max_bytes": 100 * KB, "entries": 3, "evictions": 1}
    assert on_disk(tmp_path) == 80 * KB


def test_an_eviction_goes_below_the_bound_and_never_takes_what_was_just_written(tmp_path: Path) -> None:
    clock = Clock()
    cache = cache_at(tmp_path, 100 * KB, clock)
    for i, key in enumerate((A, B, C)):
        cache.write_tile(key, 3, i, 0, b"t" * (30 * KB))
        clock.pass_(300)
    cache.write_tile(D, 3, 0, 0, b"t" * (90 * KB))  # larger than what is left of the bound by far
    assert cache.read_tile(D, 3, 0, 0) is not None
    assert [cache.sheet_dir(k).exists() for k in (A, B, C)] == [False, False, False]
    assert cache.stats()["bytes"] == 90 * KB  # at or below nine tenths of the bound


def test_what_was_used_in_the_last_two_minutes_is_not_removed(tmp_path: Path) -> None:
    clock = Clock()
    cache = cache_at(tmp_path, 50 * KB, clock)
    cache.write_tile(A, 3, 0, 0, b"t" * (30 * KB))
    clock.pass_(60)  # a reader is still on sheet A
    cache.write_tile(B, 3, 0, 0, b"t" * (30 * KB))
    assert cache.read_tile(A, 3, 0, 0) is not None  # over the bound for now, and A is whole
    assert cache.stats()["bytes"] == 60 * KB
    clock.pass_(tilecache.PROTECTED + 1)
    cache.write_tile(C, 3, 0, 0, b"t" * (10 * KB))
    assert cache.read_tile(B, 3, 0, 0) is None  # the least recently used of the two went
    assert cache.stats()["bytes"] <= 50 * KB


def test_previews_live_under_the_same_bound(tmp_path: Path) -> None:
    clock = Clock()
    cache = cache_at(tmp_path, 100 * KB, clock)
    for key in (A, B):
        path = cache.preview_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"p" * (40 * KB))
        cache.preview_made(key)
        clock.pass_(300)
    assert cache.stats()["bytes"] == 80 * KB
    cache.preview_used(A)  # A's preview is looked at again
    clock.pass_(300)
    cache.write_tile(C, 3, 0, 0, b"t" * (30 * KB))
    assert cache.preview_path(A).exists()
    assert not cache.preview_path(B).exists()  # a preview is removed for a tile, the oldest first
    assert cache.stats()["bytes"] == 70 * KB
    cache.preview_made(A)  # told twice: counted once
    assert cache.stats()["bytes"] == 70 * KB


def test_a_restart_finds_what_is_on_disk_in_the_order_it_was_used(tmp_path: Path) -> None:
    first = cache_at(tmp_path, 1000 * KB)
    for i, key in enumerate((A, B, C)):
        first.write_tile(key, 3, 0, 0, b"t" * (30 * KB))
        os.utime(first.sheet_dir(key), (1_000_000 + i * 1000, 1_000_000 + i * 1000))
    os.utime(first.sheet_dir(A), (2_000_000, 2_000_000))  # A was used last
    preview = first.preview_path(D)
    preview.parent.mkdir(parents=True)
    preview.write_bytes(b"p" * (20 * KB))
    os.utime(preview, (500_000, 500_000))  # the oldest of all
    # Left behind by a process that was cut off, and by an older version of the tiles:
    stale = [first.sheet_dir(A) / ".3-1-0.jpg.123.456.tmp", preview.parent / f"{D}.jpg.99.tmp"]
    for tmp in stale:
        tmp.write_bytes(b"x" * 5000)
        os.utime(tmp, (1_000_000, 1_000_000))
    # ...and one being written this very moment by another process on the same folder: left alone.
    fresh = first.sheet_dir(C) / ".3-9-9.jpg.777.888.tmp"
    fresh.write_bytes(b"x" * 100)
    old = tmp_path / "tiles" / "v0" / "aa" / A
    old.mkdir(parents=True)
    (old / "0-0-0.jpg").write_bytes(b"x" * 5000)

    again = cache_at(tmp_path, 100 * KB)
    assert again.read_tile(C, 3, 0, 0) is not None  # the first use reads the disk
    assert again.stats()["bytes"] == 110 * KB == on_disk(tmp_path) - 100
    assert list(tmp_path.rglob("*.tmp")) == [fresh]
    fresh.unlink()
    assert not (tmp_path / "tiles" / "v0").exists()
    # Over its bound from the start (the bound was lowered): the next write makes room, oldest first.
    clock_free = cache_at(tmp_path, 100 * KB)
    clock_free.write_tile(C, 3, 1, 0, b"t" * KB)
    assert not preview.exists()
    assert not clock_free.sheet_dir(B).exists()  # B: the sheet used longest ago
    assert clock_free.sheet_dir(A).exists()
    assert clock_free.stats()["bytes"] == 61 * KB == on_disk(tmp_path)


def test_the_cache_is_walked_once_and_never_after_a_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    cache = cache_at(tmp_path, 100 * KB, clock)
    cache.write_tile(A, 3, 0, 0, b"t" * KB)
    walks: list[str] = []
    real = os.scandir

    def counted(path: str) -> object:
        walks.append(str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", counted)
    for x in range(1, 40):
        cache.write_tile(A, 3, x, 0, b"t" * KB)
        cache.read_tile(A, 3, x, 0)
    clock.pass_(300)
    for x in range(70):
        cache.write_tile(B, 3, x, 0, b"t" * KB)  # past the bound: A is removed, and still no walk
    assert not cache.sheet_dir(A).exists()
    assert [w for w in walks if "tiles" in w and A not in w] == []  # only the removal of A's own folder


def test_only_a_key_and_three_small_numbers_name_a_cache_file(tmp_path: Path) -> None:
    cache = cache_at(tmp_path, 100 * KB)
    for key in ("", "../" * 8 + "etc/passwd", "a" * 31, "A" * 32, "a" * 31 + "/", "g" * 32, "a" * 33):
        with pytest.raises(ValueError, match="key"):
            cache.read_tile(key, 0, 0, 0)
        with pytest.raises(ValueError, match="key"):
            cache.write_tile(key, 0, 0, 0, b"x")
        with pytest.raises(ValueError, match="key"):
            cache.preview_path(key)
    for z, x, y in [(-1, 0, 0), (0, -1, 0), (0, 0, 100), (100, 0, 0)]:
        with pytest.raises(ValueError, match="address"):
            cache.write_tile(A, z, x, y, b"x")
    assert on_disk(tmp_path) == 0


def test_a_tile_that_cannot_be_kept_is_no_ones_error(tmp_path: Path) -> None:
    blocked = tmp_path / "root"
    blocked.write_text("a file where the cache's folder should be")
    cache = cache_at(blocked, 100 * KB)
    cache.write_tile(A, 3, 0, 0, b"t" * KB)  # nowhere to write: logged, not raised
    assert cache.read_tile(A, 3, 0, 0) is None
    assert cache.stats()["bytes"] == 0
    off = cache_at(tmp_path, 0)  # a bound of nothing: no tile is kept
    off.write_tile(A, 3, 0, 0, b"t" * KB)
    assert off.read_tile(A, 3, 0, 0) is None
    assert on_disk(tmp_path) == len("a file where the cache's folder should be")


def test_the_bound_holds_even_when_everything_is_in_use(tmp_path: Path) -> None:
    """Sixty sheets each read within the last two minutes (many readers, or a crawler): what is in
    use is spared only up to a quarter over the bound. Before, nothing was removed at all."""
    clock = Clock()
    bound = 1000 * KB
    cache = cache_at(tmp_path, bound, clock)
    keys = [f"{i:032x}" for i in range(60)]
    for _round in range(3):
        for key in keys:
            cache.write_tile(key, 5, _round, 0, b"t" * (50 * KB))
            clock.pass_(1)  # every sheet is used again each minute
            assert cache.stats()["bytes"] <= bound * tilecache.HARD + 50 * KB
    assert on_disk(tmp_path) <= bound * tilecache.HARD + 50 * KB
    assert cache.stats()["evictions"] > 0
    assert cache.read_tile(keys[-1], 5, 2, 0) is not None  # the newest is there


def test_a_file_being_sent_is_spared_whatever_the_size(tmp_path: Path) -> None:
    clock = Clock()
    cache = cache_at(tmp_path, 100 * KB, clock)
    path = cache.preview_path(A)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"p" * (90 * KB))
    cache.preview_made(A)
    clock.pass_(60)
    cache.preview_used(A)  # a response is about to send it
    clock.pass_(1)
    cache.write_tile(B, 3, 0, 0, b"t" * (90 * KB))  # far over, and A is the only other entry
    assert path.exists()
    clock.pass_(tilecache.IN_FLIGHT)
    cache.write_tile(C, 3, 0, 0, b"t" * KB)
    assert not path.exists()  # sent long since: the bound wins


def test_a_use_is_noted_even_before_the_cache_was_walked(tmp_path: Path) -> None:
    clock = Clock()
    seeded = cache_at(tmp_path, 1000 * KB)
    path = seeded.preview_path(A)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"p" * (90 * KB))
    cache = cache_at(tmp_path, 100 * KB, clock)  # a restart: nothing walked yet
    cache.preview_used(A)
    cache.write_tile(B, 3, 0, 0, b"t" * (90 * KB))  # the walk happens here; A was used a moment ago
    assert path.exists()


def test_a_file_that_is_no_tile_is_replaced_by_the_tile(tmp_path: Path) -> None:
    cache = cache_at(tmp_path, 100 * KB)
    cache.write_tile(A, 3, 0, 0, b"t" * KB)
    tile = cache.sheet_dir(A) / "3-0-0.jpg"
    tile.write_bytes(b"")  # the machine went down between the write and the disk
    assert cache.read_tile(A, 3, 0, 0) is None
    cache.write_tile(A, 3, 0, 0, b"u" * KB)
    assert cache.read_tile(A, 3, 0, 0) == b"u" * KB
    assert cache.stats()["bytes"] == on_disk(tmp_path) == KB


def test_what_another_process_wrote_is_counted_at_the_next_walk(tmp_path: Path) -> None:
    clock = Clock()
    mine = cache_at(tmp_path, 100 * KB, clock)
    mine.write_tile(A, 3, 0, 0, b"t" * (10 * KB))
    other = cache_at(tmp_path, 100 * KB)  # the in-process CLI, or the server before a restart
    for x in range(12):
        other.write_tile(B, 3, x, 0, b"t" * (10 * KB))
    assert mine.stats()["bytes"] == 10 * KB  # not seen yet
    clock.pass_(tilecache.RECOUNT_EVERY + 1)
    mine.write_tile(C, 3, 0, 0, b"t" * KB)
    assert mine.stats()["bytes"] == on_disk(tmp_path) <= 100 * KB  # counted, and brought within the bound


def test_many_threads_writing_at_once_are_counted_exactly(tmp_path: Path) -> None:
    import threading

    cache = cache_at(tmp_path, 10_000 * KB)

    def work(n: int) -> None:
        for x in range(40):
            cache.write_tile(f"{n:032x}", 4, x, n % 7, b"t" * (100 + n))
            cache.read_tile(f"{(n + 1) % 8:032x}", 4, x, 0)
            cache.preview_used(A)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert cache.stats()["bytes"] == on_disk(tmp_path) == sum(40 * (100 + n) for n in range(8))
    assert list(tmp_path.rglob("*.tmp")) == []
