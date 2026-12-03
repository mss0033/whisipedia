"""Rolling scrub (PLAN §8.2): re-hash every sealed byte once per cycle, rate-limited and resumable.

Progress lives in a small SQLite file on **local** disk (never on the vault, ADR-0002). A run:

1. checks the signer is the vault's pinned key and asks the **mount canary** whether the share is
   answering; if not, the run stops at once and records nothing (vault-fetch audit #2);
2. takes the **inventory** of every sealed generation, incrementally (audit #11): a generation's
   manifest, parity sidecar and attestations are signature-checked again only when their
   ``(mtime, size)`` changed, when they failed last time, or when the last check is older than the
   cycle (so bit rot in a manifest is still found within one cycle); its directory tree is walked for
   unexpected files when the generation directory changed or the last walk is older than
   ``walk_cycle`` (default one day; the walk was 82 s for 60k files over SMB, every hour);
3. re-hashes the files that are due (never verified, failed last time, or older than ``cycle``),
   oldest first, until the byte/file budget is spent or the owner starts using the library. State is
   committed after every file, so a killed run resumes where it stopped.

**Errors are classified.** A file that cannot be *read* (an I/O error that survives the per-chunk
retries of :func:`wsp_vault.atomic.readback`) is reported ``UNREADABLE``, never ``MISMATCH``, and
the canary is asked again: if the share is gone the slice stops without recording the file. Only
bytes that were read and differ (``MISMATCH``) or a file that is not there (``MISSING``) go to the
repair ladder, which ignores ``UNREADABLE`` findings.

Every file's MD5 is computed in the same read pass and kept with its result, so parity creation can
bind par2's recovery data to bytes the scrub verified (:meth:`Scrubber.verified_md5`, audit #7).

**Memory follows the largest generation, not the size of the vault.** The inventory (which files
each generation holds, and what each must hash to) is kept in the state file, not in the process: a
run holds one generation's manifest at a time while it writes it down (about 0.7 KB a file of it;
the largest generation has 49,000 files today), afterwards one page of due files, and one
generation's entries again while files of it that do not match are confirmed. Until 2026-12-02 every
file of the vault was an object in the daemon for its whole life (an ``_Item`` with its key,
``Path`` and manifest entry, a set of known names, and per run a dict of the whole state file and a
sorted list): about 1.4 KB a file, 1.5 GB at 1,035,511 files. The orchestrator sat over its
``MemoryHigh`` with its swap full, the kernel throttled every thread of it, and a SIGTERM was
answered 81 s late and ended in SIGKILL. What is written down is a copy: a file that does not match
it is compared with the signed manifest, read again, before anything is reported
(:meth:`Scrubber._confirm`).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wsp_core.model import VerdictStatus
from wsp_core.ports import Ledger
from wsp_vault.atomic import DEFAULT_READ_RETRY, RetryPolicy, readback
from wsp_vault.attest import FORMATS as ATTESTATION_DOCS
from wsp_vault.attest import SIG_SUFFIX, read_attestation
from wsp_vault.canary import MountCanary, MountUnavailableError
from wsp_vault.cancel import Interrupted, never
from wsp_vault.manifest import DEGRADED_NAME, MANIFEST_NAME, SIGNATURE_NAME, ManifestEntry, ManifestError
from wsp_vault.paritymeta import SIDECAR_PATH, SIDECAR_SIG_PATH, is_parity_path, read_sidecar
from wsp_vault.ratelimit import RateLimiter
from wsp_vault.vault import FileVault, SignatureError

# In the ``wsp`` tree: the orchestrator's log shows it (wsp_orchestrator.jsonlog).
log = logging.getLogger("wsp.vault.scrub")

__all__ = [
    "Interrupted",
    "RateLimiter",
    "ScrubFinding",
    "ScrubProgress",
    "ScrubReport",
    "Scrubber",
    "scrub_progress",
]

DEFAULT_CYCLE = timedelta(days=30)
DEFAULT_WALK_CYCLE = timedelta(days=1)

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS files (
        key TEXT PRIMARY KEY,
        verified_at TEXT NOT NULL,
        ok INTEGER NOT NULL,
        detail TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS generations (
        key TEXT PRIMARY KEY,
        stamp TEXT NOT NULL,
        verified_at TEXT NOT NULL,
        ok INTEGER NOT NULL,
        walked_at TEXT,
        dir_mtime INTEGER
    )
    """,
    # The inventory, written down (see the module text). ``inventories``: one row for a generation
    # whose signed documents were read, with their stamp and what was found wrong with them.
    # ``inventory``: one row for a file of it, key ``<source>/<generation>/<path>``, with its manifest
    # (or parity sidecar) entry as JSON without the path. No column for the generation: neither id
    # holds a "/", so the files of ``s/g`` are exactly the keys from ``s/g/`` up to ``s/g0``.
    # ``known_extra``: the names a generation may hold besides those files (its signed documents).
    """
    CREATE TABLE IF NOT EXISTS inventories (
        gen TEXT PRIMARY KEY,
        stamp TEXT NOT NULL,
        findings TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS inventory (
        key TEXT PRIMARY KEY,
        entry TEXT NOT NULL
    ) WITHOUT ROWID
    """,
    """
    CREATE TABLE IF NOT EXISTS known_extra (
        gen TEXT NOT NULL,
        path TEXT NOT NULL,
        PRIMARY KEY (gen, path)
    ) WITHOUT ROWID
    """,
)
# Per run (the connection is the run's own). ``seen``: the generations whose files this run may
# check, with the bounds of their keys. ``due``: the files to check, in the order to check them.
_RUN_SCHEMA = (
    "PRAGMA temp_store = FILE",  # a million due files belong on disk, not in the daemon
    "CREATE TEMP TABLE seen (gen TEXT PRIMARY KEY, lo TEXT NOT NULL, hi TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TEMP TABLE due (ok INTEGER, at TEXT, key TEXT, PRIMARY KEY (ok, at, key)) WITHOUT ROWID",
)
_DUE_PAGE = 256  # due files read from the state file at a time
_SORTABLE = "%Y-%m-%dT%H:%M:%S.%f"  # of a UTC time: text order is time order
_FILE_COLUMNS = {"md5": "TEXT", "status": "TEXT"}  # added in place to older state files


