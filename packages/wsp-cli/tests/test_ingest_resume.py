"""A resumed ``wsp ingest`` slice costs what its new files cost (2026-12-02).

text-creation-partnership ``2026-11-10.a`` (48,915 files, 5.1 hours of adoption in all) took 171
one-hour slices, 134 of which adopted nothing: every slice asked the share about every planned file
by name, two to five calls each, before its first new file. These tests count the calls made by name
(``stat``, ``lstat``, ``open``) per file and hold the integrity rules the per-file calls stood for.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import unicodedata
from collections import Counter
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from test_doccollections import OBJECTS, spec

from wsp_cli.ingest import FileState, Ingestor, IngestReport, VersionStatus
from wsp_core.model import Checksum
from wsp_vault.hashing import hash_bytes
from wsp_vault.ledger import JsonlLedger
from wsp_vault.manifest import STAGING_RECORD, ManifestEntry
from wsp_vault.signing import Ed25519Signer
from wsp_vault.vault import ADOPTING_SUFFIX, FileVault

SID = "test-pubs"
VERSION = "2026-12-02"
SUFFIXES = (ADOPTING_SUFFIX, ".aria2")


@pytest.fixture
def vault(tmp_path: Path) -> FileVault:
    signer = Ed25519Signer.generate()
    root = tmp_path / "vault"
    return FileVault(root, signer, domains={SID: "preparedness"}, ledger=JsonlLedger(root / "ledger", signer))


def body(i: int) -> bytes:
    return f"document {i}\n".encode()


def download(vault: FileVault, count: int) -> list[str]:
    """``count`` tiny files in ``_incoming`` and the plan that names them, as a fetch leaves them."""
    folder = vault.root / "_incoming" / SID / VERSION
    folder.mkdir(parents=True)
    names = [f"doc-{i:05d}.txt" for i in range(count)]
    targets: list[dict[str, Any]] = []
    for i, name in enumerate(names):
        data = body(i)
        (folder / name).write_bytes(data)
        targets.append(
            {
                "source_id": SID,
                "version": VERSION,
                "name": name,
                "uris": [],
                "lane": "collections",
                "checksum": ["sha-256", hashlib.sha256(data).hexdigest()],
                "size": len(data),
                "meta": {},
            }
        )
    plans = vault.root / "_incoming" / "_plans" / "targets.d"
    plans.mkdir(parents=True)
    (plans / f"{SID}-{VERSION}.json").write_text(json.dumps(targets), encoding="utf-8")
    return names


def staging(vault: FileVault) -> Path:
    return vault.staging_path(SID, VERSION)


def recorded(vault: FileVault) -> set[str]:
    """The names the staging record holds (what earlier slices adopted)."""
    path = staging(vault) / STAGING_RECORD
    if not path.exists():
        return set()
    return {rel.removeprefix("upstream/") for rel in json.loads(path.read_bytes())}


def adopted_by_earlier_slices(vault: FileVault, names: list[str], start: int, stop: int) -> None:
    """Files ``start`` to ``stop`` as the slices of many hours leave them, without the hours: each
    moved from ``_incoming`` to its name in staging, and its entry (the vault's own type, the plan's
    checksum verified) in the staging record."""
    folder = vault.root / "_incoming" / SID / VERSION
    upstream = vault.stage(SID, VERSION) / "upstream"
    upstream.mkdir(exist_ok=True)
    path = staging(vault) / STAGING_RECORD
    record: dict[str, Any] = json.loads(path.read_bytes()) if path.exists() else {}
    for i in range(start, stop):
        rel = f"upstream/{names[i]}"
        os.rename(folder / names[i], upstream / names[i])
        digests = hash_bytes(body(i))
        entry = ManifestEntry.from_digests(rel, digests, upstream=[Checksum("sha256", digests.sha256)])
        record[rel] = entry.to_json()
    path.write_text(json.dumps(record), encoding="utf-8")


def run_slice(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch, files: int | None = None
) -> tuple[IngestReport, str]:
    """One ``wsp ingest --max-seconds`` run whose time runs out once ``files`` new files have been
    hashed (``None``: time enough for all)."""
    out = io.StringIO()
    ing = Ingestor(vault, [spec(OBJECTS)], out=out, max_seconds=3600)
    taken = [0]
    real = vault._adopt_file  # pyright: ignore[reportPrivateUsage]

    def adopt_file(*args: Any, **kw: Any) -> Any:
        result = real(*args, **kw)
        taken[0] += 1
        if files is not None and taken[0] >= files:
            ing.max_seconds = 0  # the hour is over
        return result

    with monkeypatch.context() as patch:
        patch.setattr(vault, "_adopt_file", adopt_file)
        report = ing.run(source_id=SID, version=VERSION)
    return report, out.getvalue()


@contextmanager
def calls_by_name(monkeypatch: pytest.MonkeyPatch) -> Generator[Counter[str]]:
    """Counts every ``stat``, ``lstat`` and ``open`` made for a path, by the document's name (the
    ``.adopting`` and ``.aria2`` names count for their document). On the share each is a round trip."""
    seen: Counter[str] = Counter()

    def counting(real: Any) -> Any:
        def call(path: Any, *args: Any, **kw: Any) -> Any:
            if isinstance(path, (str, Path)):
                name = os.path.basename(str(path))
                for suffix in SUFFIXES:
                    name = name.removesuffix(suffix)
                seen[name] += 1
            return real(path, *args, **kw)

        return call

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", counting(os.stat))
        patch.setattr(os, "lstat", counting(os.lstat))
        patch.setattr(os, "open", counting(os.open))
        patch.setattr(io, "open", counting(io.open))
        yield seen


def statuses(report: IngestReport) -> list[VersionStatus]:
    return [v.status for v in report.versions]


def test_a_resumed_slice_of_50_000_files_asks_the_share_only_about_its_new_files(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever earlier slices adopted, and whatever still waits in ``_incoming``, costs a resumed
    slice no call by name: 1,000 adopted or 49,000, a slice of 50 files makes the same calls."""
    from wsp_vault import vault as vault_mod

    def no_sync(path: Path) -> None:  # 5 ms each on this disk: the test's time
        del path

    monkeypatch.setattr(vault_mod, "fsync_dir", no_sync)
    names = download(vault, 50_000)
    everything = set(names)

    def counted_slice(files: int) -> tuple[int, int]:
        before = recorded(vault)
        with calls_by_name(monkeypatch) as seen:
            report, _ = run_slice(vault, monkeypatch, files)
        assert statuses(report) == [VersionStatus.YIELDED]
        new = recorded(vault) - before
        assert files <= len(new) <= files + 2  # adopt_many holds two files in hand
        asked = set(seen) & everything
        # Before: five calls for each adopted file (its incoming name twice, its staged name twice,
        # the .adopting name) and two for each file still waiting, in every slice.
        assert not asked & before, f"{len(asked & before)} adopted file(s) were asked for by name"
        assert asked <= new, f"{len(asked - new)} waiting file(s) were asked for by name"
        return len(new), sum(seen[name] for name in new)

    adopted_by_earlier_slices(vault, names, 0, 1_000)
    few_new, few_calls = counted_slice(50)
    so_far = len(recorded(vault))
    assert recorded(vault) == set(names[:so_far])  # in plan order
    adopted_by_earlier_slices(vault, names, so_far, 49_000)
    many_new, many_calls = counted_slice(50)
    # The same work per new file with 49,000 adopted as with 1,000: nothing grows with what is in.
    assert many_calls / many_new == few_calls / few_new
    assert recorded(vault) == set(names[: 49_000 + many_new])  # (the smaller tests go on to the seal)


