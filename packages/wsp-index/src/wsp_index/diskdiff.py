"""The generation diff of :mod:`wsp_index.delta` for generations of any size: the key index on the
local disk, joined a bucket at a time, in memory that does not grow with the document count.

The in-memory key index costs 121 bytes a document at its peak: 5.7 GB for Stack Exchange's 46.9 M
documents, under a 4 GB ceiling, where a job does not fail but stands still (plan E, 2026-11-27; the
same shape ended the open-library refine on 2026-11-16). Here the same keys go to files instead:

1. **Old copy, part by part**: one 40-byte row a live document (the id fingerprint's two halves, the
   content prefix, the index fingerprint, part, position), appended to the bucket file that the top
   bits of the id fingerprint choose. The fingerprint is a blake2b hash, so the buckets are even.
2. **New copy**, the same, with each row's place among its part's live rows.
3. **Bucket by bucket**: the old bucket becomes a :class:`~wsp_index.delta.KeyIndex` of about
   :data:`BUCKET_ROWS` documents, the new bucket is looked up in it with the same
   :meth:`~wsp_index.delta.KeyIndex.find` and judged by the same :func:`~wsp_index.delta.unchanged`
   as the in-memory diff. Changed rows go to files grouped by *new part*, old rows nothing matched to
   files grouped by *old part*; the two key buckets are deleted.
4. :func:`planned_part_delta` then gives :func:`wsp_index.sync.refresh` one new part's changes (only
   parts with changes are read again), and :func:`planned_removals` the dropped documents in storage
   order: the same records, in the same order, as :func:`~wsp_index.delta.part_delta` and
   :func:`~wsp_index.delta.removed_records`.

Why the results are the same: every row meets, in its bucket, exactly the old rows that share the top
bits of its id fingerprint, which are all the rows :meth:`KeyIndex.find` could have returned for it;
among old rows with one id the first in storage order wins in both, since a bucket keeps the order its
rows were read in and both sorts are stable.

Memory: one part's ids as today, then the larger of :data:`SPILL_BYTES` of key rows waiting to be
written (twice that while a part is added) and one bucket pair with its sort (about 250 bytes a bucket
row: 65 MB at the default size) beside half of :data:`SPILL_BYTES` of results, whatever the source's
size, up to :data:`MAX_BUCKETS` x :data:`BUCKET_ROWS` (1.07 billion) documents. Beyond the count there
is only an 8-byte counter a *part*. Disk: 40 bytes a document of both copies while the buckets are
joined (3.1 GB for Stack Exchange), 16 a changed and 8 a removed one until the refresh ends.

The directory (``<work>/<source>``) is this run's alone, held by a lock file for the life of the run:
:func:`build_plan` empties what a killed run left in it, :meth:`DiffPlan.close` removes it, and
:func:`sweep` (called at every refresh) removes those of other sources whose process is gone. A plan is
never reused by a later run: a resumed refresh builds it again, as it built the key index again, and
skips by its checkpoint. It is refused on a network filesystem.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

import numpy as np
import numpy.typing as npt

from wsp_core.ids import DocId
from wsp_core.memory import drop_file_cache, memory_line
from wsp_core.model import ChangeKind, ChangeRecord, DocRecord
from wsp_index.delta import (
    I64,
    KEY_COLUMNS,
    KeyIndex,
    OldHashes,
    PartDelta,
    part_keys,
    unchanged,
)
from wsp_index.localfs import REMOTE_FS_TYPES, RemoteFilesystemError, filesystem_type
from wsp_index.refinery import COLUMNS, RefineryReader, record_from_row

Rows = npt.NDArray[Any]  # a structured array of one of the row types below

KEY_ROW = np.dtype(
    [("k1", "<u8"), ("k2", "<u8"), ("content", "<u8"), ("fp", "<u8"), ("part", "<u4"), ("row", "<u4")]
)
CHANGE_ROW = np.dtype([("part", "<u4"), ("row", "<u4"), ("old_part", "<u4"), ("old_pos", "<u4")])
GONE_ROW = np.dtype([("part", "<u4"), ("pos", "<u4")])
NO_PART = 0xFFFFFFFF  # ``old_part`` of a row the old copy does not hold (ADDED)

BUCKET_ROWS = 1 << 18  # documents a bucket (and a group of parts) is sized for
MAX_BUCKETS = 4096
SPILL_BYTES = 32 << 20  # rows held before they are appended to their bucket files
LOCK_FILE = ".wsp-diff.lock"  # a name no other store uses: sweep removes only directories holding it
_FREE_MARGIN = 256 << 20


class DiffBusyError(RuntimeError):
    """Another live process holds this source's diff directory."""