@dataclass(frozen=True, slots=True)
class ScrubFinding:
    """A problem found by the scrubber. ``relpath`` is ``None`` for manifest/signature problems."""

    source_id: str
    generation_id: str
    relpath: str | None
    status: VerdictStatus
    detail: str

    @property
    def unreadable(self) -> bool:
        """Storage could not be read: no statement about the content (never repaired)."""
        return self.status is VerdictStatus.UNREADABLE


@dataclass(frozen=True, slots=True)
class ScrubReport:
    files_checked: int
    bytes_hashed: int
    findings: tuple[ScrubFinding, ...]
    complete: bool  # True when nothing due was left unchecked
    aborted: str | None = None  # why the run stopped early without results (mount unavailable)

    @property
    def ok(self) -> bool:
        return not self.findings and self.aborted is None


@dataclass(frozen=True, slots=True)
class GenerationCheck:
    """Result of :meth:`Scrubber.verify_generation`: a full, unscheduled check of one generation."""

    findings: tuple[ScrubFinding, ...]
    files: int
    bytes: int

    @property
    def ok(self) -> bool:
        return not self.findings


@dataclass(frozen=True, slots=True)
class _Item:
    key: str
    source_id: str
    generation_id: str
    path: Path
    entry: ManifestEntry


@dataclass(frozen=True, slots=True)
class _Inventory:
    """One generation, read from the vault. ``complete``: its documents were read and their
    signatures hold, so ``items`` and ``known`` say what it holds (False: only ``findings`` count)."""

    stamp: str
    items: tuple[_Item, ...]
    known: frozenset[str]
    findings: tuple[ScrubFinding, ...]
    complete: bool = False


def _bounds(gen: str) -> tuple[str, str]:
    """The keys of the files of generation ``gen`` (``<source>/<generation>``): from, up to."""
    return gen + "/", gen + "0"  # "0" is the character after "/"


def _entry_json(entry: ManifestEntry) -> str:
    obj = entry.to_json()
    del obj["path"]  # it is the end of the row's key
    return json.dumps(obj, separators=(",", ":"))


def _finding_json(f: ScrubFinding) -> list[object]:
    return [f.source_id, f.generation_id, f.relpath, str(f.status), f.detail]


def _finding_from(row: Sequence[object]) -> ScrubFinding:
    source_id, generation_id, relpath, status, detail = row
    return ScrubFinding(
        str(source_id),
        str(generation_id),
        None if relpath is None else str(relpath),
        VerdictStatus(str(status)),
        str(detail),
    )


class _Abort(Exception):  # noqa: N818 - control flow inside run()
    pass


def _iso(t: datetime) -> str:
    return t.isoformat()


