"""The generation diff on the local disk (wsp_index.diskdiff): the same change records, index
operations and feed as the in-memory diff, in memory that does not grow with the document count;
resumable; its files gone after a success, a failure, and at the next refresh after a kill."""

from __future__ import annotations

import fcntl
import os
import random
import shutil
import tracemalloc
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import wsp_index.diskdiff as diskdiff
import wsp_index.sync as sync
from wsp_core.ids import DocId
from wsp_core.memory import MemoryCeilingError, memory_ceiling, require_memory
from wsp_core.model import ChangeKind, ChangeRecord, DocRecord
from wsp_index.changefeed import SqliteChangeFeed
from wsp_index.delta import KeyIndex, OldHashes, diff, part_delta, part_keys, unchanged
from wsp_index.diskdiff import (
    LOCK_FILE,
    DiffBusyError,
    DiffFileError,
    build_plan,
    planned_part_delta,
    planned_removals,
    sweep,
)
from wsp_index.localfs import RemoteFilesystemError
from wsp_index.refinery import INDEX_HASH, RefineryReader, RefineryWriter, generation_dir
from wsp_index.sync import SyncStats, refresh
from wsp_index_helpers import doc

# --- fixtures --------------------------------------------------------------------------------------


def gen(root: Path, gid: str, docs: list[DocRecord], *, per_file: int = 7) -> RefineryReader:
    with RefineryWriter(root, "enc", gid, docs_per_file=per_file, row_group_rows=3) as w:
        w.write(docs)
    return RefineryReader(generation_dir(root, "enc", gid))


def strip_fingerprints(reader: RefineryReader, parts: Iterable[int]) -> RefineryReader:
    """Some parts as code before 2026-11-06 wrote them: no ``index_hash`` column."""
    for part in parts:
        path = reader.parts[part]
        table = pq.read_table(path)  # pyright: ignore[reportUnknownMemberType]
        pq.write_table(table.drop([INDEX_HASH]), path, row_group_size=3)  # pyright: ignore[reportUnknownMemberType]
    return RefineryReader(reader.dir)


def is_junk(native_id: str) -> bool:
    """A stand-in for the shared junk rule: the refine-again leaves these rows out of the new copy."""
    return native_id.startswith("users/")