class DiffFileError(OSError):
    """A bucket file does not hold the rows written to it (a short write, a file removed)."""


class _Spill:
    """Rows appended to numbered bucket files, a bucket's rows in the order they were added.

    Rows wait in memory up to ``buffer_bytes``, then each bucket's are appended to its file, one file
    open at a time: no file handle per bucket, so the bucket count has no limit of its own.

    The rows added to each bucket are counted, and :meth:`load` refuses a file of any other size: a
    write cut short by a full disk would otherwise read back as fewer rows, which is a wrong diff with
    no error (documents never upserted or never removed, and a checkpoint that says done)."""

    def __init__(self, directory: Path, name: str, dtype: np.dtype[Any], buffer_bytes: int) -> None:
        self._dir, self._name, self._dtype, self._limit = directory, name, dtype, buffer_bytes
        self._held: dict[int, list[Rows]] = {}
        self._bytes = 0
        self._rows: dict[int, int] = {}  # rows added to each bucket, written or waiting

    def path(self, bucket: int) -> Path:
        return self._dir / f"{self._name}-{bucket:05d}.bin"

    def add(self, bucket: I64, rows: Rows) -> None:
        if not len(rows):
            return
        order = np.argsort(bucket, kind="stable")
        bucket, rows = bucket[order], rows[order]
        bounds = np.flatnonzero(np.diff(bucket)) + 1
        starts = [0, *bounds.tolist()]
        for start, stop in zip(starts, [*starts[1:], len(rows)], strict=True):
            b = int(bucket[start])
            self._held.setdefault(b, []).append(rows[start:stop])
            self._rows[b] = self._rows.get(b, 0) + stop - start
        self._bytes += rows.nbytes
        if self._bytes >= self._limit:
            self.flush()

    def flush(self) -> None:
        for bucket, chunks in self._held.items():
            with open(self.path(bucket), "ab") as f:
                for chunk in chunks:
                    f.write(memoryview(np.ascontiguousarray(chunk)).cast("B"))
                f.flush()  # a failed write is an error here, not swallowed when the file closes
        self._held.clear()
        self._bytes = 0

    def load(self, bucket: int) -> Rows:
        """The bucket's rows (flushed ones only: :meth:`flush` first)."""
        path, expected = self.path(bucket), self._rows.get(bucket, 0)
        if not expected:
            return np.zeros(0, self._dtype)
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            size = -1
        if size != expected * self._dtype.itemsize:
            raise DiffFileError(
                f"{path} holds {size} bytes, not the {expected * self._dtype.itemsize} written to it "
                "(-1: the file is gone): the diff is not applied; run again"
            )
        rows = np.fromfile(path, dtype=self._dtype)
        if len(rows) != expected:
            raise DiffFileError(f"{path}: {len(rows)} rows read, {expected} written")
        return rows

    def drop(self, bucket: int) -> None:
        self.path(bucket).unlink(missing_ok=True)
        self._rows.pop(bucket, None)


def _locked(directory: Path) -> int | None:
    """An exclusive lock on ``directory``'s lock file as an open descriptor, or ``None`` when a live
    process holds it. The descriptor is the lock: closing it (or the process ending) releases it."""
    while True:
        try:
            fd = os.open(directory / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)
        except FileNotFoundError:  # removed under us by another process's sweep
            return None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        try:
            if os.fstat(fd).st_ino == os.stat(directory / LOCK_FILE).st_ino:
                return fd
        except FileNotFoundError:
            pass
        os.close(fd)  # the file we locked was removed meanwhile (a sweep): lock the one now there


def _remove(directory: Path) -> bool:
    """Remove a diff directory whose lock the caller holds: its files first, the lock file last, then
    the directory. While any file is being removed the lock file is still there and locked, so another
    process cannot claim the directory and have its new files removed with the old ones."""
    with suppress(OSError):
        for left in directory.iterdir():
            if left.name == LOCK_FILE:
                continue
            if left.is_dir() and not left.is_symlink():
                shutil.rmtree(left, ignore_errors=True)
            else:
                left.unlink(missing_ok=True)
    with suppress(OSError):
        (directory / LOCK_FILE).unlink(missing_ok=True)
    with suppress(OSError):
        directory.rmdir()
    return not directory.exists()