class Scrubber:
    def __init__(
        self,
        vault: FileVault,
        state_path: Path,
        *,
        cycle: timedelta = DEFAULT_CYCLE,
        walk_cycle: timedelta = DEFAULT_WALK_CYCLE,
        bytes_per_sec: float | None = None,
        ledger: Ledger | None = None,
        should_pause: Callable[[], bool] | None = None,
        should_stop: Callable[[], bool] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        retry: RetryPolicy = DEFAULT_READ_RETRY,
        canary: Callable[[], None] | None = None,
    ) -> None:
        """``retry`` applies per chunk of every read; ``canary`` (default :class:`MountCanary` on
        the vault root) raises when the share is not answering."""
        if state_path.resolve().is_relative_to(vault.root.resolve()):
            raise ValueError("scrub state must live on local disk, not inside the vault (ADR-0002)")
        self._vault = vault
        self._state_path = state_path
        self._cycle = cycle
        self._walk_cycle = walk_cycle
        self._ledger = ledger
        self._should_pause = should_pause or never
        self._should_stop = should_stop or never
        self._clock = clock
        self._limiter = RateLimiter(
            bytes_per_sec,
            monotonic=monotonic,
            sleep=sleep,
            should_stop=self._should_stop,
            should_pause=self._should_pause,
        )
        self._retry = retry
        self._canary = canary or MountCanary(vault.root)
        # The signed entries of the one generation whose files are being confirmed (_confirm).
        # (generation, entries or None if its documents do not read or verify, they could not be read)
        self._signed: tuple[str, dict[str, ManifestEntry] | None, bool] | None = None

    # --- state -------------------------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self._state_path)
        for statement in _SCHEMA:
            db.execute(statement)
        have = {str(row[1]) for row in db.execute("PRAGMA table_info(files)")}
        for column, kind in _FILE_COLUMNS.items():
            if column not in have:
                db.execute(f"ALTER TABLE files ADD COLUMN {column} {kind}")
        db.commit()
        return db

    def _fresh_rows(self, keys: Sequence[str], now: datetime | None) -> list[tuple[str, str | None]]:
        if not self._state_path.exists():
            return []
        now = now or self._clock()
        out: list[tuple[str, str | None]] = []
        with closing(self._connect()) as db:
            for i in range(0, len(keys), 500):
                chunk = list(keys[i : i + 500])
                marks = ",".join("?" * len(chunk))
                for key, at, good, md5 in db.execute(
                    f"SELECT key, verified_at, ok, md5 FROM files WHERE key IN ({marks})",  # noqa: S608 - placeholders
                    chunk,
                ):
                    if good and now - datetime.fromisoformat(at) < self._cycle:
                        out.append((str(key), None if md5 is None else str(md5)))
        return out

    def verified_ok(self, keys: Sequence[str], *, now: datetime | None = None) -> set[str]:
        """Keys (``<source>/<generation>/<path>``) that passed a check within the current cycle."""
        return {key for key, _ in self._fresh_rows(keys, now)}

    def verified_md5(self, keys: Sequence[str], *, now: datetime | None = None) -> dict[str, str]:
        """``key -> md5`` of the bytes that passed a check within the cycle (rows from before MD5s
        were recorded are left out: their bytes must be read again before parity may encode them)."""
        return {key: md5 for key, md5 in self._fresh_rows(keys, now) if md5}

    # --- running -----------------------------------------------------------------------------------

    def run(self, *, max_bytes: int | None = None, max_files: int | None = None) -> ScrubReport:
        """One scrub run, and one line of the log for it: the ledger had the only word of a run, and
        the daemon's log none, so whether the scrub ran at all after a deploy was read off the state
        file's size (verification of D2, 2026-12-03)."""
        started = time.monotonic()
        report = self._run(max_bytes=max_bytes, max_files=max_files)
        fields: dict[str, object] = {
            "files": report.files_checked,
            "bytes": report.bytes_hashed,
            "findings": len(report.findings),
            "complete": report.complete,
            "seconds": round(time.monotonic() - started, 1),
        }
        if report.aborted is not None:
            fields["aborted"] = report.aborted
        log.info("scrub run", extra={"fields": fields})
        return report

    def _run(self, *, max_bytes: int | None, max_files: int | None) -> ScrubReport:
        self._limiter.reset()
        try:
            self._canary()
            self._vault.check_signer()  # KeyPinError propagates: a wrong key must stop the Warden loudly
        except MountUnavailableError as exc:
            return self._aborted(str(exc))
        except OSError as exc:
            return self._aborted(f"cannot read the vault's keys: {exc}")
        now = self._clock()
        findings: list[ScrubFinding] = []
        checked = hashed = 0
        complete = True
        try:
            with closing(self._connect()) as db:
                for statement in _RUN_SCHEMA:
                    db.execute(statement)
                try:
                    inventory_failed, stopped = self._inventory_all(db, now, findings)
                except _Abort as exc:
                    return self._aborted(str(exc))
                if stopped:  # shutdown in the middle of the inventory: nothing is due, nothing forgotten
                    complete = False
                else:
                    if not inventory_failed:  # never forget history because a generation could not be read
                        self._forget_gone(db)
                    self._queue_due(db, now)
                for item in self._due(db):
                    over_budget = (max_files is not None and checked >= max_files) or (
                        max_bytes is not None and hashed >= max_bytes
                    )
                    if over_budget or self._should_stop() or self._should_pause():
                        complete = False
                        break
                    if item is None:  # what is written down of it cannot be read: next run, from the vault
                        complete = False
                        continue
                    try:
                        result = self._check(item.source_id, item.generation_id, item.path, item.entry)
                        if result[0] is not None and not result[0].unreadable:
                            result = self._confirm(db, item, result)
                    except Interrupted:  # shutdown or busy: the file stays due, nothing is recorded for it
                        complete = False
                        break
                    if result is None:
                        complete = False
                        continue
                    finding, nbytes, md5 = result
                    if finding is not None and finding.unreadable:
                        try:
                            self._canary()
                        except MountUnavailableError as exc:  # the share went away: not this file's fault
                            report = ScrubReport(checked, hashed, tuple(findings), False, f"mid-run: {exc}")
                            self._log_report(report)
                            return report
                    checked += 1
                    hashed += nbytes
                    db.execute(
                        "INSERT OR REPLACE INTO files (key, verified_at, ok, detail, md5, status) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            item.key,
                            _iso(self._clock()),
                            finding is None,
                            finding.detail if finding else "",
                            md5,
                            str(finding.status) if finding else str(VerdictStatus.OK),
                        ),
                    )
                    db.commit()
                    if finding is not None:
                        findings.append(finding)
        finally:
            self._signed = None  # one generation's manifest, held only while its files are confirmed
        report = ScrubReport(checked, hashed, tuple(findings), complete)
        self._log_report(report)
        return report

    def _aborted(self, why: str) -> ScrubReport:
        report = ScrubReport(0, 0, (), False, why)
        if self._ledger is not None:
            with suppress(OSError):  # the ledger lives on the same share
                self._ledger.append("scrub.aborted", "vault", {"reason": why})
        return report

    def verify_generation(self, source_id: str, generation_id: str) -> GenerationCheck:
        """Check one generation fully, now, without touching the schedule: fresh signature checks of
        the manifest, parity sidecar and attestations, a walk for unexpected files, every byte."""
        inv = self._inventory_one(source_id, generation_id, verify=True, walk=True)
        findings = list(inv.findings)
        files = nbytes = 0
        for item in inv.items:
            finding, n, _ = self._check(item.source_id, item.generation_id, item.path, item.entry)
            files += 1
            nbytes += n
            if finding is not None:
                findings.append(finding)
        return GenerationCheck(tuple(findings), files, nbytes)

    def scrub_generation(self, source_id: str, generation_id: str) -> list[ScrubFinding]:
        """Check one generation fully, now, without touching the schedule (see :meth:`verify_generation`)."""
        return list(self.verify_generation(source_id, generation_id).findings)

    # --- inventory -----------------------------------------------------------------------------------

    def _inventory_all(
        self, db: sqlite3.Connection, now: datetime, findings: list[ScrubFinding]
    ) -> tuple[bool, bool]:
        """Bring what the state file says of every sealed generation up to date, name in ``seen``
        the generations whose files this run may check, and fill ``findings``. Returns (some
        generation could not be read, the daemon is stopping and the inventory was left unfinished).
        """
        failed = False
        try:
            sources = self._vault.sources()
        except OSError as exc:
            raise _Abort(f"cannot list the vault: {exc}") from exc
        for source_id in sources:
            try:
                # The ids only: generations() reads every manifest of the source again and holds an
                # object for each of its files, in every run (270 MB at a million files), and fails
                # for the whole source on a staging record that does not parse.
                gens = self._vault.sealed_ids(source_id)
            except OSError as exc:
                failed = True
                findings.append(ScrubFinding(source_id, "*", None, VerdictStatus.UNREADABLE, str(exc)))
                self._recheck_canary()
                continue
            for gen in gens:
                # Asked before every generation: after a start every manifest of the vault is read
                # and checked again, which is minutes over SMB, and a shutdown must not wait for it.
                if self._should_stop():
                    db.commit()
                    return failed, True
                found = self._scheduled_inventory(db, now, source_id, gen)
                failed = failed or any(f.unreadable and f.relpath is None for f in found)
                findings.extend(found)
        db.commit()
        return failed, False

    def _recheck_canary(self) -> None:
        try:
            self._canary()
        except MountUnavailableError as exc:
            raise _Abort(f"mid-inventory: {exc}") from exc

    def _scheduled_inventory(
        self, db: sqlite3.Connection, now: datetime, source_id: str, generation_id: str
    ) -> tuple[ScrubFinding, ...]:
        """One generation: its findings. Its files are checked in this run when it ends up in ``seen``:
        its documents were read now, or were read before and have not changed since."""
        key = f"{source_id}/{generation_id}"
        lib = self._vault.library_path(source_id, generation_id)
        try:
            stamp, dir_mtime = self._stamp(lib)
        except OSError as exc:
            self._recheck_canary()
            return (self._unreadable(source_id, generation_id, exc),)
        row = db.execute(
            "SELECT stamp, verified_at, ok, walked_at, dir_mtime FROM generations WHERE key = ?", (key,)
        ).fetchone()
        cached = self._written_down(db, key, stamp)
        verify = (
            row is None
            or row[0] != stamp
            or not row[2]
            or now - datetime.fromisoformat(str(row[1])) >= self._cycle
            or cached is None
        )
        walk = (
            row is None
            or row[3] is None
            or row[4] != dir_mtime
            or now - datetime.fromisoformat(str(row[3])) >= self._walk_cycle
        )
        if verify:
            inv = self._inventory_one(source_id, generation_id, verify=True, walk=False, stamp=stamp)
            if inv.complete:
                self._write_down(db, key, inv)
            elif not any(f.unreadable for f in inv.findings):
                self._drop(db, key)  # a signature does not hold: nothing written down of it stands
            seen, found = inv.complete, inv.findings
            del inv  # the generation's manifest: not held while the next one is read
        else:
            assert cached is not None
            seen, found = True, cached
        if seen:
            db.execute("INSERT OR REPLACE INTO temp.seen VALUES (?, ?, ?)", (key, *_bounds(key)))
            # Ended here: a transaction left open keeps the read lock of the walk's SELECT, and a
            # write that starts from a read lock does not wait for another writer (a scrub run by
            # hand beside the daemon's): it fails at once with "database is locked".
            db.commit()
            if walk:
                found = self._walked(db, source_id, generation_id, found)
        unreadable = any(f.unreadable for f in found)
        if unreadable:
            self._recheck_canary()
            return found  # nothing recorded: the next run tries again
        structural_ok = not any(f.relpath is None or f.detail != "unexpected file" for f in found)
        clean_walk = not any(f.detail == "unexpected file" for f in found)
        verified_at = _iso(now) if verify else str(row[1]) if row is not None else _iso(now)
        walked_at = _iso(now) if walk and clean_walk else (row[3] if row is not None else None)
        db.execute(
            "INSERT OR REPLACE INTO generations VALUES (?, ?, ?, ?, ?, ?)",
            (key, stamp, verified_at, structural_ok, walked_at, dir_mtime if clean_walk else None),
        )
        db.commit()
        return found

    # --- the inventory in the state file -------------------------------------------------------------

    @staticmethod
    def _written_down(db: sqlite3.Connection, gen: str, stamp: str) -> tuple[ScrubFinding, ...] | None:
        """The findings kept with the inventory of ``gen`` if it was written down from documents with
        this ``stamp``; None if there is none, it is of other documents, or it cannot be read."""
        row = db.execute("SELECT stamp, findings FROM inventories WHERE gen = ?", (gen,)).fetchone()
        if row is None or not stamp or row[0] != stamp:
            return None
        try:
            return tuple(_finding_from(f) for f in json.loads(str(row[1])))
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _write_down(db: sqlite3.Connection, gen: str, inv: _Inventory) -> None:
        """Replace what the state file says ``gen`` holds, in one transaction."""
        lo, hi = _bounds(gen)
        db.execute("DELETE FROM inventory WHERE key >= ? AND key < ?", (lo, hi))
        db.executemany(
            "INSERT OR REPLACE INTO inventory (key, entry) VALUES (?, ?)",
            ((i.key, _entry_json(i.entry)) for i in inv.items),
        )
        db.execute("DELETE FROM known_extra WHERE gen = ?", (gen,))
        files = {i.entry.path for i in inv.items}
        db.executemany(
            "INSERT OR REPLACE INTO known_extra (gen, path) VALUES (?, ?)",
            ((gen, name) for name in inv.known if name not in files),
        )
        db.execute(
            "INSERT OR REPLACE INTO inventories (gen, stamp, findings) VALUES (?, ?, ?)",
            (gen, inv.stamp, json.dumps([_finding_json(f) for f in inv.findings])),
        )
        db.commit()

    @staticmethod
    def _drop(db: sqlite3.Connection, gen: str) -> None:
        lo, hi = _bounds(gen)
        db.execute("DELETE FROM inventory WHERE key >= ? AND key < ?", (lo, hi))
        db.execute("DELETE FROM known_extra WHERE gen = ?", (gen,))
        db.execute("DELETE FROM inventories WHERE gen = ?", (gen,))
        db.commit()

    @staticmethod
    def _distrust(db: sqlite3.Connection, gen: str) -> None:
        """What is written down of ``gen`` is not what its documents say: the next run reads them
        again. The row stays, so a generation that leaves the vault is still forgotten."""
        db.execute("UPDATE inventories SET stamp = '' WHERE gen = ?", (gen,))
        db.commit()

    @staticmethod
    def _forget_gone(db: sqlite3.Connection) -> None:
        """Forget the generations this run did not see (pruned, or a signature no longer holds), then
        the history of every file that is in no inventory. Only after an inventory that read
        everything: a generation that could not be read is not a generation that is gone."""
        gone = [
            str(gen)
            for (gen,) in db.execute(
                "SELECT gen FROM inventories WHERE gen NOT IN (SELECT gen FROM temp.seen)"
            )
        ]
        for gen in gone:
            Scrubber._drop(db, gen)
        db.execute("DELETE FROM files WHERE NOT EXISTS (SELECT 1 FROM inventory i WHERE i.key = files.key)")
        db.commit()

    def _queue_due(self, db: sqlite3.Connection, now: datetime) -> None:
        """Fill ``due``: the files of the generations seen that were never checked, failed their last
        check, or were checked a cycle ago or longer; failed and never checked first, then oldest
        first. Read and written a row at a time: the list is on disk, never in the process."""
        rows = db.execute(
            "SELECT i.key, f.verified_at, f.ok FROM temp.seen s "
            "CROSS JOIN inventory i ON i.key >= s.lo AND i.key < s.hi "
            "LEFT JOIN files f ON f.key = i.key"
        )

        def due() -> Iterator[tuple[int, str, str]]:
            for key, at, ok in rows:
                if at is None:
                    yield 0, "", str(key)
                    continue
                when = datetime.fromisoformat(str(at))
                if not ok or now - when >= self._cycle:
                    yield int(bool(ok)), when.astimezone(UTC).strftime(_SORTABLE), str(key)

        db.executemany("INSERT OR IGNORE INTO temp.due (ok, at, key) VALUES (?, ?, ?)", due())
        db.commit()

    def _due(self, db: sqlite3.Connection) -> Iterator[_Item | None]:
        """The due files in order, a page at a time (None: a file whose row cannot be read; what is
        written down of its generation is then read from the vault again by the next run)."""
        last: tuple[int, str, str] = (-1, "", "")
        while True:
            page = db.execute(
                "SELECT d.ok, d.at, d.key, i.entry FROM temp.due d JOIN inventory i ON i.key = d.key "
                "WHERE (d.ok, d.at, d.key) > (?, ?, ?) ORDER BY d.ok, d.at, d.key LIMIT ?",
                (*last, _DUE_PAGE),
            ).fetchall()
            if not page:
                return
            for ok, at, key, entry in page:
                last = (int(ok), str(at), str(key))
                item = self._item(str(key), str(entry))
                if item is None:
                    self._distrust(db, "/".join(str(key).split("/", 2)[:2]))
                yield item

    def _item(self, key: str, entry: str) -> _Item | None:
        try:
            source_id, generation_id, path = key.split("/", 2)
            obj = json.loads(entry)
            obj["path"] = path
            parsed = ManifestEntry.from_json(obj)
        except (ValueError, TypeError, KeyError, ManifestError):
            return None
        lib = self._vault.library_path(source_id, generation_id)
        return _Item(key, source_id, generation_id, lib / path, parsed)

    def _confirm(
        self, db: sqlite3.Connection, item: _Item, result: tuple[ScrubFinding | None, int, str | None]
    ) -> tuple[ScrubFinding | None, int, str | None] | None:
        """A file does not match the entry written down for it. Before that is reported (and repaired),
        the entry is compared with the signed manifest, read and checked again now: the state file is a
        copy on a local disk and nobody signs it. The same entry: the finding stands. Another entry:
        the file is checked against the signed one, and the copy is read again by the next run. No
        entry for it, or documents that cannot be read now: None, nothing is said of the file in this
        run. Documents whose signature no longer holds: there is nothing better to compare with than
        the entry written down when it did hold, so the finding stands (as it did when that entry was
        an object in the process), and the next inventory reads the documents and reports them."""
        gen = f"{item.source_id}/{item.generation_id}"
        if self._signed is None or self._signed[0] != gen:
            inv = self._inventory_one(item.source_id, item.generation_id, verify=True, walk=False)
            entries = {i.key: i.entry for i in inv.items} if inv.complete else None
            self._signed = (gen, entries, any(f.unreadable for f in inv.findings))
        _, entries, unreadable = self._signed
        if entries is None:
            self._distrust(db, gen)
            return None if unreadable else result
        signed = entries.get(item.key)
        if signed == item.entry:
            return result
        self._distrust(db, gen)
        if signed is None:
            return None
        return self._check(item.source_id, item.generation_id, item.path, signed)

    @staticmethod
    def _stamp(lib: Path) -> tuple[str, int]:
        """``(mtime, size)`` of every signed document of a generation, and the directory's mtime."""
        parts: list[str] = []
        names = [
            MANIFEST_NAME,
            SIGNATURE_NAME,
            SIDECAR_PATH,
            SIDECAR_SIG_PATH,
            *(n for d in ATTESTATION_DOCS for n in (d, d + SIG_SUFFIX)),
        ]
        for name in names:
            try:
                st = os.stat(lib / name)
            except FileNotFoundError:
                parts.append("-")
            else:
                parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        return "|".join(parts), os.stat(lib).st_mtime_ns

    def _unreadable(self, source_id: str, generation_id: str, exc: OSError) -> ScrubFinding:
        return ScrubFinding(source_id, generation_id, None, VerdictStatus.UNREADABLE, f"unreadable: {exc}")

    def _inventory_one(
        self, source_id: str, generation_id: str, *, verify: bool, walk: bool, stamp: str = ""
    ) -> _Inventory:
        lib = self._vault.library_path(source_id, generation_id)
        try:
            manifest = self._vault.manifest(source_id, generation_id, fresh=verify)
        except SignatureError as exc:
            return _Inventory(
                stamp,
                (),
                frozenset(),
                (ScrubFinding(source_id, generation_id, None, VerdictStatus.MISMATCH, str(exc)),),
            )
        except OSError as exc:
            return _Inventory(stamp, (), frozenset(), (self._unreadable(source_id, generation_id, exc),))
        known = {e.path for e in manifest.entries} | {MANIFEST_NAME, SIGNATURE_NAME, DEGRADED_NAME}
        findings: list[ScrubFinding] = []
        entries = list(manifest.entries)
        try:
            try:
                sidecar = read_sidecar(self._vault, source_id, generation_id)
            except SignatureError as exc:  # parity is derived: report once, do not list each file
                findings.append(
                    ScrubFinding(source_id, generation_id, SIDECAR_PATH, VerdictStatus.MISMATCH, str(exc))
                )
                sidecar = None
                known |= {"parity"}  # every parity file is covered by the one finding
            if sidecar is not None:
                known |= sidecar.paths
                entries += sidecar.entries
            for name in ATTESTATION_DOCS:
                if (lib / name).exists() or (lib / (name + SIG_SUFFIX)).exists():
                    known |= {name, name + SIG_SUFFIX}
                    try:
                        read_attestation(self._vault, source_id, generation_id, name)
                    except SignatureError as exc:  # reported, never re-signed (ADR-0009)
                        findings.append(
                            ScrubFinding(source_id, generation_id, name, VerdictStatus.MISMATCH, str(exc))
                        )
        except OSError as exc:
            return _Inventory(stamp, (), frozenset(), (self._unreadable(source_id, generation_id, exc),))
        items = tuple(
            _Item(f"{source_id}/{generation_id}/{e.path}", source_id, generation_id, lib / e.path, e)
            for e in entries
        )
        inv = _Inventory(stamp, items, frozenset(known), tuple(findings), complete=True)
        if not walk:
            return inv
        return _Inventory(
            stamp,
            items,
            inv.known,
            self._walk_findings(source_id, generation_id, inv.known, inv.findings),
            True,
        )

    def _walked(
        self, db: sqlite3.Connection, source_id: str, generation_id: str, found: tuple[ScrubFinding, ...]
    ) -> tuple[ScrubFinding, ...]:
        """``found`` after a walk of the generation's directory against the names written down for it
        (one generation's names are in the process for as long as its walk takes)."""
        gen = f"{source_id}/{generation_id}"
        lo, hi = _bounds(gen)
        known = {
            str(key)[len(lo) :]
            for (key,) in db.execute("SELECT key FROM inventory WHERE key >= ? AND key < ?", (lo, hi))
        }
        known.update(str(p) for (p,) in db.execute("SELECT path FROM known_extra WHERE gen = ?", (gen,)))
        return self._walk_findings(source_id, generation_id, known, found)

    def _walk_findings(
        self,
        source_id: str,
        generation_id: str,
        known: frozenset[str] | set[str],
        found: tuple[ScrubFinding, ...],
    ) -> tuple[ScrubFinding, ...]:
        lib = self._vault.library_path(source_id, generation_id)
        try:
            on_disk = sorted(_walk(lib))
        except OSError as exc:
            return (*found, self._unreadable(source_id, generation_id, exc))
        parity_covered = "parity" in known
        stray = [
            ScrubFinding(source_id, generation_id, rel, VerdictStatus.MISMATCH, "unexpected file")
            for rel in on_disk
            if rel not in known and not (parity_covered and is_parity_path(rel))
        ]
        base = tuple(f for f in found if f.detail != "unexpected file")
        return (*base, *stray)

    # --- one file --------------------------------------------------------------------------------------

    def check(
        self, source_id: str, generation_id: str, path: Path, entry: ManifestEntry
    ) -> tuple[ScrubFinding | None, int]:
        """Verify one file against its manifest entry. Returns the finding (if any) and bytes hashed."""
        finding, nbytes, _ = self._check(source_id, generation_id, path, entry)
        return finding, nbytes

    def _check(
        self, source_id: str, generation_id: str, path: Path, entry: ManifestEntry
    ) -> tuple[ScrubFinding | None, int, str | None]:
        def bad(status: VerdictStatus, detail: str) -> ScrubFinding:
            return ScrubFinding(source_id, generation_id, entry.path, status, detail)

        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return bad(VerdictStatus.MISSING, "file missing"), 0, None
        except OSError as exc:
            return bad(VerdictStatus.UNREADABLE, f"unreadable: {exc}"), 0, None
        if size != entry.size:
            return bad(VerdictStatus.MISMATCH, f"size {size} != manifest {entry.size}"), 0, None
        try:
            got = readback(path, extra=("md5",), on_chunk=self._limiter.consume, retry=self._retry)
        except FileNotFoundError:
            return bad(VerdictStatus.MISSING, "file missing"), 0, None
        except OSError as exc:
            return bad(VerdictStatus.UNREADABLE, f"unreadable: {exc}"), 0, None
        if got != entry.digests:
            return (
                bad(VerdictStatus.MISMATCH, f"sha256 {got.sha256} != manifest {entry.sha256}"),
                got.size,
                None,
            )
        return None, got.size, got.extra.get("md5")

    def _log_report(self, report: ScrubReport) -> None:
        if self._ledger is None:
            return
        for f in report.findings:
            subject = f"{f.source_id}/{f.generation_id}"
            self._ledger.append(
                "scrub.finding", subject, {"path": f.relpath, "status": str(f.status), "detail": f.detail}
            )
        data: dict[str, object] = {
            "files": report.files_checked,
            "bytes": report.bytes_hashed,
            "findings": len(report.findings),
            "complete": report.complete,
        }
        if report.aborted is not None:
            data["aborted"] = report.aborted
        self._ledger.append("scrub.run", "vault", data)


