"""The catalogue pass at the end of every ingest: bounded memory, the same pages (check-in 2026-11-26).

``write_library_docs`` kept every file of every generation of every source (an ``Artifact`` each) until
its last page was written: 0.9 GB by 2026-11-26, in job units whose MemoryHigh is 768M, so every ingest
ended throttled for 42-173 minutes with the ingest lock held. ``legacy_docs`` is that version, kept as
the reference for the output."""

from __future__ import annotations

import gc
import hashlib
import json
import tracemalloc
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import legacy_docs
import pytest

from wsp_core.model import SourceSpec, SourceStatus, Tier
from wsp_vault import docs
from wsp_vault.manifest import (
    DEGRADED_NAME,
    MANIFEST_NAME,
    ROLE_PARITY,
    SIGNATURE_NAME,
    STAGING_RECORD,
    Manifest,
    ManifestEntry,
)
from wsp_vault.signing import Ed25519Signer
from wsp_vault.vault import FileVault

WHEN = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
SEALED = datetime(2026, 11, 1, 3, 0, tzinfo=UTC)
DOMAINS = {"alpha": "reference", "beta-parts": "law", "gamma": "misc", "delta": "books"}
SUFFIXES = (".pdf", ".PDF", ".json", ".tar.gz", "", ".Zim", ".txt")


def _entries(tag: str, files: int) -> list[ManifestEntry]:
    out: list[ManifestEntry] = []
    for i in range(files):
        digest = hashlib.sha256(f"{tag}/{i}".encode()).hexdigest()
        path = f"upstream/{tag}/dir{i % 7}/file-{i:06d}{SUFFIXES[i % len(SUFFIXES)]}"
        out.append(ManifestEntry(path, 1000 + i, digest, digest[::-1]))
    out.append(ManifestEntry("parity/vol000.par2", 77, "a" * 64, "b" * 64, ROLE_PARITY))
    return out


def _seal(root: Path, signer: Ed25519Signer, domain: str, sid: str, gid: str, files: int, n: int) -> Path:
    lib = root / "library" / domain / sid / gid
    lib.mkdir(parents=True)
    manifest = Manifest(sid, gid, SEALED + timedelta(minutes=n), tuple(_entries(f"{sid}-{gid}", files)))
    data = manifest.to_bytes()
    (lib / MANIFEST_NAME).write_bytes(data)
    (lib / SIGNATURE_NAME).write_bytes(signer.sign(data))
    return lib


def _library(tmp_path: Path, generations: int, files: int) -> tuple[FileVault, list[SourceSpec]]:
    """``generations`` sealed generations of ``files`` files each over four sources, with every state the
    catalogue words differently: a partitioned source, one without a pointer, one whose pointer names
    nothing, a generation marked degraded, one whose signature is wrong, one still in staging."""
    root = tmp_path / f"vault-{generations}-{files}"
    signer = Ed25519Signer.generate()
    sources = DOMAINS
    n = 0
    for i in range(generations):
        sid = list(sources)[i % len(sources)]
        gid = f"2026-{1 + i % 12:02d}-{1 + i // 12 % 28:02d}r{i}" + (
            f".p{i:04d}" if sid == "beta-parts" else ""
        )
        lib = _seal(root, signer, sources[sid], sid, gid, files, n := n + 1)
        if i == 3:  # delta
            (lib / DEGRADED_NAME).write_text("damaged: test\n")
        if i == 2:  # gamma
            (lib / SIGNATURE_NAME).write_bytes(b"not a signature")
    alpha = root / "library/reference/alpha"
    (alpha / "CURRENT.txt").write_text(sorted(p.name for p in alpha.iterdir())[-1] + "\n")
    (root / "library/misc/gamma/CURRENT.txt").write_text("2020-01-01\n")  # names no generation
    delta = root / "library/books/delta"
    degraded = next(p for p in delta.iterdir() if (p / DEGRADED_NAME).exists())
    (delta / "CURRENT.txt").write_text(degraded.name + "\n")
    staged = root / "staging/reference/alpha/2027-01-01"
    staged.mkdir(parents=True)
    record = {e.path: e.to_json() for e in _entries("staged", files)[:-1]}
    (staged / STAGING_RECORD).write_text(json.dumps(record))
    (root / "staging/misc/only-staged/2027-02-02").mkdir(parents=True)
    vault = _open(root, signer)
    specs = [
        SourceSpec(
            "alpha",
            "Alpha <A> & Co",
            Tier.T1,
            SourceStatus.ACTIVE,
            "CC0-1.0",
            "open-license",
            ("reference",),
            raw={"publisher": "Example"},
        ),
        SourceSpec("beta-parts", "Beta", Tier.T2, SourceStatus.ACTIVE, "PD", "public-domain", ("law",)),
        SourceSpec(
            "planned", "Planned", Tier.T2, SourceStatus.CANDIDATE, "CC0-1.0", "open-license", ("books",)
        ),
        SourceSpec("nope", "Excluded", Tier.EXCLUDED, SourceStatus.EXCLUDED, "none", "none", ("misc",)),
    ]  # gamma, delta and only-staged are in the vault, not in the registry
    return vault, specs


