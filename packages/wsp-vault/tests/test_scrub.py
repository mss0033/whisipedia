import os
from collections.abc import Callable
from pathlib import Path

import pytest
from vaultkit import GEN, SOURCE, Clock, SealFn, corrupt

from wsp_core.model import GenerationStatus, VerdictStatus
from wsp_vault.ledger import JsonlLedger
from wsp_vault.manifest import MANIFEST_NAME, SIGNATURE_NAME, STAGING_RECORD
from wsp_vault.scrub import RateLimiter, Scrubber
from wsp_vault.signing import Ed25519Signer
from wsp_vault.vault import FileVault


@pytest.fixture
def scrubber(vault: FileVault, tmp_path: Path, clock: Clock, ledger: JsonlLedger) -> Scrubber:
    return Scrubber(vault, tmp_path / "local" / "scrub.sqlite", ledger=ledger, clock=clock)


def test_clean_vault_scrubs_clean_and_schedules(scrubber: Scrubber, seal: SealFn, clock: Clock) -> None:
    seal()
    first = scrubber.run()
    assert first.ok
    assert first.complete
    assert first.files_checked == 7  # 3 data + 4 fake parity files
    assert first.bytes_hashed > 0
    assert scrubber.run().files_checked == 0
    clock.advance(days=31)
    assert scrubber.run().files_checked == 7


def _truncate(path: Path) -> None:
    os.chmod(path, 0o644)
    os.truncate(path, 3)


def _delete(path: Path) -> None:
    path.unlink()


@pytest.mark.parametrize(
    ("damage", "status"),
    [
        (corrupt, VerdictStatus.MISMATCH),
        (_truncate, VerdictStatus.MISMATCH),
        (_delete, VerdictStatus.MISSING),
    ],
)
def test_damage_is_detected(
    scrubber: Scrubber, seal: SealFn, damage: Callable[[Path], None], status: VerdictStatus
) -> None:
    lib = seal()
    damage(lib / "upstream/beta.txt")
    report = scrubber.run()
    assert [(f.relpath, f.status) for f in report.findings] == [("upstream/beta.txt", status)]


def test_bad_signature_and_unexpected_files(scrubber: Scrubber, seal: SealFn, vault: FileVault) -> None:
    lib = seal()
    (lib / "upstream/stray.bin").write_bytes(b"?")
    corrupt(lib / "MANIFEST.json.sig", offset=50)
    report = scrubber.run()
    assert [(f.relpath, f.detail) for f in report.findings] == [
        (None, f"{SOURCE}/{GEN}: manifest signature invalid")
    ]


def test_unexpected_file_reported(scrubber: Scrubber, seal: SealFn) -> None:
    lib = seal()
    (lib / "upstream/stray.bin").write_bytes(b"?")
    assert [(f.relpath, f.detail) for f in scrubber.run().findings] == [
        ("upstream/stray.bin", "unexpected file")
    ]


def test_budget_makes_run_resumable(scrubber: Scrubber, seal: SealFn, ledger: JsonlLedger) -> None:
    seal()
    partial = scrubber.run(max_files=2)
    assert (partial.files_checked, partial.complete) == (2, False)
    rest = scrubber.run(max_bytes=1)
    assert (rest.files_checked, rest.complete) == (1, False)
    final = scrubber.run()
    assert (final.files_checked, final.complete) == (4, True)
    assert [e.data["complete"] for e in ledger.events() if e.kind == "scrub.run"] == [False, False, True]


def test_failed_files_are_rechecked_every_run(scrubber: Scrubber, seal: SealFn) -> None:
    lib = seal()
    corrupt(lib / "upstream/beta.txt")
    assert len(scrubber.run().findings) == 1
    again = scrubber.run()
    assert again.files_checked == 1
    assert len(again.findings) == 1


def test_pause_stops_between_files(vault: FileVault, tmp_path: Path, seal: SealFn) -> None:
    seal()
    report = Scrubber(vault, tmp_path / "s.sqlite", should_pause=lambda: True).run()
    assert (report.files_checked, report.complete) == (0, False)


def test_state_must_not_live_on_the_vault(vault: FileVault, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="local disk"):
        Scrubber(vault, tmp_path / "vault" / "scrub.sqlite")


def test_pruned_generations_drop_out_of_state(scrubber: Scrubber, seal: SealFn, vault: FileVault) -> None:
    seal()
    scrubber.run()
    lib = vault.library_path(SOURCE, GEN)
    lib.rename(vault.root.parent / "pruned-elsewhere")
    report = scrubber.run()
    assert report.findings == ()