def sweep(work_dir: Path) -> int:
    """Remove the diff directories under ``work_dir`` that no live process holds (a run that was
    killed left its files). Returns how many were removed."""
    removed = 0
    try:
        entries = sorted(p for p in work_dir.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return 0
    for entry in entries:
        if not (entry / LOCK_FILE).is_file():
            continue  # not a diff directory of ours: never removed
        fd = _locked(entry)
        if fd is None:
            continue
        try:
            removed += _remove(entry)
        finally:
            os.close(fd)
    return removed


def usable(work_dir: Path) -> bool:
    """Whether diff files may be written under ``work_dir``: never on a network filesystem."""
    probe = work_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return filesystem_type(probe) not in REMOTE_FS_TYPES


class DiffPlan:
    """What turns the old copy into the new one, in files: the changed rows of each new part and the
    old rows the new copy dropped. Built by :func:`build_plan`; :meth:`close` removes the files."""

    def __init__(
        self,
        directory: Path,
        lock_fd: int,
        new_rows: I64,
        new_groups: I64,
        old_groups: I64,
        changes: _Spill,
        gone: _Spill,
        changed: int,
        removed: int,
    ) -> None:
        self.directory = directory
        self._lock_fd: int | None = lock_fd
        self.new_rows = new_rows  # live rows of each new part, as read when the plan was built
        self._new_groups, self._old_groups = new_groups, old_groups
        self._changes, self._gone = changes, gone
        self.changed, self.removed = changed, removed
        self._group = -1
        self._group_rows: Rows = np.zeros(0, CHANGE_ROW)

    def __enter__(self) -> DiffPlan:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def changes(self, part: int) -> Rows:
        """:data:`CHANGE_ROW` rows of one new part, by row. Parts are asked for in ascending order by
        the refresh, so one group of parts is held at a time."""
        group = int(self._new_groups[part])
        if group != self._group:
            rows = self._changes.load(group)
            self._group_rows = rows[np.lexsort((rows["row"], rows["part"]))]
            self._group = group
        parts = self._group_rows["part"]
        lo, hi = np.searchsorted(parts, part, side="left"), np.searchsorted(parts, part, side="right")
        return self._group_rows[lo:hi]

    def removals(self, skip: int = 0) -> Iterator[Rows]:
        """:data:`GONE_ROW` rows in storage order (part, then position), a group of old parts at a
        time, past the first ``skip``."""
        groups = int(self._old_groups.max()) + 1 if len(self._old_groups) else 0
        for group in range(groups):
            rows = self._gone.load(group)
            if skip >= len(rows):
                skip -= len(rows)
                continue
            rows = rows[np.lexsort((rows["pos"], rows["part"]))]
            yield rows[skip:]
            skip = 0

    def close(self) -> None:
        if self._lock_fd is None:
            return
        try:
            _remove(self.directory)
        finally:
            os.close(self._lock_fd)
            self._lock_fd = None


def _groups(rows_per_part: I64, group_rows: int) -> I64:
    """A group number for each part, ascending with the part, a group holding about ``group_rows``
    rows (one part more at most), so that a group's rows sort in bounded memory."""
    before = np.cumsum(rows_per_part) - rows_per_part
    return (before // group_rows).astype(np.int64)


def _spill_keys(
    reader: RefineryReader,
    spill: _Spill,
    buckets: int,
    *,
    derive_missing: bool,
    old: bool,
    progress: Callable[[str], None] | None,
) -> I64:
    """Write the diff keys of every live row of ``reader`` to ``spill`` by id-fingerprint bucket;
    returns the live rows of each part. ``row`` is the position in the part file for the old copy (what
    :class:`OldHashes` reads by) and the place among the part's live rows for the new one."""
    counts = np.zeros(reader.n_parts, np.int64)
    for part in range(reader.n_parts):
        k1, k2, content, fp, pos = part_keys(reader, part, derive_missing=derive_missing)
        rows = np.zeros(len(k1), KEY_ROW)
        rows["k1"], rows["k2"], rows["content"], rows["fp"] = k1, k2, content, fp
        rows["part"] = part
        rows["row"] = pos if old else np.arange(len(k1), dtype=np.int64)
        counts[part] = len(k1)
        # The top 32 bits of the fingerprint, scaled to the bucket count: even for any count.
        spill.add((((k1 >> np.uint64(32)) * np.uint64(buckets)) >> np.uint64(32)).astype(np.int64), rows)
        drop_file_cache(reader.dir / f"part-{part:05d}.parquet")  # a NAS part's pages: not this job's to keep
        if progress and part % 64 == 63:
            which = "" if old else " (new copy)"
            progress(
                f"  keys {reader.source_id}/{reader.generation_id}{which}: {part + 1}/{reader.n_parts} parts"
            )
    spill.flush()
    return counts


def _claim(work_dir: Path, name: str) -> tuple[Path, int]:
    """This run's directory under ``work_dir``, locked and emptied of what a killed run left."""
    if not usable(work_dir):
        raise RemoteFilesystemError(f"the diff's files must be on a local disk, not under {work_dir}")
    directory = work_dir / name
    fd: int | None = None
    for _ in range(40):  # a sweep in another process holds the lock only while it removes: 2 s at most
        directory.mkdir(parents=True, exist_ok=True)
        fd = _locked(directory)
        if fd is not None:
            break
        time.sleep(0.05)
    if fd is None:
        raise DiffBusyError(f"another process is diffing in {directory}")
    try:
        for left in directory.iterdir():
            if left.name == LOCK_FILE:
                continue
            if left.is_dir() and not left.is_symlink():
                shutil.rmtree(left)
            else:
                left.unlink(missing_ok=True)
    except BaseException:
        os.close(fd)
        raise
    return directory, fd


def build_plan(
    old: RefineryReader,
    new: RefineryReader,
    work_dir: Path,
    *,
    derive_old: bool = False,
    progress: Callable[[str], None] | None = None,
    bucket_rows: int | None = None,
    spill_bytes: int | None = None,
) -> DiffPlan:
    """Diff ``old`` and ``new`` into files under ``work_dir/<source>`` (see the module docstring).
    ``bucket_rows`` and ``spill_bytes`` default to :data:`BUCKET_ROWS` and :data:`SPILL_BYTES`.

    Raises ``OSError`` before writing when the disk lacks the room, :class:`DiffBusyError` when another
    live process diffs the same source, ``RemoteFilesystemError`` for a directory on a network mount;
    :class:`DiffFileError` when a bucket file does not hold what was written to it."""
    bucket_rows = BUCKET_ROWS if bucket_rows is None else bucket_rows
    spill_bytes = SPILL_BYTES if spill_bytes is None else spill_bytes
    n_old, n_new = len(old), len(new)
    directory, lock_fd = _claim(work_dir, new.source_id)
    try:
        need = KEY_ROW.itemsize * (n_old + n_new) + CHANGE_ROW.itemsize * n_new + GONE_ROW.itemsize * n_old
        free = shutil.disk_usage(directory).free
        if free < need + _FREE_MARGIN:
            raise OSError(
                f"the diff of {new.source_id}/{new.generation_id} needs up to {need / 1e6:,.0f} MB in "
                f"{directory}, which has {free / 1e6:,.0f} MB free"
            )
        buckets = min(MAX_BUCKETS, max(1, -(-max(n_old, n_new) // bucket_rows)))
        old_keys = _Spill(directory, "old", KEY_ROW, spill_bytes)
        new_keys = _Spill(directory, "new", KEY_ROW, spill_bytes)
        old_rows = _spill_keys(old, old_keys, buckets, derive_missing=derive_old, old=True, progress=progress)
        new_rows = _spill_keys(new, new_keys, buckets, derive_missing=False, old=False, progress=progress)
        old_groups, new_groups = _groups(old_rows, bucket_rows), _groups(new_rows, bucket_rows)
        # Both wait beside a bucket being joined: a quarter of the keys' buffer each.
        changes = _Spill(directory, "changed", CHANGE_ROW, spill_bytes // 4)
        gone = _Spill(directory, "gone", GONE_ROW, spill_bytes // 4)
        changed = removed = 0
        for bucket in range(buckets):
            c, g = _join(old_keys.load(bucket), new_keys.load(bucket))
            changed += len(c)
            removed += len(g)
            changes.add(new_groups[c["part"]], c)
            gone.add(old_groups[g["part"]], g)
            old_keys.drop(bucket)
            new_keys.drop(bucket)
        changes.flush()
        gone.flush()
        if progress:
            progress(
                f"  diff {new.source_id}/{new.generation_id}: {changed:,} of {int(new_rows.sum()):,} "
                f"documents to upsert, {removed:,} of {int(old_rows.sum()):,} to remove ({buckets} buckets, "
                f"{directory}); " + memory_line()
            )
        return DiffPlan(directory, lock_fd, new_rows, new_groups, old_groups, changes, gone, changed, removed)
    except BaseException:
        try:
            _remove(directory)
        finally:
            os.close(lock_fd)
        raise


def _column[T: np.generic](rows: Rows, name: str, dtype: type[T]) -> npt.NDArray[T]:
    """One field of ``rows`` as an array of its own (a field view strides over the whole row)."""
    return np.ascontiguousarray(rows[name]).astype(dtype, copy=False)


def _join(old_rows: Rows, new_rows: Rows) -> tuple[Rows, Rows]:
    """One bucket: the :data:`CHANGE_ROW` of every new row the old bucket does not hold unchanged, and
    the :data:`GONE_ROW` of every old row no new row matched. The old rows arrive in the order the
    in-memory key index is concatenated in, and the sort is the same stable one, so ties (one id twice
    in the old copy) fall as they do there."""
    order = np.lexsort((old_rows["k2"], old_rows["k1"]))
    old_rows = old_rows[order]
    keys = KeyIndex(
        _column(old_rows, "k1", np.uint64),
        _column(old_rows, "k2", np.uint64),
        _column(old_rows, "content", np.uint64),
        _column(old_rows, "part", np.uint32),
        _column(old_rows, "row", np.uint32),
        _column(old_rows, "fp", np.uint64),
    )
    found = keys.find(_column(new_rows, "k1", np.uint64), _column(new_rows, "k2", np.uint64))
    same = unchanged(keys, found, _column(new_rows, "content", np.uint64), _column(new_rows, "fp", np.uint64))
    at = np.flatnonzero(~same)
    hit = found[at]
    changes = np.zeros(len(at), CHANGE_ROW)
    changes["part"], changes["row"] = new_rows["part"][at], new_rows["row"][at]
    changes["old_part"] = NO_PART
    held = hit >= 0
    changes["old_part"][held] = keys.part[hit[held]]
    changes["old_pos"][held] = keys.pos[hit[held]]
    matched = np.zeros(len(keys), np.bool_)
    matched[found[found >= 0]] = True
    lost = np.flatnonzero(~matched)
    gone = np.zeros(len(lost), GONE_ROW)
    gone["part"], gone["pos"] = keys.part[lost], keys.pos[lost]
    return changes, gone


def planned_part_delta(
    new: RefineryReader, part: int, plan: DiffPlan, old_hashes: OldHashes, *, with_documents: bool = True
) -> PartDelta:
    """:func:`~wsp_index.delta.part_delta` from a plan: the same records and documents, and a part
    without changes is not read at all. ``matched`` is empty: the plan knows the removals already."""
    none = np.zeros(0, np.int64)
    rows = plan.changes(part)
    if not len(rows):
        return PartDelta(part, [], [], none)
    table, pos = new.part_table(part, KEY_COLUMNS)
    if table.num_rows != int(plan.new_rows[part]):
        raise RuntimeError(
            f"{new.dir} part {part} has {table.num_rows} live rows, {int(plan.new_rows[part])} when it was "
            "diffed: the copy changed under the diff"
        )
    ids = cast(list[str], table.column("doc_id").to_pylist())
    hashes = cast(list[str], table.column("content_hash").to_pylist())
    records: list[ChangeRecord] = []
    gen = new.generation_id
    at = cast(list[int], rows["row"].tolist())
    old_parts = cast(list[int], rows["old_part"].tolist())
    old_positions = cast(list[int], rows["old_pos"].tolist())
    for i, old_part, old_pos in zip(at, old_parts, old_positions, strict=True):
        if old_part == NO_PART:
            records.append(ChangeRecord(DocId(ids[i]), ChangeKind.ADDED, gen, None, hashes[i]))
        else:
            _, old_hash = old_hashes.get(old_part, old_pos)
            records.append(ChangeRecord(DocId(ids[i]), ChangeKind.MODIFIED, gen, old_hash, hashes[i]))
    documents: list[DocRecord] = []
    if with_documents:
        changed = rows["row"].astype(np.int64)
        documents = [record_from_row(r) for r in new.part_rows(part, pos[changed], COLUMNS).to_pylist()]
    return PartDelta(part, records, documents, none)


def planned_removals(
    plan: DiffPlan, old_hashes: OldHashes, generation_id: str, *, skip: int = 0
) -> Iterator[ChangeRecord]:
    """:func:`~wsp_index.delta.removed_records` from a plan, past the first ``skip`` (those a run
    deleted and published before it stopped): the same records in the same storage order."""
    for rows in plan.removals(skip):
        parts, positions = cast(list[int], rows["part"].tolist()), cast(list[int], rows["pos"].tolist())
        for part, pos in zip(parts, positions, strict=True):
            doc_id, old_hash = old_hashes.get(part, pos)
            yield ChangeRecord(DocId(doc_id), ChangeKind.REMOVED, generation_id, old_hash, None)