def _pages(paths: list[Path], root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in paths}


def _open(root: Path, signer: Ed25519Signer) -> FileVault:
    return FileVault(
        root,
        signer,
        domains=DOMAINS,
        partitioned=["beta-parts"],
        lock_dir=root.parent / f"locks-{root.name}",
    )


def _fresh(vault: FileVault) -> FileVault:
    """The same vault as a new process opens it: nothing cached."""
    signer = vault.signer
    assert isinstance(signer, Ed25519Signer)
    return _open(vault.root, signer)


def _peak(write: Callable[[], object]) -> int:
    gc.collect()
    tracemalloc.start()
    try:
        write()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_the_pass_holds_one_manifest_at_a_time_and_writes_the_pages_the_first_version_wrote(
    tmp_path: Path,
) -> None:
    files = 400
    few, specs = _library(tmp_path, generations=12, files=files)
    many, _ = _library(tmp_path, generations=120, files=files)
    peak_few = _peak(lambda: docs.write_library_docs(_fresh(few), specs, generated=WHEN))
    written: list[Path] = []
    peak_many = _peak(lambda: written.extend(docs.write_library_docs(_fresh(many), specs, generated=WHEN)))
    new = _pages(written, many.root)
    for path in new:
        (many.root / path).unlink()  # the reference writes every page itself
    written.clear()
    legacy_many = _peak(
        lambda: written.extend(legacy_docs.write_library_docs(_fresh(many), specs, generated=WHEN))
    )
    old = _pages(written, many.root)

    # Ten times the generations: the first version held ten times the files (measured here, so the
    # bounds are known to tell the two apart); the pass holds one manifest and a line per generation.
    assert legacy_many > 5 * peak_few, (legacy_many, peak_few)
    assert peak_many < 2 * peak_few, (peak_many, peak_few)
    assert peak_many < legacy_many / 4, (peak_many, legacy_many)

    assert list(new) == list(old), "the same files, in the same order"
    assert len(new) == 3 + 4, "three pages at the root, a README per archived source"
    for path, text in old.items():
        assert new[path] == text, path
    csv_page = new["CATALOG.csv"].decode()
    assert ",DEGRADED" in csv_page
    assert ",staged" in csv_page
    assert ",not yet archived" in csv_page
    assert "degraded       0 files  0 B" in new["library/misc/gamma/README.txt"].decode()  # bad signature
    assert ".gz " in new["library/reference/alpha/README.txt"].decode()


def test_a_pass_leaves_the_manifest_cache_as_it_found_it(tmp_path: Path) -> None:
    """The cache serves the readers (the API's source pages): a pass over the whole vault must not fill
    it, 64 MB of manifest JSON held as objects for the life of the process."""
    vault, specs = _library(tmp_path, generations=8, files=5)
    vault = _fresh(vault)
    docs.write_library_docs(vault, specs, generated=WHEN)
    assert len(vault._manifests) == 0  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("pointer", ["", "2027-01-01\n", "../x\n"])
def test_a_pointer_that_names_no_sealed_generation_is_no_current(tmp_path: Path, pointer: str) -> None:
    vault, _ = _library(tmp_path, generations=4, files=2)
    (vault.root / "library/reference/alpha/CURRENT.txt").write_text(pointer)  # empty, staged only, not an id
    current, summaries = _fresh(vault).generation_summaries("alpha")
    assert current is None
    assert [s.generation_id for s in summaries] == sorted(s.generation_id for s in summaries)
    assert summaries[-1].generation_id == "2027-01-01"
    assert summaries[-1].files == 2