def test_rate_limiter_paces_with_injected_clock() -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    limiter = RateLimiter(100.0, monotonic=lambda: now[0], sleep=sleep)
    limiter.consume(50)
    limiter.consume(150)
    assert slept == [0.5, 1.5]
    RateLimiter(None).consume(10**9)
    with pytest.raises(ValueError, match="positive"):
        RateLimiter(0)


def test_rate_limit_is_applied_during_scrub(vault: FileVault, tmp_path: Path, seal: SealFn) -> None:
    seal()
    now = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    report = Scrubber(
        vault, tmp_path / "s.sqlite", bytes_per_sec=1000, monotonic=lambda: now[0], sleep=sleep
    ).run()
    assert sum(slept) == pytest.approx(report.bytes_hashed / 1000)


# --- the inventory lives in the state file, not in the process (2026-12-02) ---------------------------


def _seal_many(
    vault: FileVault, make_local: Callable[[str, bytes], Path], generations: int, files: int
) -> list[str]:
    ids = [f"2026-11-{n + 1:02d}" for n in range(generations)]
    for gen in ids:
        vault.stage(SOURCE, gen)
        for n in range(files):
            rel = f"dir{n % 7}/file-{n:05d}.bin"
            vault.ingest(SOURCE, gen, make_local(f"{gen}/{rel}", f"{gen}:{n}".encode()), rel)
        vault.seal(SOURCE, gen, parity_percent=None)
    return ids