def _walk(root: Path) -> Iterator[str]:
    for path in root.rglob("*"):
        if path.is_file() or path.is_symlink():
            yield path.relative_to(root).as_posix()


@dataclass(frozen=True, slots=True)
class ScrubProgress:
    """Where the rolling scrub stands, from its local state file (no vault access)."""

    files_known: int  # files seen by the last run
    verified_in_cycle: int  # passed a check within the cycle
    failing: int  # failed their last check (damaged, missing or unreadable)
    oldest_check: datetime | None

    @property
    def fraction(self) -> float:
        return self.verified_in_cycle / self.files_known if self.files_known else 0.0


def scrub_progress(
    state_path: Path, *, now: datetime, cycle: timedelta = DEFAULT_CYCLE
) -> ScrubProgress | None:
    """Read-only summary of ``scrub.sqlite``; ``None`` if the scrubber never ran."""
    if not state_path.is_file():
        return None
    db = sqlite3.connect(f"file:{state_path}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT verified_at, ok FROM files").fetchall()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    stamps = [datetime.fromisoformat(str(at)) for at, _ in rows]
    fresh = sum(1 for (_, ok), at in zip(rows, stamps, strict=True) if ok and now - at < cycle)
    failing = sum(1 for _, ok in rows if not ok)
    return ScrubProgress(len(rows), fresh, failing, min(stamps, default=None))