def test_an_adopted_file_removed_from_staging_is_missed_without_asking_for_the_others(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing of the staging directory stands for the per-file check: the one file that is gone
    is asked for by name and is MISSING, the version is not complete, nothing is adopted or sealed."""
    names = download(vault, 40)
    report, _ = run_slice(vault, monkeypatch, 20)
    assert statuses(report) == [VersionStatus.YIELDED]
    adopted = recorded(vault)
    gone = sorted(adopted)[7]
    (staging(vault) / "upstream" / gone).unlink()
    with calls_by_name(monkeypatch) as seen:
        report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.INCOMPLETE
    assert [f.target.name for f in vp.files if f.state is FileState.MISSING] == [gone]
    assert vp.count(FileState.STAGED) == len(adopted) - 1  # not counted as adopted
    assert recorded(vault) == adopted  # and nothing new went in beside the hole
    assert not (vault.library_path(SID, VERSION) / "MANIFEST.json").exists()
    assert seen[gone] >= 1  # "missing" is the share's answer for that name, not a listing's
    # Before: every adopted file was asked for by name to find the one that is gone.
    assert not (set(seen) & adopted) - {gone}
    # Put back (the same verified bytes), the version goes on and is sealed whole.
    (staging(vault) / "upstream" / gone).write_bytes(body(names.index(gone)))
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]


def test_an_adopted_file_removed_after_the_listing_is_refused_by_the_seal(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file taken as adopted from the record and the listing, and gone a moment later: the seal
    compares the record with what is in staging and signs nothing."""
    download(vault, 12)
    report, _ = run_slice(vault, monkeypatch, 6)
    assert statuses(report) == [VersionStatus.YIELDED]
    gone = sorted(recorded(vault))[2]
    real = vault.adopt_many

    def adopt_many(*args: Any, **kw: Any) -> int:
        (staging(vault) / "upstream" / gone).unlink()  # after the plan listed it, before the seal
        return real(*args, **kw)

    monkeypatch.setattr(vault, "adopt_many", adopt_many)
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.FAILED
    # Before: adopt_many was handed the file and failed on it (FileNotFoundError). It is not handed
    # over now, so it is the seal's own comparison that must refuse, and does.
    assert "staging does not match ingest record" in vp.reason
    assert f"missing=['upstream/{gone}']" in vp.reason
    assert not (vault.library_path(SID, VERSION) / "MANIFEST.json").exists()


def test_a_file_published_but_not_recorded_before_a_kill_is_hashed_again_and_only_that_one(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run killed between a file's rename into staging and the next write of the staging record,
    and one killed while hashing (``.adopting``): neither file is in the record, so neither is taken
    as adopted; both are read again and recorded. The recorded files are not asked for."""
    from wsp_vault import vault as vault_mod
    from wsp_vault.atomic import readback as real_readback

    download(vault, 30)
    report, _ = run_slice(vault, monkeypatch, 20)
    assert statuses(report) == [VersionStatus.YIELDED]
    unrecorded, half, *_ = sorted(recorded(vault))
    path = staging(vault) / STAGING_RECORD
    record = json.loads(path.read_bytes())
    del record[f"upstream/{unrecorded}"], record[f"upstream/{half}"]
    path.write_text(json.dumps(record), encoding="utf-8")
    staged = staging(vault) / "upstream" / half
    staged.rename(staged.with_name(half + ADOPTING_SUFFIX))
    kept = recorded(vault)
    hashed: list[str] = []

    def readback(target: Path, **kw: Any) -> Any:
        hashed.append(target.name.removesuffix(ADOPTING_SUFFIX))
        return real_readback(target, **kw)

    monkeypatch.setattr(vault_mod, "readback", readback)
    with calls_by_name(monkeypatch) as seen:
        report, _ = run_slice(vault, monkeypatch, 2)
    assert statuses(report) == [VersionStatus.YIELDED]
    assert {unrecorded, half} <= recorded(vault)
    assert {unrecorded, half} <= set(hashed)
    assert not set(hashed) & kept
    assert not set(seen) & kept  # before: five calls by name for each recorded file
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]
    assert len(vault.manifest(SID, VERSION).data) == 30


def test_a_waiting_file_that_changed_between_slices_stops_the_adoption_at_that_file(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A version nothing of which is staged is checked whole before anything is adopted, as ever. In
    a resumed one a waiting file's size is checked when its turn comes: the slice adopts the files
    before it, stops there (not complete, exit 4), never hands the short file to the vault, and seals
    nothing until it is whole."""
    names = download(vault, 30)
    folder = vault.root / "_incoming" / SID / VERSION
    short = names[25]
    (folder / short).write_bytes(b"cut")
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.INCOMPLETE
    assert not recorded(vault)  # nothing staged yet: the whole version waits for its last file
    (folder / short).write_bytes(body(25))
    report, _ = run_slice(vault, monkeypatch, 10)
    assert statuses(report) == [VersionStatus.YIELDED]
    assert len(recorded(vault)) < 25
    before = recorded(vault)
    (folder / short).write_bytes(b"cut")  # fetched again, badly, between two slices
    report, out = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.INCOMPLETE
    assert f"{short}: size-mismatch (3 of {len(body(25))} bytes)" in vp.reason
    # Before: the slice's plan asked for every waiting file first and adopted none of the 24 good
    # ones in line before the short one.
    assert recorded(vault) - before == set(names[:25]) - before
    assert short not in recorded(vault)
    assert (folder / short).read_bytes() == b"cut"  # left where it is
    assert not (vault.library_path(SID, VERSION) / "MANIFEST.json").exists()
    assert "stopped at" in out
    (folder / short).write_bytes(body(25))
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]
    assert len(vault.manifest(SID, VERSION).data) == 30


def test_a_name_no_listing_shows_is_still_asked_for_by_name(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listing is believed only when it names a file. One that shows nothing (a share that lists a
    name in another form than it answers to) costs the old calls by name and changes no outcome; with
    the listing back, the same resumed run asks for none of the adopted files."""
    download(vault, 20)
    report, _ = run_slice(vault, monkeypatch, 10)
    assert statuses(report) == [VersionStatus.YIELDED]
    adopted = recorded(vault)

    class Nothing:
        def __enter__(self) -> Iterator[os.DirEntry[str]]:
            return iter(())

        def __exit__(self, *exc: object) -> None:
            return None

    hidden = {vault.root / "_incoming" / SID / VERSION, staging(vault) / "upstream"}
    real_scandir = os.scandir

    def scandir(path: Any) -> Any:
        return Nothing() if Path(path) in hidden else real_scandir(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", scandir)
        dry = Ingestor(vault, [spec(OBJECTS)], out=io.StringIO()).run(
            source_id=SID, version=VERSION, dry_run=True
        )
    (vp,) = dry.versions
    assert vp.status is VersionStatus.READY
    assert vp.count(FileState.STAGED) == len(adopted)
    assert vp.count(FileState.COMPLETE) == 20 - len(adopted)
    with calls_by_name(monkeypatch) as seen:
        dry = Ingestor(vault, [spec(OBJECTS)], out=io.StringIO()).run(
            source_id=SID, version=VERSION, dry_run=True
        )
    (vp,) = dry.versions
    assert (vp.status, vp.count(FileState.STAGED)) == (VersionStatus.READY, len(adopted))
    assert not set(seen) & adopted  # before: two calls by name for each adopted file, in every plan


# --- review of 2026-12-02 ----------------------------------------------------------------------------


def replan(vault: FileVault, name: str, data: bytes) -> None:
    """The plan now gives ``name`` the checksum and size of ``data`` (a fetch that ran again)."""
    path = vault.root / "_incoming" / "_plans" / "targets.d" / f"{SID}-{VERSION}.json"
    targets = json.loads(path.read_bytes())
    for target in targets:
        if target["name"] == name:
            target["checksum"] = ["sha-256", hashlib.sha256(data).hexdigest()]
            target["size"] = len(data)
    path.write_text(json.dumps(targets), encoding="utf-8")


def sealed(vault: FileVault) -> bool:
    return (vault.library_path(SID, VERSION) / "MANIFEST.json").exists()


def test_every_slice_adopts_one_file_however_late_it_starts(vault: FileVault) -> None:
    """A plan that used the whole slice (one ``stat`` per file of a version nothing of which is
    staged) left no time for a first file, so nothing was staged and the next slice planned the same
    way, for ever. A slice out of time before its first file still takes that one."""
    download(vault, 5)
    seen: list[tuple[VersionStatus, int]] = []
    for _ in range(5):
        report = Ingestor(vault, [spec(OBJECTS)], out=io.StringIO(), max_seconds=0).run(
            source_id=SID, version=VERSION
        )
        seen.append((report.versions[0].status, len(recorded(vault))))
    yielded = VersionStatus.YIELDED
    # Before: [(yielded, 0)] five times, and as many times as it was run.
    assert seen == [(yielded, 1), (yielded, 2), (yielded, 3), (yielded, 4), (VersionStatus.INGESTED, 0)]
    assert len(vault.manifest(SID, VERSION).data) == 5


def test_a_recorded_file_with_an_adopting_leftover_beside_it_goes_back_to_the_vault(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy that came back and whose adoption was killed while hashing: the recorded file is in the
    listing, and so is its ``.adopting`` name. Not taken as adopted: the vault finishes it (the same
    bytes: the leftover goes) and the version is sealed. Taken as adopted, the seal refuses the
    leftover in every run."""
    names = download(vault, 6)
    report, _ = run_slice(vault, monkeypatch, 3)
    assert statuses(report) == [VersionStatus.YIELDED]
    leftover = staging(vault) / "upstream" / (names[1] + ADOPTING_SUFFIX)
    leftover.write_bytes(body(1))
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED], report.versions[0].reason
    assert len(vault.manifest(SID, VERSION).data) == 6
    assert not list(vault.library_path(SID, VERSION).rglob(f"*{ADOPTING_SUFFIX}"))


def test_a_recorded_file_the_plan_now_gives_another_checksum_is_read_again_and_refused(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record answers for the checksum verified when the file was adopted, not for one the plan
    gives since: the staged bytes are read against the new one, and do not match."""
    names = download(vault, 6)
    report, _ = run_slice(vault, monkeypatch, 3)
    assert statuses(report) == [VersionStatus.YIELDED]
    assert names[1] in recorded(vault)
    replan(vault, names[1], b"what the issuer publishes now")
    (vault.root / "_incoming" / SID / VERSION / names[1]).unlink(missing_ok=True)
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.FAILED  # taken as adopted, it was sealed with the old bytes
    assert "IntegrityError" in vp.reason
    assert not sealed(vault)


def test_a_recorded_file_back_in_incoming_with_other_bytes_is_hashed_and_replaces_the_staged_one(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fetched again between two slices, the plan's checksum now the new bytes': the copy in
    ``_incoming`` is adopted over the staged one (H2), not left behind as already adopted."""
    names = download(vault, 6)
    report, _ = run_slice(vault, monkeypatch, 3)
    assert statuses(report) == [VersionStatus.YIELDED]
    assert names[1] in recorded(vault)
    newer = b"the document as the issuer corrected it\n"
    again = vault.root / "_incoming" / SID / VERSION / names[1]
    again.write_bytes(newer)
    replan(vault, names[1], newer)
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED], report.versions[0].reason
    (entry,) = [e for e in vault.manifest(SID, VERSION).data if e.path == f"upstream/{names[1]}"]
    assert entry.sha256 == hashlib.sha256(newer).hexdigest()
    assert (vault.library_path(SID, VERSION) / "upstream" / names[1]).read_bytes() == newer
    assert not again.exists()


def test_a_recorded_file_back_in_incoming_under_the_same_plan_is_hashed_not_taken_as_adopted(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan unchanged, so the record answers its checksum: only the folder's listing says the
    file came back. Other bytes are refused and nothing is sealed; the same bytes are compared and
    the copy dropped, so nothing is left in ``_incoming`` behind a sealed version."""
    names = download(vault, 6)
    report, _ = run_slice(vault, monkeypatch, 3)
    assert statuses(report) == [VersionStatus.YIELDED]
    assert names[1] in recorded(vault)
    again = vault.root / "_incoming" / SID / VERSION / names[1]
    again.write_bytes(body(1)[::-1])  # the plan's size, not its bytes
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.FAILED  # taken as adopted, the version was sealed over it
    assert "IntegrityError" in vp.reason
    assert not sealed(vault)
    assert again.read_bytes() == body(1)[::-1]  # given back
    again.write_bytes(body(1))
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED], report.versions[0].reason
    assert not again.exists()


def test_a_control_file_that_appears_beside_a_waiting_file_stops_the_adoption_there(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A download of a waiting file that began after the folder was listed: when the file's turn
    comes the share is asked for its control file too, and a file being written is not adopted."""
    names = download(vault, 6)
    report, _ = run_slice(vault, monkeypatch, 3)
    assert statuses(report) == [VersionStatus.YIELDED]
    last = names[-1]
    real = vault.adopt_many

    def adopt_many(*args: Any, **kw: Any) -> int:
        (vault.root / "_incoming" / SID / VERSION / (last + ".aria2")).write_bytes(b"")
        return real(*args, **kw)

    monkeypatch.setattr(vault, "adopt_many", adopt_many)
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.INCOMPLETE
    assert f"{last}: downloading" in vp.reason
    assert recorded(vault) == set(names[:-1])
    assert not sealed(vault)


def test_the_report_does_not_call_a_waiting_file_complete_before_it_was_looked_at(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a resumed slice the files still waiting were only seen in a listing: the JSON report counts
    them ``unchecked``, not ``complete``; one looked at and found short is ``size-mismatch``."""
    names = download(vault, 8)
    report, _ = run_slice(vault, monkeypatch, 2)
    assert statuses(report) == [VersionStatus.YIELDED]
    report, _ = run_slice(vault, monkeypatch, 2)
    assert statuses(report) == [VersionStatus.YIELDED]
    staged = len(recorded(vault))
    # Before: {"staged": staged, "complete": 8 - staged}, for files nothing had asked the share about.
    assert report.versions[0].to_json()["states"] == {"staged": staged, "unchecked": 8 - staged}
    (vault.root / "_incoming" / SID / VERSION / names[staged]).write_bytes(b"cut")
    report, _ = run_slice(vault, monkeypatch)
    assert report.versions[0].to_json()["states"] == {
        "staged": staged,
        "size-mismatch": 1,
        "unchecked": 8 - staged - 1,
    }


# --- second review of 2026-12-02 ---------------------------------------------------------------------


def plan_file(vault: FileVault) -> Path:
    return vault.root / "_incoming" / "_plans" / "targets.d" / f"{SID}-{VERSION}.json"


def add_target(
    vault: FileVault,
    name: str,
    data: bytes,
    *,
    version: str = VERSION,
    first: bool = False,
    checksum: bool = True,
    relpath: str | None = None,
) -> Path:
    """One more planned file, written to ``_incoming`` (``first``: at the head of the plan, so an
    early slice adopts it). ``relpath``: where it goes in the generation (the catalog)."""
    path = vault.root / "_incoming" / SID / version / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    targets = json.loads(plan_file(vault).read_bytes())
    target = {
        "source_id": SID,
        "version": version,
        "name": name,
        "uris": [],
        "lane": "collections",
        "checksum": ["sha-256", hashlib.sha256(data).hexdigest()] if checksum else None,
        "size": len(data),
        "meta": {"relpath": relpath} if relpath else {},
    }
    targets.insert(0 if first else len(targets), target)
    plan_file(vault).write_text(json.dumps(targets), encoding="utf-8")
    return path


class _Listed:
    """A directory entry as the share lists it: perhaps in another form than the name it answers to."""

    def __init__(self, entry: os.DirEntry[str], name: str) -> None:
        self._entry, self.name = entry, name

    def is_file(self) -> bool:
        return self._entry.is_file()


class _Listing:
    def __init__(self, entries: list[_Listed]) -> None:
        self._entries = entries

    def __enter__(self) -> Iterator[_Listed]:
        return iter(self._entries)

    def __exit__(self, *exc: object) -> None:
        return None


def listed_as(monkeypatch: pytest.MonkeyPatch, folder: Path, forms: dict[str, str]) -> None:
    """``folder`` lists the names in ``forms`` in the form given, and still answers to the names the
    files have: a case-insensitive share, on a disk that tells the cases apart."""
    real = os.scandir

    def scandir(path: Any) -> Any:
        if Path(path) != folder:
            return real(path)
        with real(path) as entries:
            return _Listing([_Listed(e, forms.get(e.name, e.name)) for e in entries])

    monkeypatch.setattr(os, "scandir", scandir)


@pytest.mark.parametrize("form", ["upper", "decomposed"])
def test_a_copy_that_came_back_listed_in_another_form_of_its_name_is_hashed_not_taken_as_adopted(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """The share lists the copy as ``CAFÉ-NOTES.TXT`` (or with its accent decomposed) and answers
    to the plan's ``café-notes.txt``. The listing shows no planned name, the staged one is
    listed: the share is asked by name, the copy is there, and it goes to the vault, which refuses
    its bytes. Taken as adopted, the version was sealed over it."""
    name = "caf\u00e9-notes.txt"
    data = b"notes from the cafe\n"
    download(vault, 5)
    again = add_target(vault, name, data, first=True)
    report, _ = run_slice(vault, monkeypatch, 3)
    assert statuses(report) == [VersionStatus.YIELDED]
    assert name in recorded(vault)
    again.write_bytes(data[::-1])  # fetched again: the plan's size, not its bytes
    other = name.upper() if form == "upper" else unicodedata.normalize("NFD", name)
    assert other != name
    listed_as(monkeypatch, again.parent, {name: other})
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.FAILED, vp.reason
    assert "IntegrityError" in vp.reason
    assert not sealed(vault)
    assert again.read_bytes() == data[::-1]  # given back


def test_a_control_file_listed_in_another_case_still_means_downloading(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``DOC-00002.TXT.ARIA2`` beside ``doc-00002.txt``: the share answers to the control file's
    planned spelling, so the file is being downloaded and nothing of the version is adopted."""
    names = download(vault, 4)
    folder = vault.root / "_incoming" / SID / VERSION
    control = names[2] + ".aria2"
    (folder / control).write_bytes(b"")
    listed_as(monkeypatch, folder, {control: control.upper()})
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.INCOMPLETE
    assert [f.target.name for f in vp.files if f.state is FileState.DOWNLOADING] == [names[2]]
    assert not recorded(vault)


def test_a_waiting_file_that_failed_its_check_is_checked_again_when_the_call_is_tried_again(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A waiting file with no checksum in the plan is short when its turn comes; the share then
    refuses the staging record's last write and the whole call is tried again. The second try checks
    the file again and stops at it again: nothing but its size stands between it and the vault."""
    from wsp_core import nasretry

    download(vault, 4)
    short = add_target(vault, "zz-unverifiable.bin", b"0123456789", checksum=False)
    report, _ = run_slice(vault, monkeypatch, 2)
    assert statuses(report) == [VersionStatus.YIELDED]
    short.write_bytes(b"cut")
    real = vault.adopt_many
    tries = [0]

    def adopt_many(*args: Any, **kw: Any) -> int:
        tries[0] += 1
        count = real(*args, **kw)
        if tries[0] == 1:
            raise OSError(errno.ECONNABORTED, "the share refused, after every file was handed over")
        return count

    def no_wait(seconds: float) -> None:
        del seconds

    monkeypatch.setattr(vault, "adopt_many", adopt_many)
    # ``retrying`` bound ``time.sleep`` as its default when it was defined: the default is replaced.
    defaults = {"sleep": no_wait, "transient": nasretry.is_transient}
    monkeypatch.setattr(nasretry.retrying, "__kwdefaults__", defaults)
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert tries[0] == 2
    # Before: the second try handed the short file over unchecked, and it was adopted and recorded.
    assert "zz-unverifiable.bin" not in recorded(vault)
    assert short.read_bytes() == b"cut"
    assert vp.status is VersionStatus.INCOMPLETE
    assert "zz-unverifiable.bin: size-mismatch (3 of 10 bytes)" in vp.reason
    assert vp.to_json()["states"] == {"staged": 4, "size-mismatch": 1}
    assert not sealed(vault)


def test_the_one_file_a_late_run_takes_is_one_a_run_not_one_a_version(vault: FileVault) -> None:
    """``wsp ingest --source S --max-seconds 0`` over six one-file versions: the first is ingested
    with the run's one file, the run yields at the second and the rest wait for the next run."""
    download(vault, 1)
    for day in range(3, 8):
        add_target(vault, "only.txt", f"version {day}\n".encode(), version=f"2026-12-0{day}")
    report = Ingestor(vault, [spec(OBJECTS)], out=io.StringIO(), max_seconds=0).run(source_id=SID)
    ingested, yielded, ready = VersionStatus.INGESTED, VersionStatus.YIELDED, VersionStatus.READY
    # Before: six times ingested, an hour's budget of none.
    assert statuses(report) == [ingested, yielded, ready, ready, ready, ready]


def with_a_catalog(vault: FileVault, documents: int) -> tuple[Path, bytes]:
    """A collection's version: ``documents`` files and its catalog, ``meta/documents.jsonl``, a name
    with a directory in it, at the head of the plan."""
    download(vault, documents)
    catalog = b'{"key": "doc-00000"}\n'
    name = "meta/documents.jsonl"
    return add_target(vault, name, catalog, first=True, relpath=name), catalog


def test_a_catalog_back_in_its_directory_of_incoming_is_hashed_not_taken_as_adopted(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``meta/documents.jsonl`` is not in the listing of the version folder itself: its directory is
    listed too, so a staged catalog that came back is seen like any other file that did."""
    path, catalog = with_a_catalog(vault, 3)
    report, _ = run_slice(vault, monkeypatch, 2)
    assert statuses(report) == [VersionStatus.YIELDED]
    assert "meta/documents.jsonl" in json.loads((staging(vault) / STAGING_RECORD).read_bytes())
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(catalog[::-1])  # came back under the same plan: its size, not its bytes
    with calls_by_name(monkeypatch) as seen:
        dry = Ingestor(vault, [spec(OBJECTS)], out=io.StringIO()).run(
            source_id=SID, version=VERSION, dry_run=True
        )
    (f,) = [f for f in dry.versions[0].files if f.target.name == "meta/documents.jsonl"]
    assert f.state is FileState.COMPLETE  # before: STAGED, from the staging listing alone
    assert not set(seen) & recorded(vault)  # and the adopted documents are still not asked for
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    # Before: ingested, the old catalog sealed and the new one left in _incoming.
    assert vp.status is VersionStatus.FAILED, vp.reason
    assert "IntegrityError" in vp.reason
    assert not sealed(vault)


def test_a_catalog_fetched_after_the_seal_is_a_failure_like_any_file_fetched_after_it(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CA-15 (2026-10-12 audit) for a name with a directory in it."""
    path, _ = with_a_catalog(vault, 2)
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"fetched again after the seal\n")
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.FAILED  # before: already-sealed, exit 0
    assert "1 file(s) in _incoming were fetched after" in vp.reason


def test_the_text_report_does_not_count_a_waiting_file_done_before_it_was_looked_at(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wsp_cli.ingest import render

    download(vault, 8)
    report, _ = run_slice(vault, monkeypatch, 2)
    report, _ = run_slice(vault, monkeypatch, 2)
    assert statuses(report) == [VersionStatus.YIELDED]
    staged = len(recorded(vault))
    out = io.StringIO()
    render(report, out)
    row = out.getvalue().splitlines()[2].split()
    # source, generation, status, files, done, ...: before, done was all 8 and verifiable 8.
    assert row[3:5] == ["8", str(staged)]
    assert f"{8 - staged} waiting, not looked at yet" in out.getvalue()
    as_json = report.versions[0].to_json()
    assert (as_json["verifiable"], as_json["unverifiable"]) == (staged, 0)


# --- verification of 2026-12-02 (third reader) -------------------------------------------------------


def test_a_sealed_version_is_planned_without_asking_for_its_files_by_name(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every later run plans every sealed version of its source again. Its files are known from the
    two listings; a copy fetched after the seal is still seen, by the listing of ``_incoming``."""
    names = download(vault, 12)
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]
    with calls_by_name(monkeypatch) as seen:
        report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert (vp.status, vp.count(FileState.STAGED)) == (VersionStatus.SEALED, 12)
    assert not set(seen) & set(names)  # before: three calls by name for each file of a sealed version
    (vault.root / "_incoming" / SID / VERSION / names[4]).write_bytes(body(4))
    with calls_by_name(monkeypatch) as seen:
        report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.FAILED
    assert "1 file(s) in _incoming were fetched after" in vp.reason
    assert set(seen) & set(names) == {names[4]}


def test_a_staged_file_with_no_checksum_cut_short_between_slices_is_not_recorded_short_and_sealed(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file the plan gives no checksum for, adopted by one slice and cut short in staging before
    the next. Before: the slice saw the size differ from the record, read the file back, had nothing
    to verify the three bytes against, recorded them and sealed them. The record of what was adopted
    now stands, and the seal refuses the file that no longer has its size."""
    download(vault, 4)
    add_target(vault, "aa-unverifiable.bin", b"0123456789", checksum=False, first=True)
    report, _ = run_slice(vault, monkeypatch, 2)
    assert statuses(report) == [VersionStatus.YIELDED]
    assert "aa-unverifiable.bin" in recorded(vault)
    staged = staging(vault) / "upstream" / "aa-unverifiable.bin"
    staged.write_bytes(b"cut")
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert not sealed(vault)  # before: ingested, three bytes signed as the document
    assert vp.status is VersionStatus.FAILED
    assert "upstream/aa-unverifiable.bin: size changed since ingest" in vp.reason
    record = json.loads((staging(vault) / STAGING_RECORD).read_bytes())
    assert record["upstream/aa-unverifiable.bin"]["size"] == 10  # what was adopted, not what is left
    assert len(record) == 5  # the other files were adopted all the same


def seal_that_signs_and_stops(vault: FileVault, monkeypatch: pytest.MonkeyPatch) -> None:
    """A full run whose seal wrote and signed the manifest, and was then refused the removal of the
    staging record (its last step before the move to the library): both are left in staging."""
    real = Path.unlink
    refused: list[Path] = []

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == STAGING_RECORD and not refused:
            refused.append(self)
            raise OSError(errno.EIO, "the share refused")
        real(self, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink)
        report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.FAILED]
    assert refused
    assert not sealed(vault)
    left = {p.name for p in staging(vault).iterdir()}
    assert {"MANIFEST.json", "MANIFEST.json.sig", STAGING_RECORD} <= left


@pytest.mark.parametrize("checksum", [True, False])
def test_a_file_cut_short_after_a_seal_that_signed_and_stopped_is_not_sealed(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch, checksum: bool
) -> None:
    """The seal asks for every recorded size when it writes the manifest; a signed manifest it finds
    in staging, listing what the record lists, it takes as it is. The vault's per-file check stood
    in front of that in every run. With every file taken as adopted from the record and the listing,
    nothing asked for a size again: the short file was moved to the library under a manifest that
    gives its old size (2026-12-02 verification). The ingest asks, in that state only."""
    download(vault, 5)
    add_target(vault, "aa-cut.bin", b"0123456789", checksum=checksum, first=True)
    seal_that_signs_and_stops(vault, monkeypatch)
    (staging(vault) / "upstream" / "aa-cut.bin").write_bytes(b"cut")
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert not sealed(vault)
    assert vp.status is VersionStatus.FAILED
    assert "VaultError: upstream/aa-cut.bin: size changed since ingest" in vp.reason


def test_a_file_that_grew_after_a_seal_that_signed_and_stopped_is_not_sealed(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded size is the only size that passes: bytes added to a file are a change as bytes
    cut from it are."""
    download(vault, 5)
    add_target(vault, "aa-grown.bin", b"0123456789", checksum=False, first=True)
    seal_that_signs_and_stops(vault, monkeypatch)
    (staging(vault) / "upstream" / "aa-grown.bin").write_bytes(b"0123456789 and more")
    report, _ = run_slice(vault, monkeypatch)
    (vp,) = report.versions
    assert not sealed(vault)
    assert vp.status is VersionStatus.FAILED
    assert "VaultError: upstream/aa-grown.bin: size changed since ingest" in vp.reason


def test_a_resumed_run_that_reaches_the_seal_asks_for_no_adopted_file_by_name(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ordinary last slice: some files adopted by an earlier one, no manifest in staging yet.
    Up to the seal, which asks for every size itself, the files adopted before cost no call."""
    names = download(vault, 12)
    report, _ = run_slice(vault, monkeypatch, 8)
    assert statuses(report) == [VersionStatus.YIELDED]
    earlier = recorded(vault)
    assert earlier
    real = vault.seal
    before_seal: Counter[str] = Counter()

    with calls_by_name(monkeypatch) as seen:

        def seal(*args: Any, **kw: Any) -> Any:
            before_seal.update(seen)
            return real(*args, **kw)

        monkeypatch.setattr(vault, "seal", seal)
        report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]
    assert not set(before_seal) & earlier
    assert set(before_seal) & set(names) == set(names) - earlier  # the new ones were, as they must be
    assert len(vault.manifest(SID, VERSION).data) == 12


def test_a_seal_that_signed_and_stopped_is_finished_by_the_next_run_for_one_call_a_file(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing wrong with the files: the next run seals. Its size check costs one call per file, and
    only in that state (a run that merely resumes asks for no adopted file, see the test above)."""
    names = download(vault, 6)
    seal_that_signs_and_stops(vault, monkeypatch)
    real = vault.seal
    before_seal: Counter[str] = Counter()

    with calls_by_name(monkeypatch) as seen:

        def seal(*args: Any, **kw: Any) -> Any:
            before_seal.update(seen)
            return real(*args, **kw)

        monkeypatch.setattr(vault, "seal", seal)
        report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]
    assert [before_seal[name] for name in names] == [1] * 6
    assert len(vault.manifest(SID, VERSION).data) == 6


class _Dropped:
    """A listing of a directory without some of its names (a share that answers short), usable as
    ``os.scandir``'s result is: iterated, with or without ``with``."""

    def __init__(self, entries: list[os.DirEntry[str]]) -> None:
        self._entries = entries

    def __enter__(self) -> Iterator[os.DirEntry[str]]:
        return iter(self._entries)

    def __exit__(self, *exc: object) -> None:
        return None

    def __iter__(self) -> Iterator[os.DirEntry[str]]:
        return iter(self._entries)

    def close(self) -> None:
        return None


def listed_short(monkeypatch: pytest.MonkeyPatch, folder: Path, dropped: set[str], times: int) -> None:
    """The next ``times`` listings of ``folder`` come back without the names in ``dropped``."""
    real = os.scandir
    left = [times]

    def scandir(path: Any) -> Any:
        if Path(path) != folder or left[0] <= 0:
            return real(path)
        left[0] -= 1
        with real(path) as entries:
            return _Dropped([e for e in entries if e.name not in dropped])

    monkeypatch.setattr(os, "scandir", scandir)


def test_a_short_listing_of_staging_never_makes_an_adopted_file_missing_or_adopted_twice(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The share lists the staging directory without half of the adopted files (and, another time,
    lists nothing at all): each name not listed is asked for, is there, and is taken as staged. No
    file is reported missing, none is read again, the record is what it was, the version is sealed."""
    from wsp_vault import vault as vault_mod
    from wsp_vault.atomic import readback as real_readback

    names = download(vault, 12)
    report, _ = run_slice(vault, monkeypatch, 8)
    assert statuses(report) == [VersionStatus.YIELDED]
    adopted = recorded(vault)
    record = (staging(vault) / STAGING_RECORD).read_bytes()
    unlisted = set(sorted(adopted)[::2])
    for dropped in (unlisted, adopted):
        with monkeypatch.context() as patch:
            listed_short(patch, staging(vault) / "upstream", dropped, times=1)
            with calls_by_name(patch) as seen:
                dry = Ingestor(vault, [spec(OBJECTS)], out=io.StringIO()).run(
                    source_id=SID, version=VERSION, dry_run=True
                )
        (vp,) = dry.versions
        assert (vp.status, vp.count(FileState.MISSING)) == (VersionStatus.READY, 0)
        assert vp.count(FileState.STAGED) == len(adopted)
        assert set(seen) & adopted == dropped  # asked for by name: exactly those the listing left out
    hashed: list[str] = []

    def readback(target: Path, **kw: Any) -> Any:
        hashed.append(target.name.removesuffix(ADOPTING_SUFFIX))
        return real_readback(target, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(vault_mod, "readback", readback)
        listed_short(patch, staging(vault) / "upstream", unlisted, times=1)
        report, _ = run_slice(vault, patch, 1)
    assert statuses(report) == [VersionStatus.YIELDED]
    assert not set(hashed) & adopted
    after = json.loads((staging(vault) / STAGING_RECORD).read_bytes())
    assert {rel: after[rel] for rel in json.loads(record)} == json.loads(record)
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]
    assert len(vault.manifest(SID, VERSION).data) == len(names)


def test_a_short_listing_that_hides_an_adopting_leftover_is_caught_by_the_seal(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recorded file with an ``.adopting`` leftover beside it, and a listing of staging that drops
    the leftover's name: the file is taken as adopted (a listing is all that is asked), but the
    seal looks for leftovers itself and signs nothing. The next run, listed whole, finishes it."""
    names = download(vault, 6)
    report, _ = run_slice(vault, monkeypatch, 3)
    assert statuses(report) == [VersionStatus.YIELDED]
    name = sorted(recorded(vault))[0]
    upstream = staging(vault) / "upstream"
    (upstream / (name + ADOPTING_SUFFIX)).write_bytes(body(names.index(name)))
    with monkeypatch.context() as patch:
        listed_short(patch, upstream, {name + ADOPTING_SUFFIX}, times=1)  # the plan's listing
        report, _ = run_slice(vault, patch)
    (vp,) = report.versions
    assert vp.status is VersionStatus.FAILED
    assert "interrupted adoption(s) in staging" in vp.reason
    assert not sealed(vault)
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]
    assert not list(vault.library_path(SID, VERSION).rglob(f"*{ADOPTING_SUFFIX}"))


def test_a_listing_the_share_refuses_fails_the_run_and_is_not_taken_for_an_empty_folder(
    vault: FileVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EIO from the listing of staging, in the middle of it: tried again, and the run goes on. Refused
    every time: the run ends on that error. Nothing is planned from half a listing, nothing is
    reported missing, the record is not touched."""
    from wsp_core import nasretry

    download(vault, 8)
    report, _ = run_slice(vault, monkeypatch, 4)
    assert statuses(report) == [VersionStatus.YIELDED]
    record = (staging(vault) / STAGING_RECORD).read_bytes()
    upstream = staging(vault) / "upstream"
    real = os.scandir
    refusals = [0]
    asked = [0]

    class Refusing:
        def __init__(self, path: Any) -> None:
            self._path = path

        def __enter__(self) -> Iterator[os.DirEntry[str]]:
            with real(self._path) as entries:
                for n, entry in enumerate(entries):
                    if n == 2 and refusals[0] > 0:
                        refusals[0] -= 1
                        raise OSError(errno.EIO, "the share went away while listing")
                    yield entry

        def __exit__(self, *exc: object) -> None:
            return None

    def scandir(path: Any) -> Any:
        if Path(path) != upstream:
            return real(path)
        asked[0] += 1
        return Refusing(path)

    def no_wait(seconds: float) -> None:
        del seconds

    defaults = {"sleep": no_wait, "transient": nasretry.is_transient}
    monkeypatch.setattr(nasretry.retrying, "__kwdefaults__", defaults)
    ing = Ingestor(vault, [spec(OBJECTS)], out=io.StringIO(), max_seconds=3600)
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", scandir)
        refusals[0] = 1_000
        with pytest.raises(OSError, match="went away while listing"):
            ing.plan(SID, VERSION, lazy=True)
        assert asked[0] == nasretry.TRIES
        assert (staging(vault) / STAGING_RECORD).read_bytes() == record
        refusals[0] = 1
        plan = ing.plan(SID, VERSION, lazy=True)
    (vp,) = plan.versions
    assert (vp.status, vp.count(FileState.MISSING)) == (VersionStatus.READY, 0)
    assert vp.count(FileState.STAGED) == len(recorded(vault))
    report, _ = run_slice(vault, monkeypatch)
    assert statuses(report) == [VersionStatus.INGESTED]