def _count_manifest_reads(vault: FileVault, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reads: list[str] = []
    real = vault.manifest

    def manifest(source_id: str, generation_id: str, *, fresh: bool = False) -> object:
        reads.append(generation_id)
        return real(source_id, generation_id, fresh=fresh)

    monkeypatch.setattr(vault, "manifest", manifest)
    return reads


def test_the_inventory_is_not_kept_in_the_process(
    vault: FileVault, tmp_path: Path, clock: Clock, make_local: Callable[[str, bytes], Path]
) -> None:
    """2026-12-02: 1,035,511 files were 1.5 GB of objects in the orchestrator, for its whole life. A
    scrubber that has run holds nothing for a file: what it allocated per file is gone when run()
    returns (the old one kept an item and its key for each: over 150 bytes a file from this module
    alone, besides the path and the manifest entry)."""
    import gc
    import tracemalloc

    _seal_many(vault, make_local, generations=3, files=40)
    scrubber = Scrubber(vault, tmp_path / "local" / "scrub.sqlite", clock=clock)
    tracemalloc.start()
    try:
        report = scrubber.run()
        gc.collect()
        snapshot = tracemalloc.take_snapshot()
    finally:
        tracemalloc.stop()
    assert (report.files_checked, report.ok, report.complete) == (120, True, True)
    kept = sum(
        stat.size
        for stat in snapshot.filter_traces([tracemalloc.Filter(True, "*/wsp_vault/scrub.py")]).statistics(
            "filename"
        )
    )
    assert kept < 120 * 40, f"{kept} bytes still held for 120 files"
    assert scrubber.run().files_checked == 0  # and what it wrote down is enough for the next run


def test_a_new_scrubber_does_not_read_every_manifest_again(
    vault: FileVault,
    tmp_path: Path,
    clock: Clock,
    make_local: Callable[[str, bytes], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The inventory outlives the process: a daemon that starts finds it in the state file, and reads
    again only the documents that changed (the old one read every manifest of the vault over SMB after
    each start, to rebuild the objects it kept)."""
    ids = _seal_many(vault, make_local, generations=3, files=4)
    state = tmp_path / "local" / "scrub.sqlite"
    assert Scrubber(vault, state, clock=clock).run(max_files=5).files_checked == 5
    reads = _count_manifest_reads(vault, monkeypatch)
    again = Scrubber(vault, state, clock=clock).run()
    assert reads == []
    assert (again.files_checked, again.ok, again.complete) == (7, True, True)  # the rest, no file twice
    # A generation whose documents changed is read again, alone.
    manifest = vault.library_path(SOURCE, ids[1]) / "MANIFEST.json"
    os.utime(manifest, ns=(1, 1))
    assert Scrubber(vault, state, clock=clock).run().ok
    assert reads == [ids[1]]


def test_damage_is_found_by_a_scrubber_that_never_read_the_manifest(
    vault: FileVault, tmp_path: Path, clock: Clock, make_local: Callable[[str, bytes], Path]
) -> None:
    """What a later process knows of a file is what the first one wrote down: it must still find a
    changed byte, a missing file and a file nobody listed."""
    (gen,) = _seal_many(vault, make_local, generations=1, files=6)
    state = tmp_path / "local" / "scrub.sqlite"
    assert Scrubber(vault, state, clock=clock).run().ok
    lib = vault.library_path(SOURCE, gen)
    corrupt(lib / "dir1/file-00001.bin", offset=0)
    _delete(lib / "dir2/file-00002.bin")
    (lib / "stray.bin").write_bytes(b"x")
    clock.advance(days=31)
    report = Scrubber(vault, state, clock=clock).run()
    assert {(f.relpath, f.status) for f in report.findings} == {
        ("dir1/file-00001.bin", VerdictStatus.MISMATCH),
        ("dir2/file-00002.bin", VerdictStatus.MISSING),
        ("stray.bin", VerdictStatus.MISMATCH),
    }
    assert report.files_checked == 6


def test_a_spoiled_row_of_the_state_file_is_not_reported_as_damage(
    vault: FileVault, tmp_path: Path, clock: Clock, make_local: Callable[[str, bytes], Path]
) -> None:
    """The state file is an unsigned copy on a local disk. A file that does not match its row is
    compared with the signed manifest before anything is reported: a good file must never go to the
    repair ladder because a local row rotted, and the row is written again from the vault."""
    import sqlite3

    (gen,) = _seal_many(vault, make_local, generations=1, files=3)
    state = tmp_path / "local" / "scrub.sqlite"
    assert Scrubber(vault, state, clock=clock).run(max_files=0).files_checked == 0  # the inventory only
    key = f"{SOURCE}/{gen}/dir1/file-00001.bin"
    with sqlite3.connect(state) as db:
        (entry,) = db.execute("SELECT entry FROM inventory WHERE key = ?", (key,)).fetchone()
        good = str(entry)
        digit = "0" if '"sha256":"1' in good else "1"
        bad = good.replace('"sha256":"' + good.split('"sha256":"')[1][0], '"sha256":"' + digit, 1)
        assert bad != good
        db.execute("UPDATE inventory SET entry = ? WHERE key = ?", (bad, key))
        db.execute(
            "UPDATE inventory SET entry = '{' WHERE key = ?",
            (key.replace("dir1/file-00001", "dir2/file-00002"),),
        )
    report = Scrubber(vault, state, clock=clock).run()
    assert report.findings == ()
    assert (report.files_checked, report.complete) == (2, False)  # the unreadable row: next run
    after = Scrubber(vault, state, clock=clock).run()
    assert (after.files_checked, after.ok, after.complete) == (1, True, True)
    with sqlite3.connect(state) as db:
        assert db.execute("SELECT entry FROM inventory WHERE key = ?", (key,)).fetchone() == (good,)
    # Real damage is still damage when the row is right.
    corrupt(vault.library_path(SOURCE, gen) / "dir1/file-00001.bin", offset=0)
    clock.advance(days=31)
    assert [f.relpath for f in Scrubber(vault, state, clock=clock).run().findings] == ["dir1/file-00001.bin"]


def test_a_shutdown_ends_the_inventory(
    vault: FileVault,
    tmp_path: Path,
    clock: Clock,
    make_local: Callable[[str, bytes], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a start every manifest is read and checked again (minutes over SMB): a daemon that is
    stopping does not read the rest, and forgets nothing because of what it did not read."""
    _seal_many(vault, make_local, generations=3, files=2)
    state = tmp_path / "local" / "scrub.sqlite"
    assert Scrubber(vault, state, clock=clock).run().files_checked == 6
    clock.advance(days=31)  # every manifest is due for its check again
    reads = _count_manifest_reads(vault, monkeypatch)
    stopping = Scrubber(vault, state, clock=clock, should_stop=lambda: len(reads) >= 1)
    report = stopping.run()
    assert len(reads) == 1
    assert (report.files_checked, report.complete, report.findings) == (0, False, ())
    after = Scrubber(vault, state, clock=clock).run()  # nothing was forgotten: all six are checked once
    assert (after.files_checked, after.ok, after.complete) == (6, True, True)


def test_a_pruned_generation_leaves_nothing_in_the_state_file(
    vault: FileVault, tmp_path: Path, clock: Clock, make_local: Callable[[str, bytes], Path]
) -> None:
    import sqlite3

    ids = _seal_many(vault, make_local, generations=2, files=3)
    state = tmp_path / "local" / "scrub.sqlite"
    scrubber = Scrubber(vault, state, clock=clock)
    assert scrubber.run().files_checked == 6
    vault.library_path(SOURCE, ids[0]).rename(vault.root.parent / "pruned-elsewhere")
    assert scrubber.run().ok
    with sqlite3.connect(state) as db:
        for table, column in (("files", "key"), ("inventory", "key"), ("inventories", "gen")):
            left = [str(k) for (k,) in db.execute(f"SELECT {column} FROM {table}")]
            assert left, table
            assert all(k.startswith(f"{SOURCE}/{ids[1]}") for k in left), table


def test_a_missing_file_is_reported_although_the_manifest_no_longer_verifies(
    vault: FileVault, tmp_path: Path, clock: Clock, make_local: Callable[[str, bytes], Path]
) -> None:
    """A signature that broke without the documents' (mtime, size) changing is found by the next
    inventory; a file that went missing meanwhile is still reported in this run, against the entry
    written down when the signature held (review of 2026-12-02: it was dropped without a word)."""
    (gen,) = _seal_many(vault, make_local, generations=1, files=3)
    state = tmp_path / "local" / "scrub.sqlite"
    assert Scrubber(vault, state, clock=clock).run(max_files=0).complete is False
    lib = vault.library_path(SOURCE, gen)
    sig = lib / "MANIFEST.json.sig"
    stat = sig.stat()
    data = bytearray(sig.read_bytes())
    data[5] ^= 0x01
    os.chmod(sig, 0o644)
    sig.write_bytes(bytes(data))
    os.utime(sig, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    _delete(lib / "dir1/file-00001.bin")
    first = Scrubber(vault, state, clock=clock).run()
    assert [(f.relpath, f.status) for f in first.findings] == [("dir1/file-00001.bin", VerdictStatus.MISSING)]
    second = Scrubber(vault, state, clock=clock).run()
    assert [(f.relpath, f.status) for f in second.findings] == [(None, VerdictStatus.MISMATCH)]


# --- verification of 2026-12-03 -----------------------------------------------------------------------


def test_a_run_in_a_new_process_reads_no_manifest_of_the_vault(
    vault: FileVault,
    signer: Ed25519Signer,
    tmp_path: Path,
    clock: Clock,
    make_local: Callable[[str, bytes], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run asks the vault which generations are sealed. Asked with ``generations()``, a process that
    had no manifest in its cache read every manifest of the vault for that list alone and held an
    object for each of its files (measured at 1,001,800 files: 270 MB a run, 250 MB of it kept), with
    the inventory already in the state file. The manifests are counted where they are read."""
    _seal_many(vault, make_local, generations=3, files=4)
    state = tmp_path / "local" / "scrub.sqlite"
    assert Scrubber(vault, state, clock=clock).run(max_files=5).files_checked == 5
    read: list[str] = []
    real = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self.name == "MANIFEST.json":
            read.append(self.parent.name)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    later = FileVault(vault.root, signer, domains={SOURCE: "reference"}, clock=clock)  # nothing cached
    again = Scrubber(later, state, clock=clock).run()
    assert read == []
    assert (again.files_checked, again.ok, again.complete) == (7, True, True)


def test_a_staging_folder_that_cannot_be_read_does_not_stop_the_scrub(
    vault: FileVault, tmp_path: Path, clock: Clock, make_local: Callable[[str, bytes], Path]
) -> None:
    """The scrub is about sealed generations. The list it asked for also described every staging
    folder of the source, so a staging record that does not parse ended the whole run with the parse
    error, and nothing of the vault was checked for as long as it lay there."""
    (gen,) = _seal_many(vault, make_local, generations=1, files=3)
    staging = vault.stage(SOURCE, "2026-12-01")
    (staging / STAGING_RECORD).write_text("{")
    report = Scrubber(vault, tmp_path / "local" / "scrub.sqlite", clock=clock).run()
    assert (report.files_checked, report.ok, report.complete) == (3, True, True)
    corrupt(vault.library_path(SOURCE, gen) / "dir1/file-00001.bin", offset=0)
    clock.advance(days=31)
    again = Scrubber(vault, tmp_path / "local" / "scrub.sqlite", clock=clock).run()
    assert [f.relpath for f in again.findings] == ["dir1/file-00001.bin"]


def test_the_sealed_ids_are_the_generations_the_scrub_always_visited(
    vault: FileVault, tmp_path: Path, clock: Clock, make_local: Callable[[str, bytes], Path]
) -> None:
    """``sealed_ids`` must name exactly what the scrub took from ``generations()``: SEALED and
    DEGRADED ones, whatever state each folder is in. One left out would never be read again."""
    ids = _seal_many(vault, make_local, generations=5, files=2)
    pruned, healthy, marked, unsigned, torn = ids  # the newest is never pruned
    vault.mark_degraded(SOURCE, marked, "test", ["dir0/file-00000.bin"])
    sig = vault.library_path(SOURCE, unsigned) / SIGNATURE_NAME
    os.chmod(sig, 0o644)
    sig.write_bytes(b"not a signature")
    manifest = vault.library_path(SOURCE, torn) / MANIFEST_NAME
    os.chmod(manifest, 0o644)
    manifest.write_bytes(manifest.read_bytes()[:40])
    vault.prune(SOURCE, pruned)
    vault.stage(SOURCE, "2026-12-01")  # staged only
    signed_staging = vault.stage(SOURCE, "2026-12-02")  # a seal that signed and stopped before the move
    for name in (MANIFEST_NAME, SIGNATURE_NAME):
        (signed_staging / name).write_bytes((vault.library_path(SOURCE, healthy) / name).read_bytes())
    (vault.source_dir(SOURCE) / "2026-12-03").mkdir()  # a folder in the library without a manifest
    visited = [
        g.generation_id
        for g in vault.generations(SOURCE)
        if g.status in (GenerationStatus.SEALED, GenerationStatus.DEGRADED)
    ]
    assert visited == [healthy, marked, unsigned, torn]
    assert vault.sealed_ids(SOURCE) == visited
    assert vault.sealed_ids("no-such-source") == []
    # and the scrub says so of each: the two that do not verify are findings, the rest is read
    report = Scrubber(vault, tmp_path / "local" / "scrub.sqlite", clock=clock).run()
    assert sorted((f.generation_id, f.relpath, f.status) for f in report.findings) == [
        (unsigned, None, VerdictStatus.MISMATCH),
        (torn, None, VerdictStatus.MISMATCH),
    ]
    assert report.files_checked == 4


def test_a_scrub_run_by_hand_beside_the_daemon_is_waited_for(
    vault: FileVault,
    tmp_path: Path,
    clock: Clock,
    make_local: Callable[[str, bytes], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two runs may write the state file at a time (``wsp vault scrub`` beside the daemon's slice):
    each waits for the other's write. A run that asked for its write lock with a transaction open
    over the walk's read did not wait: SQLite refuses at once to turn a read lock into a write lock
    while another writer holds one, and the run ended with "database is locked"."""
    import sqlite3
    import threading

    import wsp_vault.scrub as scrub_module

    _seal_many(vault, make_local, generations=1, files=2)
    state = tmp_path / "local" / "scrub.sqlite"
    real = scrub_module._walk  # pyright: ignore[reportPrivateUsage]
    timers: list[threading.Timer] = []

    def walk(root: Path) -> list[str]:
        other = sqlite3.connect(state, isolation_level=None, check_same_thread=False)
        other.execute("BEGIN IMMEDIATE")  # the other run, in the middle of a write

        def done() -> None:
            other.execute("ROLLBACK")
            other.close()

        timers.append(threading.Timer(0.3, done))
        timers[-1].start()
        return list(real(root))

    monkeypatch.setattr(scrub_module, "_walk", walk)
    try:
        report = Scrubber(vault, state, clock=clock).run()
    finally:
        for timer in timers:
            timer.join()
    assert len(timers) == 1
    assert (report.files_checked, report.ok, report.complete) == (2, True, True)


def test_a_scrub_run_says_so_in_the_log(scrubber: Scrubber, seal: SealFn) -> None:
    """Verification of D2 (2026-12-03): the scrubber wrote no log line, and whether it had run after
    a deploy was read off the size of its state file. One line a run: files, bytes, how long."""
    import logging
    from typing import cast

    seen: list[logging.LogRecord] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record)

    logger = logging.getLogger("wsp.vault.scrub")
    handler, level = Keep(), logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        seal()
        report = scrubber.run()
        scrubber.run()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    assert [r.getMessage() for r in seen] == ["scrub run", "scrub run"]
    first, second = (cast(dict[str, object], r.__dict__["fields"]) for r in seen)
    assert (first["files"], first["bytes"]) == (report.files_checked, report.bytes_hashed)
    assert (first["files"], first["findings"], first["complete"], "aborted" in first) == (7, 0, True, False)
    assert isinstance(first["seconds"], float)
    assert first["seconds"] >= 0
    assert second["files"] == 0