def random_pair(root: Path, seed: int, n: int = 160) -> tuple[RefineryReader, RefineryReader]:
    """An old and a new copy of one generation with every kind of difference: rows the junk rule now
    drops, other removals, changed text, a changed title or language with the same text, additions,
    ids written twice in each copy (the later row shadows the earlier), and parts on either side
    written without index fingerprints."""
    rng = random.Random(seed)
    old: list[DocRecord] = []
    for i in range(n):
        native = f"users/{i:04d}" if rng.random() < 0.25 else f"q/{i:04d}"
        old.append(doc("enc", native, f"Title {i}", f"body {i} " + "x" * rng.randrange(1, 9)))
    for d in rng.sample(old, 9):  # written twice, far apart: shadowed rows, so positions skip
        old.append(replace(d, text=d.text + " later copy"))
    new: list[DocRecord] = []
    for d in old[:n]:
        roll = rng.random()
        if is_junk(d.native_id) or roll < 0.12:
            continue
        if roll < 0.24:
            d = replace(d, text=d.text + " edited")
        elif roll < 0.34:
            d = replace(d, title=d.title + " (repaired)")
        elif roll < 0.38:
            d = replace(d, lang="fr")
        new.append(d)
    new += [doc("enc", f"q/new{i:04d}", f"New {i}", f"new body {i}") for i in range(n // 6)]
    rng.shuffle(new)
    for d in rng.sample(new, 7):
        new.append(replace(d, title=d.title + " twice"))
    g_old, g_new = gen(root, f"old{seed}", old), gen(root, f"new{seed}", new)
    g_old = strip_fingerprints(g_old, rng.sample(range(g_old.n_parts), g_old.n_parts // 2))
    g_new = strip_fingerprints(g_new, rng.sample(range(g_new.n_parts), g_new.n_parts // 5))
    return g_old, g_new


class Log:
    """An index that only records what it is asked to do, in order."""

    def __init__(self) -> None:
        self.ops: list[tuple[Any, ...]] = []

    def upsert(self, docs: Iterable[DocRecord]) -> int:
        batch = list(docs)
        self.ops.append(("upsert", tuple(batch)))
        return len(batch)

    def delete(self, doc_ids: Iterable[DocId]) -> int:
        ids = tuple(doc_ids)
        self.ops.append(("delete", ids))
        return len(ids)

    def commit(self) -> None:
        self.ops.append(("commit",))


def run(index: Log, feed: SqliteChangeFeed | None, old: Any, new: Any, **kw: Any) -> SyncStats:
    """:func:`refresh` with the recording index (not a whole ``LexicalIndex``)."""
    return refresh(cast(Any, index), feed, old, new, **kw)


def planned_diff(
    old: RefineryReader,
    new: RefineryReader,
    work: Path,
    *,
    derive_old: bool,
    bucket_rows: int | None = None,
    spill_bytes: int | None = None,
) -> list[ChangeRecord]:
    out: list[ChangeRecord] = []
    hashes = OldHashes(old)
    with build_plan(
        old, new, work, derive_old=derive_old, bucket_rows=bucket_rows, spill_bytes=spill_bytes
    ) as plan:
        for part in range(new.n_parts):
            out += planned_part_delta(new, part, plan, hashes, with_documents=False).records
        out += planned_removals(plan, hashes, new.generation_id)
    return out


def small_buckets(monkeypatch: pytest.MonkeyPatch, rows: int = 5, spill: int = 400) -> None:
    """Many buckets, many groups of parts and many appends a bucket, for a fixture of a few hundred."""
    monkeypatch.setattr(diskdiff, "BUCKET_ROWS", rows)
    monkeypatch.setattr(diskdiff, "SPILL_BYTES", spill)


def feed_rows(feed: SqliteChangeFeed) -> list[ChangeRecord]:
    return list(feed.since(None, limit=100_000)[0])


# --- the same result as the in-memory diff ---------------------------------------------------------


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("derive_old", [False, True])
def test_the_disk_diff_gives_the_records_of_the_memory_diff(
    tmp_path: Path, seed: int, derive_old: bool
) -> None:
    old, new = random_pair(tmp_path, seed)
    expected = list(diff(old, new, derive_old=derive_old))
    kinds = {r.kind for r in expected}
    assert kinds == {ChangeKind.ADDED, ChangeKind.MODIFIED, ChangeKind.REMOVED}  # the fixture has them all
    work = tmp_path / "work" / "_diff"
    # One bucket; then buckets of 5 rows with an append every few rows (many buckets, groups, flushes).
    assert planned_diff(old, new, work, derive_old=derive_old) == expected
    assert planned_diff(old, new, work, derive_old=derive_old, bucket_rows=5, spill_bytes=400) == expected
    assert planned_diff(old, new, work, derive_old=derive_old, bucket_rows=37, spill_bytes=1) == expected
    assert not (work / "enc").exists()


@pytest.mark.parametrize("seed", range(4))
def test_a_refresh_on_disk_is_the_refresh_in_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    old, new = random_pair(tmp_path, 100 + seed)
    monkeypatch.setattr(sync, "DELETE_CHUNK", 11)
    small_buckets(monkeypatch)
    runs: list[tuple[list[tuple[Any, ...]], list[ChangeRecord], tuple[int, int]]] = []
    for name, threshold in (("memory", 10**9), ("disk", 0)):
        index, feed = Log(), SqliteChangeFeed(tmp_path / f"{name}.sqlite")
        stats = run(
            index, feed, old, new, derive_old=True, work_dir=tmp_path / "w" / name, disk_diff_docs=threshold
        )
        runs.append((index.ops, feed_rows(feed), (stats.upserted, stats.deleted)))
        assert not list((tmp_path / "w" / name).glob("*"))  # nothing left behind
    assert runs[0] == runs[1]
    assert runs[0][2][0] > 0
    assert runs[0][2][1] > 0


def test_the_documents_of_a_part_are_the_same(tmp_path: Path) -> None:
    old, new = random_pair(tmp_path, 7)
    keys, hashes = KeyIndex.build(old), OldHashes(old)
    with build_plan(old, new, tmp_path / "w", bucket_rows=9) as plan:
        for part in range(new.n_parts):
            ours, theirs = planned_part_delta(new, part, plan, hashes), part_delta(new, part, keys, hashes)
            assert (ours.records, ours.documents) == (theirs.records, theirs.documents)


def test_one_id_twice_in_a_bucket_and_equal_halves_fall_as_in_memory() -> None:
    """Rows the writer never produces but :meth:`KeyIndex.find` provides for: an id held twice in the
    old copy (the first in storage order is matched, the other reported gone) and different ids with
    the same first half."""
    rng = np.random.default_rng(5)
    n = 400
    old = np.zeros(n, diskdiff.KEY_ROW)
    old["k1"] = rng.integers(0, 40, n)  # many equal first halves
    old["k2"] = rng.integers(0, 6, n)  # and many equal whole keys
    old["content"], old["fp"] = rng.integers(0, 3, n), rng.integers(0, 3, n)
    old["part"], old["row"] = np.arange(n) // 16, np.arange(n) % 16
    new = np.zeros(300, diskdiff.KEY_ROW)
    new["k1"], new["k2"] = rng.integers(0, 45, 300), rng.integers(0, 7, 300)
    new["content"], new["fp"] = rng.integers(0, 3, 300), rng.integers(0, 3, 300)
    new["part"], new["row"] = np.arange(300) // 10, np.arange(300) % 10
    # The in-memory diff's own steps on the same rows.
    order = np.lexsort((old["k2"], old["k1"]))
    keys = KeyIndex(
        *(np.ascontiguousarray(old[f][order]) for f in ("k1", "k2", "content", "part", "row", "fp"))
    )
    found = keys.find(np.ascontiguousarray(new["k1"]), np.ascontiguousarray(new["k2"]))
    same = unchanged(keys, found, np.ascontiguousarray(new["content"]), np.ascontiguousarray(new["fp"]))
    want_changed = [
        (
            int(new["part"][i]),
            int(new["row"][i]),
            int(keys.part[found[i]]) if found[i] >= 0 else diskdiff.NO_PART,
            int(keys.pos[found[i]]) if found[i] >= 0 else 0,
        )
        for i in np.flatnonzero(~same).tolist()
    ]
    matched = np.zeros(n, np.bool_)
    matched[found[found >= 0]] = True
    want_gone = sorted((int(keys.part[j]), int(keys.pos[j])) for j in np.flatnonzero(~matched).tolist())
    assert len(want_gone) > 50
    assert sum(1 for c in want_changed if c[2] != diskdiff.NO_PART) > 20
    # The disk diff's join, with the rows split into buckets by the first half as the spill does.
    for buckets in (1, 3, 8):
        changed: list[tuple[int, ...]] = []
        gone: list[tuple[int, ...]] = []
        for b in range(buckets):
            c, g = diskdiff._join(old[old["k1"] % buckets == b], new[new["k1"] % buckets == b])  # pyright: ignore[reportPrivateUsage]
            changed += [tuple(int(v) for v in row) for row in c.tolist()]
            gone += [tuple(int(v) for v in row) for row in g.tolist()]
        assert sorted(changed) == sorted(want_changed)
        assert sorted(gone) == want_gone


def test_a_bucket_keeps_the_order_its_rows_were_added_in(tmp_path: Path) -> None:
    """The tie between two old rows of one id falls to the first in storage order: a bucket file must
    hold its rows in the order they came, through any number of appends."""
    spill = diskdiff._Spill(tmp_path, "t", diskdiff.GONE_ROW, 40)  # pyright: ignore[reportPrivateUsage]
    rows = np.zeros(300, diskdiff.GONE_ROW)
    rows["pos"] = np.arange(300)
    for start in range(0, 300, 7):
        chunk = rows[start : start + 7]
        spill.add((chunk["pos"] % 3).astype(np.int64), chunk)
    spill.flush()
    for bucket in range(3):
        assert spill.load(bucket)["pos"].tolist() == [i for i in range(300) if i % 3 == bucket]
    assert len(spill.load(3)) == 0  # nothing was added to it


def read_whole_plan(old: RefineryReader, new: RefineryReader, work: Path) -> None:
    with build_plan(old, new, work, bucket_rows=9) as plan:
        for part in range(new.n_parts):
            plan.changes(part)
        list(plan.removals())


def test_a_bucket_file_cut_short_or_gone_is_an_error_not_a_smaller_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk can cut a write short; read back as fewer rows it would be documents never upserted
    or never removed, and a checkpoint that says done (review 2026-11-27)."""
    old, new = random_pair(tmp_path, 11)
    real = diskdiff._Spill.flush  # pyright: ignore[reportPrivateUsage]
    for damage in ("cut", "gone"):
        for name in ("old", "new", "changed", "gone"):
            done: list[Path] = []

            def flush(self: Any, name: str = name, damage: str = damage, done: list[Path] = done) -> None:
                real(self)
                files = sorted((tmp_path / "w" / "enc").glob(f"{name}-*.bin"))
                if files and not done:
                    done.append(files[-1])
                    if damage == "cut":
                        os.truncate(files[-1], files[-1].stat().st_size - 3)
                    else:
                        files[-1].unlink()

            monkeypatch.setattr(diskdiff._Spill, "flush", flush)  # pyright: ignore[reportPrivateUsage]
            with pytest.raises(DiffFileError, match="not the"):
                read_whole_plan(old, new, tmp_path / "w")
            assert done
            assert not (tmp_path / "w" / "enc").exists()


def test_the_lock_is_released_and_many_buckets_are_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = random_pair(tmp_path, 12)

    def open_files() -> int:
        return len(os.listdir("/proc/self/fd"))

    before = open_files()
    lines: list[str] = []
    with build_plan(old, new, tmp_path / "w", bucket_rows=9, progress=lines.append):
        assert open_files() == before + 1  # the lock, and no file a bucket
    assert open_files() == before
    assert f"({-(-len(old) // 9)} buckets, " in lines[-1]

    def no_keys(*_a: Any, **_kw: Any) -> Any:
        raise KilledError("the share went away")

    monkeypatch.setattr(diskdiff, "part_keys", no_keys)
    with pytest.raises(KilledError):
        build_plan(old, new, tmp_path / "w")
    assert open_files() == before
    assert list((tmp_path / "w").iterdir()) == []
    monkeypatch.undo()
    # The room asked of the disk is what the files can take, not only a margin.
    need = 40 * (len(old) + len(new)) + 16 * len(new) + 8 * len(old)

    def free(n: int) -> Callable[[Path], Any]:
        return lambda _path: type("Usage", (), {"free": n})()

    monkeypatch.setattr(shutil, "disk_usage", free((256 << 20) + need - 1))
    with pytest.raises(OSError, match="MB free"):
        build_plan(old, new, tmp_path / "w")
    monkeypatch.setattr(shutil, "disk_usage", free((256 << 20) + need))
    build_plan(old, new, tmp_path / "w").close()
    assert open_files() == before


# --- the threshold ---------------------------------------------------------------------------------


def test_small_sources_stay_in_memory_and_large_ones_go_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = random_pair(tmp_path, 3)
    built: list[str] = []
    real_plan, real_keys = build_plan, KeyIndex.build

    def plan(*a: Any, **kw: Any) -> Any:
        built.append("disk")
        return real_plan(*a, **kw)

    def keys(*a: Any, **kw: Any) -> KeyIndex:
        built.append("memory")
        return real_keys(*a, **kw)

    monkeypatch.setattr(sync, "build_plan", plan)
    monkeypatch.setattr(KeyIndex, "build", staticmethod(keys))
    work = tmp_path / "w"
    assert sync.DISK_DIFF_DOCS == 1_000_000
    run(Log(), None, old, new, work_dir=work)  # the default: far below
    run(Log(), None, old, new, work_dir=work, disk_diff_docs=len(old) + 1)
    assert built == ["memory", "memory"]
    run(Log(), None, old, new, work_dir=work, disk_diff_docs=len(old))
    assert built == ["memory", "memory", "disk"]
    run(Log(), None, old, new, disk_diff_docs=0)  # no directory given
    assert built[-1] == "memory"

    def cifs(_path: Path) -> str:
        return "cifs"

    monkeypatch.setattr(diskdiff, "filesystem_type", cifs)  # never on the NAS
    run(Log(), None, old, new, work_dir=work, disk_diff_docs=0)
    assert built[-1] == "memory"
    with pytest.raises(RemoteFilesystemError):
        build_plan(old, new, work)
    run(Log(), None, None, new, work_dir=work, disk_diff_docs=0)  # a first load
    assert len(built) == 5


# --- resuming --------------------------------------------------------------------------------------


class KilledError(RuntimeError):
    pass


def killed_close(plan: diskdiff.DiffPlan) -> None:
    """What a kill does in place of :meth:`DiffPlan.close`: the files stay, the lock dies."""
    os.close(vars(plan)["_lock_fd"])


@pytest.mark.parametrize(
    ("phase", "nth"), [("parts", 2), ("parts", 9), ("removals", 1), ("removals", 2), ("removals", 4)]
)
def test_a_killed_disk_refresh_resumes_to_the_same_feed_and_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str, nth: int
) -> None:
    """Killed after a commit and before its checkpoint, in the parts and in the removals (after none
    one and three chunks of them were published): the resumed run publishes every record once, in the
    order of an unbroken in-memory run, and the directory a kill left behind is emptied, then removed."""
    old, new = random_pair(tmp_path, 42)
    die_at = nth if phase == "parts" else new.n_parts + nth
    monkeypatch.setattr(sync, "DELETE_CHUNK", 13)
    small_buckets(monkeypatch, rows=23)  # a group of parts holds several removals: a resume lands inside one
    whole_index, whole_feed = Log(), SqliteChangeFeed(tmp_path / "whole.sqlite")
    run(whole_index, whole_feed, old, new, derive_old=True)
    commits = sum(1 for op in whole_index.ops if op == ("commit",))
    assert commits >= new.n_parts + 4  # the removals take four chunks or more

    work = tmp_path / "w"
    index, feed = Log(), SqliteChangeFeed(tmp_path / "feed.sqlite")
    real = SqliteChangeFeed.publish
    calls = {"n": 0}
    left: list[list[str]] = []

    def flaky(self: SqliteChangeFeed, records: Iterable[ChangeRecord], **kw: Any) -> str:
        calls["n"] += 1
        if calls["n"] == die_at:
            left.append(sorted(p.name for p in (work / "enc").iterdir()))
            # A kill: the files stay, the lock dies with the process.
            monkeypatch.setattr(diskdiff.DiffPlan, "close", killed_close)
            raise KilledError("killed")
        return real(self, records, **kw)

    monkeypatch.setattr(SqliteChangeFeed, "publish", flaky)
    with pytest.raises(KilledError):
        run(index, feed, old, new, derive_old=True, work_dir=work, disk_diff_docs=0)
    monkeypatch.undo()
    monkeypatch.setattr(sync, "DELETE_CHUNK", 13)
    small_buckets(monkeypatch, rows=23)  # a group of parts holds several removals: a resume lands inside one
    removed_before = sum(1 for r in feed_rows(feed) if r.kind is ChangeKind.REMOVED)
    assert removed_before == (0 if phase == "parts" else 13 * (nth - 1))  # what the resume must skip
    assert left[0][0] == LOCK_FILE
    assert len(left[0]) > 1
    assert sorted(p.name for p in (work / "enc").iterdir()) == left[0]  # the kill left its files
    (work / "enc" / "old-00000.bin").write_bytes(b"torn")  # and a torn bucket of the build before
    stats = run(index, feed, old, new, derive_old=True, work_dir=work, disk_diff_docs=0)
    assert not (work / "enc").exists()
    assert feed_rows(feed) == feed_rows(whole_feed)  # each record once, in the same order
    whole = run(Log(), whole_feed, old, new, derive_old=True)
    assert (stats.upserted, stats.deleted) == (whole.upserted, whole.deleted)

    def final(ops: Sequence[tuple[Any, ...]]) -> tuple[dict[str, DocRecord], set[str]]:
        held: dict[str, DocRecord] = {}
        deleted: set[str] = set()
        for op in ops:
            if op[0] == "upsert":
                held.update({d.doc_id: d for d in op[1]})
            elif op[0] == "delete":
                deleted.update(op[1])
        return held, deleted

    assert final(index.ops) == final(whole_index.ops)


def test_a_refresh_that_fails_removes_its_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old, new = random_pair(tmp_path, 8)
    small_buckets(monkeypatch)

    class Broken(Log):
        def commit(self) -> None:
            raise KilledError("the index refused")

    work = tmp_path / "w"
    with pytest.raises(KilledError):
        run(Broken(), None, old, new, work_dir=work, disk_diff_docs=0)
    assert list(work.iterdir()) == []

    def no_room(_path: Path) -> Any:
        return type("Usage", (), {"free": 1 << 20})()

    monkeypatch.setattr(shutil, "disk_usage", no_room)
    with pytest.raises(OSError, match="MB free"):
        run(Log(), None, old, new, work_dir=work, disk_diff_docs=0)
    assert list(work.iterdir()) == []


# --- the directory ---------------------------------------------------------------------------------


def test_the_next_refresh_removes_what_a_killed_run_of_another_source_left(tmp_path: Path) -> None:
    old, new = random_pair(tmp_path, 9)
    work = tmp_path / "w"
    dead = work / "stackexchange"
    dead.mkdir(parents=True)
    (dead / LOCK_FILE).touch()
    (dead / "old-00003.bin").write_bytes(b"x" * 4000)
    live = work / "open-library"
    live.mkdir()
    (live / "new-00000.bin").write_bytes(b"y")
    holder = os.open(live / LOCK_FILE, os.O_RDWR | os.O_CREAT)
    fcntl.flock(holder, fcntl.LOCK_EX)  # a diff another process is in
    stranger = work / "not-ours"
    stranger.mkdir()
    (stranger / "keep.txt").write_text("no lock file: not a diff directory")
    try:
        run(Log(), None, old, new, work_dir=work)  # a small source, in memory
        assert sorted(p.name for p in work.iterdir()) == ["not-ours", "open-library"]
        assert (live / "new-00000.bin").read_bytes() == b"y"
        open_library = RefineryReader(old.dir)
        open_library.source_id = "open-library"
        with pytest.raises(DiffBusyError):
            build_plan(open_library, open_library, work)
        assert (live / "new-00000.bin").is_file()  # the live run's files are not touched
    finally:
        os.close(holder)
    assert sweep(work) == 1
    assert [p.name for p in work.iterdir()] == ["not-ours"]


# --- memory ----------------------------------------------------------------------------------------


class Synthetic:
    """A generation of ``n`` documents that exists only as its key columns (what the diff reads).
    A ``step`` of 2 holds every second id (and as many new ones); ``salt`` changes the content hash of
    the ids that divide by seven."""

    source_id, generation_id = "big", "g"

    def __init__(self, n: int, *, salt: bool = False, step: int = 1, per_part: int = 20_000) -> None:
        self.n, self.salt, self.step, self.per_part = n, salt, step, per_part
        self.dir = Path("/nonexistent")
        self.n_parts = -(-n // per_part)

    def __len__(self) -> int:
        return self.n

    def part_table(self, part: int, columns: Sequence[str]) -> tuple[pa.Table, np.ndarray[Any, Any]]:
        numbers = [
            i * self.step for i in range(part * self.per_part, min(self.n, (part + 1) * self.per_part))
        ]
        ids = [f"big/question/{i:09d}" for i in numbers]
        hashes = [
            f"{(i * 2654435761 + (self.salt and i % 7 == 0)) % 2**64:016x}".ljust(64, "0") for i in numbers
        ]
        table = pa.table({"doc_id": ids, "content_hash": hashes})  # pyright: ignore[reportUnknownMemberType]
        return table, np.arange(len(ids), dtype=np.int64)


def synthetic(n: int, **kw: Any) -> RefineryReader:
    """A :class:`Synthetic` generation, passed where a reader is expected (it has what the diff reads)."""
    return cast(RefineryReader, Synthetic(n, **kw))


def disk_peak(n: int, work: Path) -> tuple[int, int, int]:
    """Peak traced bytes of the whole disk diff of two synthetic copies of ``n`` documents (numpy and
    Python objects; Arrow's column buffers of the one part being read are not traced, on either path),
    with the changed and removed counts."""
    old, new = synthetic(n), synthetic(n, salt=True, step=2)
    tracemalloc.start()
    try:
        with build_plan(old, new, work) as plan:
            changed = sum(len(plan.changes(part)) for part in range(new.n_parts))
            removed = sum(len(rows) for rows in plan.removals())
            assert (changed, removed) == (plan.changed, plan.removed)
        return tracemalloc.get_traced_memory()[1], changed, removed
    finally:
        tracemalloc.stop()


def memory_peak(n: int) -> int:
    """The same for the in-memory key index alone (the old diff's first step)."""
    tracemalloc.start()
    try:
        keys = KeyIndex.build(synthetic(n))
        assert len(keys) == n
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.slow
def test_the_disk_diff_of_two_million_documents_stays_under_its_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The peak is the same for 1 M and 2 M documents (it does not grow with the count: both are past
    the point where the buffers fill and a bucket is full), and the in-memory key index of the old code
    is over the bound at 2 M: 121 bytes a document."""
    monkeypatch.setenv(
        "WSP_MEMORY_CEILING_CHECK", "off"
    )  # measured here, whatever ceiling the test runs under
    bound = 128 << 20
    half, changed_half, removed_half = disk_peak(1_000_000, tmp_path / "a")
    full, changed, removed = disk_peak(2_000_000, tmp_path / "b")
    # Every second old id is in the new copy, one in seven of those with a changed hash, and as many
    # new ids as old ones gone.
    assert (changed, removed) == (1_000_000 + 142_858, 1_000_000)
    assert (changed_half, removed_half) == (500_000 + 71_429, 500_000)
    assert half < bound
    assert full < bound
    assert full < half * 1.1  # twice the documents, the same memory
    print(f"disk diff peak: {half / 2**20:.1f} MiB at 1 M, {full / 2**20:.1f} MiB at 2 M")
    old_peak = memory_peak(2_000_000)
    print(f"in-memory key index peak at 2 M: {old_peak / 2**20:.1f} MiB")
    assert old_peak > 85 * 2_000_000 > bound  # 92 bytes a document here: no fingerprints, Arrow untraced
    assert not list(tmp_path.glob("*/*"))


def test_the_synthetic_generation_diffs_the_same_on_both_paths(tmp_path: Path) -> None:
    """The memory test's fixture, small: the disk diff's counts are the in-memory diff's."""
    old, new = synthetic(3_000, per_part=250), synthetic(3_000, salt=True, step=2, per_part=250)
    keys = KeyIndex.build(old)
    matched = np.zeros(len(keys), np.bool_)
    changed = 0
    for part in range(new.n_parts):
        k1, k2, content, fp, _ = part_keys(new, part)
        found = keys.find(k1, k2)
        matched[found[found >= 0]] = True
        changed += int((~unchanged(keys, found, content, fp)).sum())
    assert (changed, int((~matched).sum())) == (1_500 + 215, 1_500)
    with build_plan(old, new, tmp_path / "w", bucket_rows=100) as plan:
        assert (plan.changed, plan.removed) == (changed, 1_500)


# --- the ceiling -----------------------------------------------------------------------------------


def cgroup(root: Path, unit_high: str, slice_high: str, anon: int) -> Path:
    unit = root / "user.slice" / "whisipedia-background.slice" / "whisipedia-job-se-index.service"
    unit.mkdir(parents=True)
    (unit / "memory.high").write_text(unit_high + "\n")
    (unit / "memory.max").write_text("max\n")
    (unit / "memory.stat").write_text(f"anon {anon}\nfile 999999999999\n")
    (unit.parent / "memory.high").write_text(slice_high + "\n")
    (unit.parent / "memory.max").write_text("max\n")
    (unit.parent / "memory.stat").write_text(f"anon {anon * 2}\nfile 5\n")
    proc = root / "proc-cgroup"
    proc.write_text("0::/user.slice/whisipedia-background.slice/whisipedia-job-se-index.service\n")
    return proc


def test_a_structure_that_cannot_fit_is_refused_with_the_ceiling_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WSP_MEMORY_CEILING_CHECK", raising=False)
    gib = 2**30
    proc = cgroup(tmp_path, str(3 * gib), str(9 * gib), gib)
    assert memory_ceiling(tmp_path, proc) == ("whisipedia-job-se-index.service", "MemoryHigh", 3 * gib, gib)
    require_memory(
        2 * gib, "a key index", cgroup_root=tmp_path, proc=proc
    )  # fits exactly: file pages do not count
    with pytest.raises(MemoryCeilingError) as err:
        require_memory(int(5.7 * gib), "the key index of stackexchange", cgroup_root=tmp_path, proc=proc)
    text = str(err.value)
    assert "whisipedia-job-se-index.service has MemoryHigh=3,072 MiB" in text
    assert "1,024 MiB of it is in use" in text
    assert "the key index of stackexchange needs about 5,837 MiB" in text
    assert isinstance(err.value, MemoryError)  # the orchestrator files it under resources
    monkeypatch.setenv("WSP_MEMORY_CEILING_CHECK", "off")
    require_memory(50 * gib, "anything", cgroup_root=tmp_path, proc=proc)


def test_the_tightest_level_is_the_ceiling_and_none_is_no_ceiling(tmp_path: Path) -> None:
    gib = 2**30
    proc = cgroup(tmp_path / "m", "max", "max", gib)
    unit = tmp_path / "m" / "user.slice" / "whisipedia-background.slice" / "whisipedia-job-se-index.service"
    (unit / "memory.max").write_text(f"{6 * gib}\n")  # only a hard limit
    assert memory_ceiling(tmp_path / "m", proc) == (unit.name, "MemoryMax", 6 * gib, gib)
    (unit / "memory.high").write_text(f"{7 * gib}\n")  # and a throttle line above it: the lower binds
    assert memory_ceiling(tmp_path / "m", proc) == (unit.name, "MemoryMax", 6 * gib, gib)
    (unit / "memory.high").write_text(f"{5 * gib}\n")
    assert memory_ceiling(tmp_path / "m", proc) == (unit.name, "MemoryHigh", 5 * gib, gib)
    proc = cgroup(tmp_path / "a", "max", str(4 * gib), gib)  # the unit has none: the slice binds (2 GiB used)
    assert memory_ceiling(tmp_path / "a", proc) == (
        "whisipedia-background.slice",
        "MemoryHigh",
        4 * gib,
        2 * gib,
    )
    proc = cgroup(tmp_path / "b", "max", "max", gib)
    assert memory_ceiling(tmp_path / "b", proc) is None
    require_memory(10**15, "anything", cgroup_root=tmp_path / "b", proc=proc)
    assert memory_ceiling(tmp_path / "c", tmp_path / "missing") is None


def test_a_large_in_memory_key_index_asks_the_ceiling_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import wsp_index.delta as delta

    asked: list[tuple[int, str]] = []

    def ask(need: int, what: str) -> None:
        asked.append((need, what))

    monkeypatch.setattr(delta, "require_memory", ask)
    KeyIndex.build(synthetic(3_000, per_part=1_000))
    assert asked == []
    monkeypatch.setattr(delta, "KEY_INDEX_CHECK_DOCS", 3_000)
    KeyIndex.build(synthetic(3_000, per_part=1_000))
    assert asked == [(121 * 3_000, "the in-memory key index of big/g (3,000 documents)")]


def test_a_seal_that_cannot_fit_fails_at_once_and_seals_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Open-library, 2026-11-16: every document refined, then 31 minutes at the ceiling with no error."""
    import wsp_index.refinery as refinery

    gib = 2**30
    proc = cgroup(tmp_path / "cg", str(5 * gib), str(9 * gib), 4 * gib)
    monkeypatch.delenv("WSP_MEMORY_CEILING_CHECK", raising=False)
    monkeypatch.setattr(refinery, "SEAL_CHECK_DOCS", 10)
    monkeypatch.setattr(
        refinery, "SEAL_EXTRA_BYTES", 200 * 2**20
    )  # as if each of the 12 were 4.4 M documents

    def ask(need: int, what: str) -> None:
        require_memory(need, what, cgroup_root=tmp_path / "cg", proc=proc)

    monkeypatch.setattr(refinery, "require_memory", ask)
    docs = [doc("enc", f"d{i:02d}", f"Doc {i}") for i in range(12)]
    writer = RefineryWriter(tmp_path, "enc", "g1", docs_per_file=5)
    writer.write(docs)
    with pytest.raises(
        MemoryCeilingError, match=r"sealing enc/g1 \(the id index of 12 documents\) needs about 2,400 MiB"
    ):
        writer.close()
    assert not refinery.is_sealed(writer.dir)
    monkeypatch.setattr(refinery, "SEAL_EXTRA_BYTES", 46)
    assert writer.close().docs == 12  # room again: the same writer seals
    assert refinery.is_sealed(writer.dir)


def test_a_refine_whose_seal_can_never_fit_stops_while_it_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not at its last document: 66 bytes a document written so far against the whole ceiling."""
    import wsp_index.refinery as refinery

    monkeypatch.delenv("WSP_MEMORY_CEILING_CHECK", raising=False)
    monkeypatch.setattr(refinery, "SEAL_CHECK_DOCS", 10)
    limit = {"bytes": 66 * 20}

    def ceiling() -> tuple[str, str, int, int]:
        return ("whisipedia-step-refine-2805.service", "MemoryHigh", limit["bytes"], 10**12)

    monkeypatch.setattr(refinery, "memory_ceiling", ceiling)
    docs = [doc("enc", f"d{i:02d}", f"Doc {i}") for i in range(40)]
    writer = RefineryWriter(tmp_path, "enc", "g1", docs_per_file=5)
    writer.write(docs[:20])  # 20 documents: 1,320 bytes, fits exactly (what is in use now is not counted)
    with pytest.raises(MemoryCeilingError, match=r"whisipedia-step-refine-2805.service has MemoryHigh="):
        writer.write(docs[20:])
    assert not refinery.is_sealed(writer.dir)
    monkeypatch.setenv("WSP_MEMORY_CEILING_CHECK", "off")
    other = RefineryWriter(tmp_path, "enc", "g2", docs_per_file=5)
    other.write(docs)


def test_leftovers_of_a_large_held_source_ask_the_ceiling_before_the_first_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refresh without the old generation finds leftovers with a key index of the new one in memory,
    after every part is loaded: refused before the first, not after the last (review 2026-11-27)."""
    from wsp_index import TantivyConfig, TantivyIndex

    old, new = random_pair(tmp_path, 13)
    monkeypatch.setattr(sync, "KEY_INDEX_CHECK_DOCS", 10)

    def refuse(need: int, what: str) -> None:
        raise MemoryCeilingError(f"{what}: {need}")

    with TantivyIndex(tmp_path / "ix", TantivyConfig(writer_heap_bytes=50_000_000, writer_threads=1)) as idx:
        refresh(idx, None, None, old)
        held = idx.num_docs
        monkeypatch.setattr(sync, "require_memory", refuse)
        upserts: list[int] = []

        def upsert(*_a: Any, **_kw: Any) -> int:
            upserts.append(1)
            return 0

        monkeypatch.setattr(TantivyIndex, "upsert", upsert)
        with pytest.raises(MemoryCeilingError, match=rf"leftover documents of enc .*: {121 * len(new)}$"):
            refresh(idx, None, None, new)
        assert upserts == []
        assert idx.num_docs == held
