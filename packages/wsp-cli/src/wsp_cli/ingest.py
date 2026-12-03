"""``wsp ingest``: adopt completed bulk downloads from ``<vault>/_incoming/`` into sealed generations.

Bulk downloads (aria2c, rsync) land in ``<vault.root>/_incoming/<source_id>/<version>/<name>``, on the
same filesystem as the vault, so adoption is a rename, never a copy. The download plan is
``_incoming/_plans/targets.json``: a list of ``{source_id, version, name, uris, lane, checksum, size,
meta}`` where ``checksum`` is ``[algo, hex]`` (aria2 names: ``sha-1``, ``sha-256``, ``md5``) or null.
Per-source plans in ``_incoming/_plans/targets.d/*.json`` (same format; written by ``wsp collections
fetch`` for document collections) are read too. A target whose ``meta.relpath`` is set (the
collection catalog ``meta/documents.jsonl``) is stored at that path instead of ``upstream/<name>``.

A file is **complete** when no sibling ``<name>.aria2`` control file exists, its size matches the plan
(when the plan knows it) and it has not been modified for ``settle_seconds``. Files of the
``collections`` lane skip the settle wait: ``wsp collections fetch`` hashes each file and renames it
into place only when it is whole, so a file that exists is finished (a lane that ingested right after
fetching used to see every file as "modified moments ago" and silently ingest nothing). A version is ingested
only when every planned file is complete (or already staged by an earlier, interrupted run):

1. expected checksums: the plan's; for Kiwix metalink items (``checksum: null``) the ``.zim.sha256``
   Kiwix publishes, fetched through the ``kiwix-opds`` adapter; otherwise the file is *unverifiable*
   (the ``.meta4`` files next to downloads are never stored);
2. ``Vault.adopt_many`` hashes each file in place, checks it and renames it into staging (the
   staging record read once per run, rewritten in batches; files an earlier run recorded are skipped);
3. ``seal`` (signed manifest), ledger events, ``promote`` unless a newer generation is current
   (for a partitioned source, ADR-0010: a newer generation *of the same partition*);
4. ``README.txt``/``CATALOG.*`` are regenerated.

Idempotent and resumable: sealed generations are skipped, staged files are recognised (a staged file
that differs from a re-fetched one is replaced only by bytes that verify against the plan's checksum).
A resumed slice (``--max-seconds``) costs what its new files cost: what earlier slices adopted is
known from the staging record and one listing per directory, with no call to the share per file (see
:meth:`Ingestor._classify` and :meth:`Ingestor._adopt_all` for what is checked where).
Nothing is ever deleted; files that fail verification stay where they are. ``run(version=...)`` (``wsp
ingest --source S --version V``) plans and ingests that one incoming version, so a lane learns whether
*its* cycle landed and one stuck version cannot fail the others. Kiwix multi-book sources (a bundle
selector) are one generation across all their version folders, named after the newest version.
``_incoming/gutenberg/mirror/`` (an rsync tree) is only ingested with ``--source gutenberg
--allow-mirror`` while no rsync process runs, by copy so the mirror stays usable for the next rsync.

**arXiv PDF mirror** (``_incoming/arxiv/<snapshot>/{pdf/<archive>/<yymm>/*.pdf,manifests/<chunk>.jsonl}``,
written by ``tools/arxiv_pull.py``; millions of files, still growing while the pull runs). It is not
in ``targets.json``; :func:`plan_arxiv` reads it directly. The incremental model:

* the unit is a **chunk** (one archive-month, ``acc-phys-9411`` or ``arxiv-2301``) and each chunk
  becomes its own sealed **part generation** ``<snapshot>.pdf.<chunk>``; the snapshot's content is
  the union of its parts, exactly as its manifest is the union of the chunk manifests;
* a chunk is ready only when the pull recorded it as finished in ``done-<snapshot>.txt`` in its
  local state directory (``$WSP_ARXIV_STATE_DIR``, else ``$XDG_STATE_HOME/whisipedia/arxiv``, else
  ``~/.local/state/whisipedia/arxiv``). Chunks still downloading are never touched, so ingest can
  run while the pull continues; without a done file, a chunk is ready when every manifest entry
  exists with its size and no ``.aria2`` control file;
* each file is adopted by **rename** after checking the manifest's MD5 and computing our
  SHA-256/BLAKE3 (``FileVault.adopt_many``: hashing on threads, batched staging record); the chunk
  manifest is kept as ``upstream/manifests/<chunk>.jsonl``; then the part is sealed. Parts are never
  promoted (``CURRENT.txt`` names the metadata generation that the indexer reads);
* resumable at any point: sealed parts are skipped, staged files are re-hashed and recorded;
* a PDF of a finished chunk whose bytes no longer match the manifest's MD5 (damaged on the share after
  the download) is moved to ``_incoming/arxiv/<snapshot>/_damaged/`` and named in
  ``redo-<snapshot>.jsonl`` beside the done file; the pull fetches that one file again and says so in
  ``refetched-<snapshot>.jsonl``. Until then the chunk is "redo pending" and is not offered; after
  :data:`ARXIV_REDO_TRIES` failures of the same file the chunk is FAILED and stays so (see
  :func:`read_arxiv_redo`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, TextIO, cast

from wsp_adapters.kiwix import KiwixOpdsAdapter, Selector, checksum_dirs, saved_checksum
from wsp_cli import nasretry
from wsp_core import diag
from wsp_core.checksums import normalize_algorithm
from wsp_core.model import Checksum, Generation, SourceSpec, SourceStatus
from wsp_core.ports import Ctx, Fetcher
from wsp_vault.atomic import IntegrityError
from wsp_vault.docs import write_library_docs
from wsp_vault.manifest import MANIFEST_NAME, ManifestEntry
from wsp_vault.vault import ADOPTING_SUFFIX, FileVault, VaultError, read_staging

ARXIV_SOURCE = "arxiv"
PLANS_DIR = "_plans"
TARGETS_FILE = "targets.json"
TARGETS_DIR = "targets.d"  # per-source plans (`wsp collections fetch`): same format as targets.json
CONTROL_SUFFIX = ".aria2"
MIRROR_SOURCE = "gutenberg"
MIRROR_DIR = "mirror"
ALGORITHMS = {"sha-1": "sha1", "sha1": "sha1", "sha-256": "sha256", "sha256": "sha256", "md5": "md5"}
_YYYYMMDD = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_YYMMDD = re.compile(r"^(\d{2})(\d{2})(\d{2})$")  # OSM planet files (planet-YYMMDD.osm.pbf)
_DATED = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")
PROGRESS = logging.getLogger("wsp.ingest.progress")
# The staging record is rewritten after this many newly adopted files, or after this long with any
# pending: a run killed mid-way hashes at most that much again (2026-11-05 deep dive).
ADOPT_FLUSH_FILES = 500
ADOPT_FLUSH_SECONDS = 60.0


class FileState(StrEnum):
    COMPLETE = "complete"
    STAGED = "staged"  # already moved into staging by an earlier run
    DOWNLOADING = "downloading"  # aria2 control file present
    SIZE_MISMATCH = "size-mismatch"
    SETTLING = "settling"  # modified too recently
    MISSING = "missing"


DONE_STATES = frozenset({FileState.COMPLETE, FileState.STAGED})
UNCHECKED = "unchecked"  # in the JSON report's states: in _incoming by the listing, not yet looked at


ATOMIC_LANE = "collections"  # written by `wsp collections fetch`: renamed into place only when complete


class VersionStatus(StrEnum):
    READY = "ready"  # complete, would be (or was) ingested
    INGESTED = "ingested"
    SEALED = "already-sealed"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    SKIPPED = "skipped"
    YIELDED = "yielded"  # stopped after max_seconds to let other ingests run; the next run goes on


@dataclass(frozen=True, slots=True)
class Target:
    source_id: str
    version: str
    name: str
    uris: tuple[str, ...]
    lane: str
    checksum: Checksum | None
    size: int | None
    meta: Mapping[str, object]

    @property
    def relpath(self) -> str:
        """Where the file goes in the generation: ``upstream/<name>``, or ``meta.relpath`` (catalogs)."""
        rel = str(self.meta.get("relpath") or "")
        if rel and not rel.startswith("/") and ".." not in rel.split("/"):
            return rel
        return f"upstream/{self.name}"

    @property
    def is_kiwix_metalink(self) -> bool:
        return self.checksum is None and any(u.endswith(".meta4") for u in self.uris)

    @property
    def kiwix_file_url(self) -> str | None:
        meta4 = next((u for u in self.uris if u.endswith(".meta4")), None)
        return meta4.removesuffix(".meta4") if meta4 else None


def _plan_targets(path: Path) -> list[Target]:
    """One plan's targets, read with the NAS's brief refusals tried again. A plan removed after the
    folder was listed is no plan: a bulk lane removes an older version's plan with the folder it
    emptied, and one gone between the listing and the read failed the daily manual sync, which plans
    every source's files (2026-11-01)."""
    try:
        return nasretry.retrying(f"read {path.name}", lambda: load_targets(path))
    except FileNotFoundError:
        return []


def load_targets(path: Path) -> list[Target]:
    raw = cast(list[Mapping[str, Any]], json.loads(path.read_text(encoding="utf-8")))
    out: list[Target] = []
    for item in raw:
        ck = item.get("checksum")
        checksum = None
        if isinstance(ck, list) and len(cast(list[object], ck)) == 2:
            algo, hexdigest = (str(x) for x in cast(list[object], ck))
            checksum = Checksum(ALGORITHMS.get(algo.lower(), algo.lower()), hexdigest.lower())
        size = item.get("size")
        out.append(
            Target(
                source_id=str(item["source_id"]),
                version=str(item["version"]),
                name=str(item["name"]),
                uris=tuple(str(u) for u in cast(list[object], item.get("uris") or [])),
                lane=str(item.get("lane", "")),
                checksum=checksum,
                size=int(size) if isinstance(size, int) else None,
                meta=cast(Mapping[str, object], item.get("meta") or {}),
            )
        )
    return out


@dataclass
class FilePlan:
    target: Target
    path: Path  # in _incoming
    state: FileState
    checksums: tuple[Checksum, ...] = ()
    note: str = ""
    # COMPLETE by the folder's listing only (there, no control file beside it): its size and its
    # settle time are checked when its turn to be adopted comes (:meth:`Ingestor._classify`).
    deferred: bool = False
    # STAGED under its own name, with no ``.adopting`` leftover beside it and no incoming copy.
    staged_whole: bool = False

    @property
    def verifiable(self) -> bool:
        return bool(self.checksums)


@dataclass
class VersionPlan:
    source_id: str
    generation_id: str
    versions: tuple[str, ...]  # incoming version folders it draws from
    files: list[FilePlan] = field(default_factory=list[FilePlan])
    status: VersionStatus = VersionStatus.INCOMPLETE
    reason: str = ""
    ignored: int = 0  # files in the folders that are not in the plan (.meta4, .aria2, ...)
    promoted: bool = False

    def count(self, *states: FileState) -> int:
        return sum(f.state in states for f in self.files)

    def checked(self) -> list[FilePlan]:
        """The files that are staged, or in ``_incoming`` and found complete by a look at them (not
        the ``deferred`` ones, which only a listing has seen): what the reports call done."""
        return [f for f in self.files if f.state in DONE_STATES and not f.deferred]

    @property
    def complete(self) -> bool:
        return bool(self.files) and all(f.state in DONE_STATES for f in self.files)

    @property
    def bytes(self) -> int:
        return sum(f.target.size or 0 for f in self.files)

    def to_json(self) -> dict[str, object]:
        # A waiting file whose size and settle time were left for its turn (``deferred``) is not
        # reported "complete": nothing has checked it. It has its own count, "unchecked".
        unchecked = sum(f.deferred for f in self.files)
        states = {s.value: self.count(s) for s in FileState}
        states[FileState.COMPLETE.value] -= unchecked
        states[UNCHECKED] = unchecked
        return {
            "source_id": self.source_id,
            "generation_id": self.generation_id,
            "versions": list(self.versions),
            "status": self.status.value,
            "reason": self.reason,
            "files": len(self.files),
            "states": {name: n for name, n in states.items() if n},
            "verifiable": sum(f.verifiable for f in self.checked()),
            "unverifiable": sum(not f.verifiable for f in self.checked()),
            "planned_bytes": self.bytes,
            "ignored_files": self.ignored,
            "promoted": self.promoted,
        }


@dataclass
class IngestReport:
    dry_run: bool
    versions: list[VersionPlan] = field(default_factory=list[VersionPlan])
    notes: list[str] = field(default_factory=list[str])

    def to_json(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "versions": [v.to_json() for v in self.versions],
            "notes": self.notes,
        }


def generation_id_for(version: str) -> str:
    """Upstream version label -> generation id: dates become ISO ``YYYY-MM-DD`` (matching the adapters)."""
    if m := _YYYYMMDD.match(version):
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if m := _YYMMDD.match(version):
        return f"20{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return version


def rsync_running(proc: Path = Path("/proc")) -> bool:
    for entry in proc.iterdir() if proc.is_dir() else ():
        if entry.name.isdigit():
            try:
                if (entry / "comm").read_text(encoding="utf-8").strip() == "rsync":
                    return True
            except OSError:
                continue
    return False


def _is_bundle(spec: SourceSpec) -> bool:
    if spec.adapter != "kiwix-opds":
        return False
    try:
        return not Selector.from_spec(spec).single_book
    except ValueError:
        return False


@dataclass(slots=True)
class _Incoming:
    """One incoming version folder, listed once: which planned names are there, which have an aria2
    control file beside them, and how many other files there are."""

    present: set[str] = field(default_factory=set[str])
    downloading: set[str] = field(default_factory=set[str])
    ignored: int = 0
    # Planned names that a directory lists in another form (:func:`_fold`), as a file or as a control
    # file: the listing cannot say which planned file that is, so the share is asked by name.
    twins: set[str] = field(default_factory=set[str])


def _fold(name: str) -> str:
    """One form for the names a case-insensitive share takes for the same file (``Doc.pdf`` and
    ``doc.pdf``; a composed and a decomposed accent)."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", name).casefold())


def _scan_incoming(folder: Path, prefix: str, wanted: set[str], found: _Incoming, *, count: bool) -> None:
    """One directory of an incoming version folder into ``found``. ``wanted``: the planned names in
    it, without ``prefix`` (the directory's path inside the version folder, ``""`` or ``meta/``).
    ``count``: other regular files are counted as ignored. No such directory: nothing is there."""
    folded: dict[str, list[str]] | None = None
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                name = entry.name
                control = name.endswith(CONTROL_SUFFIX) and name.removesuffix(CONTROL_SUFFIX) in wanted
                if control:
                    found.downloading.add(prefix + name.removesuffix(CONTROL_SUFFIX))
                if name in wanted:
                    found.present.add(prefix + name if prefix else name)
                    continue
                if not control:
                    if folded is None:
                        folded = {}
                        for planned in wanted:
                            folded.setdefault(_fold(planned), []).append(planned)
                    other = _fold(name)
                    for form in (other, other.removesuffix(CONTROL_SUFFIX)):
                        found.twins.update(prefix + planned for planned in folded.get(form, ()))
                if count and entry.is_file():
                    found.ignored += 1
    except (FileNotFoundError, NotADirectoryError):
        return


def _list_incoming(folder: Path, names: set[str]) -> _Incoming:
    """``folder`` read once, and once each of its directories that the plan has names in (a
    collection's catalog is ``meta/documents.jsonl``): no call per file, the entry type comes with
    the listing. Only planned names are kept, so the memory is the plan's, whatever else is there.

    A name with a ``/`` is not in the folder's own listing. Left out, a catalog once staged was never
    looked for in ``_incoming`` again: one that came back was sealed over, and one fetched after the
    seal was not the failure it is for every other file (2026-12-02 second review).

    The share answers to a name whatever its case: a copy fetched again as ``Doc.pdf`` is, for the
    share, the planned ``doc.pdf``, and a listing compared by exact name would call it an unplanned
    file and the planned one absent (2026-12-02 review). So an entry that is not a planned name is
    folded and compared with the folded planned names of its directory (made once per directory, and
    only when such an entry exists: a folder of nothing but planned names costs no second table).
    Only the last part of a name is compared with a listing: its directories are opened by the
    plan's own spelling, which is asking the share by name.

    Other files are counted (``ignored``) in the folder itself only, as before."""
    nested = {n for n in names if "/" in n}
    flat = names - nested if nested else names
    by_dir: dict[str, set[str]] = {}
    for name in nested:
        parent, _, last = name.rpartition("/")
        by_dir.setdefault(parent, set()).add(last)

    def read() -> _Incoming:
        found = _Incoming()
        _scan_incoming(folder, "", flat, found, count=True)
        for parent, wanted in by_dir.items():
            _scan_incoming(folder / parent, parent + "/", wanted, found, count=False)
        return found

    return nasretry.retrying(f"list {folder.parent.name}/{folder.name}", read)


def _list_files(folder: Path) -> set[str] | None:
    """The names of the regular files in ``folder``, read once; ``None`` when there is no such folder."""

    def read() -> set[str] | None:
        try:
            with os.scandir(folder) as entries:
                return {entry.name for entry in entries if entry.is_file()}
        except (FileNotFoundError, NotADirectoryError):
            return None

    return nasretry.retrying(f"list {folder.name}", read)


def _record_answers(entry: ManifestEntry, checksums: Sequence[Checksum]) -> bool:
    """Whether every checksum the plan gives now was verified against the recorded bytes when they
    were adopted, or is their recorded SHA-256/BLAKE3 (the rule of ``wsp_vault.vault.staged_entry``,
    without its call to the share for the file's size: the seal checks every recorded size)."""
    ours = {"sha256": entry.sha256, "blake3": entry.blake3}
    verified = {(c.algorithm, c.hexdigest) for c in entry.upstream}
    for c in checksums:
        algorithm, digest = normalize_algorithm(c.algorithm), c.hexdigest.strip().lower()
        if (algorithm, digest) not in verified and ours.get(algorithm) != digest:
            return False
    return True


class Ingestor:
    def __init__(
        self,
        vault: FileVault,
        specs: Sequence[SourceSpec],
        *,
        fetcher: Fetcher | None = None,
        out: TextIO | None = None,
        settle_seconds: float = 120.0,
        now: Callable[[], float] = time.time,
        rsync_check: Callable[[], bool] = rsync_running,
        user_agent: str = "Whisipedia ingest",
        arxiv_state_dir: Path | None = None,
        hash_workers: int = 4,
        max_seconds: float | None = None,
        alert: Callable[[str, str], None] | None = None,
        defer_docs: bool = False,
    ) -> None:
        self.vault = vault
        # README/CATALOG: written at the end of a run that changed the vault, or (defer_docs) left to
        # the caller, who sees docs_due and writes them once the ingest lock is released
        # (wsp_cli.ops.cmd_ingest): the pass reads every manifest of the vault.
        self.defer_docs = defer_docs
        self.docs_due = False
        self.specs = {s.id: s for s in specs}
        self.fetcher = fetcher
        self.out = out
        self.settle_seconds = settle_seconds
        self.now = now
        self.rsync_check = rsync_check
        self.user_agent = user_agent
        self.incoming = vault.root / "_incoming"
        self.arxiv_state_dir = arxiv_state_dir if arxiv_state_dir is not None else default_arxiv_state_dir()
        self.hash_workers = hash_workers
        # One ingest holds the machine's ingest lock: a version of 22,000 files held it for hours while
        # every lane's ingest waited (2026-10-21). With max_seconds an ingest stops after the file in
        # hand once that long has passed (adoption resumes; the seal comes when all are in).
        self.max_seconds = max_seconds
        # alert(key, message): opens an alert for something only a person can settle (an arXiv chunk
        # given up on); :func:`config_alert` makes one on the orchestrator's alerts. None: the progress
        # line and the plan's reason are all there is.
        self.alert = alert
        self._started = time.monotonic()
        # Whether this run has handed a file to the vault: the one file a slice takes whatever the
        # clock says (:meth:`_adopt_all`) is one per run, not one per version.
        self._handed = False

    def _say(self, text: str) -> None:
        PROGRESS.info(text)  # the run log has every progress line, timestamped
        if self.out is not None:
            self.out.write(text + "\n")
            self.out.flush()

    # --- planning (read-only) ------------------------------------------------------------------

    def plan(
        self, source_id: str | None = None, version: str | None = None, *, lazy: bool = False
    ) -> IngestReport:
        """Read-only plan. ``version`` (with ``source_id``): only that incoming version folder, the
        one a lane just fetched; other versions of the source are neither reported nor touched, so
        one stuck version cannot fail them (audit 2026-10-12, H3). ``lazy`` (an ingest that goes on
        to adopt): a version an earlier run began adopting has the size and settle checks of its
        remaining files left for :meth:`_adopt_all` (see :meth:`_classify`)."""
        if version is not None and source_id is None:
            raise ValueError("a version needs its source")
        report = IngestReport(dry_run=True)
        targets_path = self.incoming / PLANS_DIR / TARGETS_FILE
        extra_plans = sorted((self.incoming / PLANS_DIR / TARGETS_DIR).glob("*.json"))
        targets: list[Target] = []
        for path in ([targets_path] if targets_path.is_file() else []) + extra_plans:
            targets += [
                t
                for t in _plan_targets(path)
                if source_id in (None, t.source_id) and version in (None, t.version)
            ]
        if not targets_path.is_file() and not extra_plans:
            report.notes.append(f"no download plan at {targets_path}")
        elif version is not None and not targets:
            report.notes.append(f"{source_id}/{version}: nothing planned (no download plan names it)")
        groups: dict[tuple[str, str], list[Target]] = {}
        for t in targets:
            spec = self.specs.get(t.source_id)
            key = (t.source_id, "*" if spec is not None and _is_bundle(spec) else t.version)
            groups.setdefault(key, []).append(t)
        # Not ``version``: the loop variable shadowed the parameter, so the checks below (arXiv, the
        # unplanned folders) ran for the last group's version (2026-10-26 review).
        for (sid, group_version), group in sorted(groups.items()):
            report.versions.append(self._plan_group(sid, group_version, group, lazy=lazy))
        planned_dirs = {(t.source_id, t.version) for t in targets}
        if self.incoming.is_dir():
            for src in sorted(p for p in self.incoming.iterdir() if p.is_dir() and p.name != PLANS_DIR):
                if source_id not in (None, src.name):
                    continue
                for ver in sorted(p for p in src.iterdir() if p.is_dir()):
                    if version not in (None, ver.name):
                        continue
                    if (
                        (src.name, ver.name) not in planned_dirs
                        and not (src.name == MIRROR_SOURCE and ver.name == MIRROR_DIR)
                        and src.name != ARXIV_SOURCE
                    ):
                        report.notes.append(f"{src.name}/{ver.name}: folder has no entries in targets.json")
        if source_id in (None, ARXIV_SOURCE) and version is None and ARXIV_SOURCE in self.specs:
            arxiv_root = self.incoming / ARXIV_SOURCE
            report.versions.extend(plan_arxiv(self.vault, arxiv_root, self.arxiv_state_dir))
        return report

    def _plan_group(self, sid: str, version: str, group: list[Target], *, lazy: bool = False) -> VersionPlan:
        versions = tuple(sorted({t.version for t in group}))
        spec = self.specs.get(sid)
        if version == "*":
            dated = [v for v in versions if _DATED.match(generation_id_for(v))]
            gid = generation_id_for(max(dated)) if dated else versions[-1]
        else:
            gid = generation_id_for(version)
        vp = VersionPlan(sid, gid, versions)
        names = {t.name for t in group}
        listed = {v: _list_incoming(self.incoming / sid / v, names) for v in versions}
        vp.ignored = sum(found.ignored for found in listed.values())
        if spec is None:
            vp.status, vp.reason = VersionStatus.SKIPPED, "source is not in the registry"
            self._classify(vp, group, listed, staged_dir=None)
            return vp
        if spec.status is SourceStatus.EXCLUDED:
            vp.status, vp.reason = VersionStatus.SKIPPED, "source is excluded"
            return vp
        if gid == "latest":
            gid = self._latest_generation(group)
            vp.generation_id = gid
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", gid) or gid == "unknown":
            vp.status, vp.reason = VersionStatus.SKIPPED, f"cannot derive a generation id from {version!r}"
            self._classify(vp, group, listed, staged_dir=None)
            return vp
        lib = self.vault.library_path(sid, gid)
        if (lib / "MANIFEST.json").is_file():
            vp.status = VersionStatus.SEALED
            self._classify(vp, group, listed, staged_dir=lib)
            # Every state but these two is of a file that is in _incoming (from the listing; one
            # ``exists`` per planned file of every sealed version cost a call to the share each).
            leftovers = sum(f.state not in (FileState.MISSING, FileState.STAGED) for f in vp.files)
            if leftovers:
                # Adoption renames files out of _incoming, so a file still there after the seal was
                # fetched again for a sealed version: it was never ingested (2026-10-12 audit, CA-15).
                vp.status = VersionStatus.FAILED
                vp.reason = (
                    f"{leftovers} file(s) in _incoming were fetched after {gid} was sealed and are not "
                    f"ingested; fetch again under a new version (wsp collections fetch picks one)"
                )
            return vp
        self._classify(vp, group, listed, staged_dir=self.vault.staging_path(sid, gid), lazy=lazy)
        if vp.complete:
            vp.status = VersionStatus.READY
        else:
            waiting = len(vp.files) - vp.count(*DONE_STATES)
            vp.reason = f"{waiting} of {len(vp.files)} file(s) not complete"
        return vp

    def _path(self, t: Target) -> Path:
        return self.incoming / t.source_id / t.version / t.name

    def _latest_generation(self, group: Sequence[Target]) -> str:
        mtimes = [p.stat().st_mtime for t in group if (p := self._path(t)).is_file()]
        if not mtimes:
            return "latest"
        return datetime.fromtimestamp(max(mtimes), UTC).strftime("%Y-%m-%d")

    def _classify(
        self,
        vp: VersionPlan,
        group: Sequence[Target],
        listed: Mapping[str, _Incoming],
        *,
        staged_dir: Path | None,
        lazy: bool = False,
    ) -> None:
        """The state of every planned file, from one listing per directory (``listed``: the incoming
        version folders; the staging directories are listed here, once each, when a file is not in
        ``_incoming``) and a call to the share only for the files that need one.

        Every planned file used to cost two to five calls to the share, in every slice, before the
        first new file: its ``stat`` and its control file's in ``_incoming``, the staged name and its
        ``.adopting`` name, and three more in the vault's ``adopt_many`` (the incoming path, the
        ``.adopting`` name, the staged size). text-creation-partnership ``2026-11-10.a`` (48,915
        files, 5.1 hours of adoption in all) took 171 one-hour slices, 134 of which adopted nothing,
        the first four with nothing staged yet; a resumed slice of cia-reading-room ``b0035`` spent
        482 s on its 10,048 recorded files before 65 s on the 163 new ones (2026-12-02). On the share
        a ``stat`` of a name that is there took 6.6 ms and of one that is not 74 ms, and an adopted
        file is asked for by two names that are not; listing all 48,914 names of a folder took 7.3 s.

        * In ``_incoming`` by the listing, a control file beside it: DOWNLOADING, as before.
        * In ``_incoming`` by the listing: one ``stat`` for its size and settle time
          (:meth:`_state`). ``lazy``, and an earlier run began adopting this version (something of
          it is staged): the ``stat`` is left for the moment the file is adopted (``deferred``), so a
          slice pays for the files it adopts, not for those still waiting. A version nothing of
          which is staged is checked whole, as before: adoption does not begin while a file is
          short or still being written.
        * Not in ``_incoming``, staged by the listing: STAGED, without a call (``staged_whole``
          unless its ``.adopting`` name is listed: an adoption stopped while hashing, ERA5 2025's
          precipitation, 2026-10-21, which the vault finishes).
        * In neither listing: asked for by name as before (:meth:`_state`, then the staged names),
          so a file removed from staging after it was adopted is MISSING: the version is not
          complete and nothing is sealed.
        * Listed in ``_incoming`` in another form than the plan's (``_Incoming.twins``: another
          case, another Unicode form; the share answers to both): asked for by name before anything
          else, and the share's answer stands, as it did when every file was asked for. Without
          this a copy fetched again as ``Doc.pdf`` beside a staged ``doc.pdf`` was "not in
          ``_incoming``": the staged bytes were taken as adopted and sealed, the new copy left
          behind (2026-12-02 review).

        What a listing is believed for: that a name is there; and that a planned name is not in
        ``_incoming``, only when the folder lists no other form of it and the staging listing has
        it. A name the share lists in a form this cannot fold onto the plan's (a mapped character)
        is still asked for when it is in no listing, but not when its staged name is listed.

        The sealed generation's directories are listed too (``staged_dir`` the library path): its
        report's staged and missing counts stay what they were, for one call per directory.
        """
        files: list[FilePlan] = []
        pending: list[FilePlan] = []  # in _incoming, no control file: the size and settle check is due
        folders = {v: self.incoming / vp.source_id / v for v in listed}
        staged_lists: dict[str, set[str] | None] = {}  # by the directory's path inside the generation
        resumed = False
        for t in group:
            path = folders[t.version] / t.name if t.version in folders else self._path(t)
            checksums = (t.checksum,) if t.checksum is not None else ()
            found = listed.get(t.version)
            if found is not None and t.name in found.twins:
                state, note = self._state(t, path)  # the share's answer, whatever the listing shows
                if state is not FileState.MISSING:
                    files.append(FilePlan(t, path, state, checksums, note))
                    continue
            elif found is not None and t.name in found.present:
                if t.name in found.downloading:
                    files.append(
                        FilePlan(t, path, FileState.DOWNLOADING, checksums, "aria2 control file present")
                    )
                else:
                    files.append(FilePlan(t, path, FileState.COMPLETE, checksums))
                    pending.append(files[-1])
                continue
            there: set[str] | None = None
            if staged_dir is not None:
                # The staged name as a string: no path object is made for it (one is, above, for
                # the incoming name, which the plan keeps). This loop runs in every slice.
                parent, _, name = t.relpath.rpartition("/")
                if parent not in staged_lists:
                    staged_lists[parent] = _list_files(staged_dir / parent)
                there = staged_lists[parent]
                moving = name + ADOPTING_SUFFIX
                if there is not None and (name in there or moving in there):
                    resumed = True
                    files.append(
                        FilePlan(t, path, FileState.STAGED, checksums, staged_whole=moving not in there)
                    )
                    continue
            # In no listing. The share is asked for this one name, as it was for every name.
            state, note = self._state(t, path)
            f = FilePlan(t, path, state, checksums, note)
            # ``there`` is None with no staging directory at all (the share's answer for the
            # directory's own name): nothing is staged in it, and nothing is asked.
            if state is FileState.MISSING and staged_dir is not None and there is not None:
                staged = staged_dir / t.relpath
                whole = staged.is_file()
                half = staged.with_name(staged.name + ADOPTING_SUFFIX).is_file()
                if whole or half:
                    resumed = True
                    f.state, f.staged_whole = FileState.STAGED, whole and not half
            files.append(f)
        for f in pending:
            if lazy and resumed:
                f.deferred = True
            else:
                f.state, f.note = self._state(f.target, f.path, downloading=False)
        vp.files = files

    def _state(self, t: Target, path: Path, *, downloading: bool | None = None) -> tuple[FileState, str]:
        """The state of one incoming file, asked of the share. ``downloading``: what the folder's
        listing said of its control file; ``None`` asks for that too."""
        try:
            st = path.stat()
        except FileNotFoundError:
            return FileState.MISSING, ""
        if downloading is None:
            downloading = path.with_name(path.name + CONTROL_SUFFIX).exists()
        if downloading:
            return FileState.DOWNLOADING, "aria2 control file present"
        if t.size is not None and st.st_size != t.size:
            return FileState.SIZE_MISMATCH, f"{st.st_size} of {t.size} bytes"
        if t.lane != ATOMIC_LANE and self.now() - st.st_mtime < self.settle_seconds:
            return FileState.SETTLING, "modified moments ago"
        return FileState.COMPLETE, ""

    # --- checksums -----------------------------------------------------------------------------

    def resolve_checksums(self, vp: VersionPlan) -> None:
        """Fill in Kiwix ``.zim.sha256`` digests for complete metalink items (needs a fetcher)."""
        spec = self.specs.get(vp.source_id)
        todo = [
            f for f in vp.files if not f.checksums and f.target.is_kiwix_metalink and f.state in DONE_STATES
        ]
        if spec is None or not todo:
            return
        # Kiwix's .sha256 files saved by the owner (or recorded from the vault) first: Kiwix's own host
        # refuses robots since 2026-10, so a fetched .sha256 is no longer the way (review split item).
        dirs = checksum_dirs()
        for f in todo:
            url = f.target.kiwix_file_url
            digest = saved_checksum(url.rsplit("/", 1)[-1], dirs) if url else None
            if digest is not None:
                f.checksums = (Checksum("sha256", digest),)
        todo = [f for f in todo if not f.checksums]
        if not todo:
            return
        if self.fetcher is None:
            for f in todo:
                f.note = "offline: Kiwix .sha256 not fetched"
            return
        adapter = KiwixOpdsAdapter()
        with tempfile.TemporaryDirectory(prefix="wsp-ingest-") as tmp:
            ctx = Ctx(source=spec, fetcher=self.fetcher, workdir=Path(tmp), user_agent=self.user_agent)
            for f in todo:
                url = f.target.kiwix_file_url
                f.checksums = adapter.upstream_checksums(ctx, url) if url else ()
                if not f.checksums:
                    f.note = "Kiwix publishes no .sha256 for this file"

    # --- execution -----------------------------------------------------------------------------

    def run(
        self, *, source_id: str | None = None, version: str | None = None, dry_run: bool = False
    ) -> IngestReport:
        report = self.plan(source_id, version, lazy=not dry_run)
        report.dry_run = dry_run
        changed = False
        promoted: dict[str, set[str]] = {}  # per source: generations ever promoted (ledger read once)
        unread: dict[str, OSError] = {}  # per source: the ledger was refused past its retries this run
        for vp in report.versions:
            if any(v.status is VersionStatus.YIELDED for v in report.versions):
                break  # out of time: the rest waits for the next run
            if vp.status is VersionStatus.SEALED and not dry_run and not isinstance(vp, ArxivSnapshotPlan):
                # Sealed by a run that failed after the seal (a ledger write the share refused): its
                # promotion never came, and a rerun saw only "sealed" (2026-10-29 spot check).
                try:
                    never = not self._promoted_before(vp.source_id, vp.generation_id, promoted, unread)
                except OSError as exc:  # the share refused the ledger past the retries: this one waits
                    vp.status, vp.reason = (
                        VersionStatus.FAILED,
                        f"ledger not read: {type(exc).__name__}: {exc}",
                    )
                    self._say(f"{vp.source_id}/{vp.generation_id}: FAILED {vp.reason}")
                    continue
                if never and self.vault.promote_if_newer(vp.source_id, vp.generation_id):
                    vp.promoted = changed = True
                    self._say(f"{vp.source_id}/{vp.generation_id}: sealed earlier; promoted now")
                continue
            if vp.status is VersionStatus.READY:
                if isinstance(vp, ArxivSnapshotPlan):
                    if not dry_run:
                        changed |= self._ingest_arxiv(vp)
                    continue
                self.resolve_checksums(vp)
                if not dry_run:
                    with diag.phase(
                        "ingest-version", source=vp.source_id, generation=vp.generation_id
                    ) as info:
                        changed |= self._ingest(vp)
                        info.update(status=vp.status.value, files=len(vp.files), bytes=vp.bytes)
        if not dry_run and changed:
            self._library_docs()
        return report

    def _library_docs(self) -> None:
        if self.defer_docs:
            self.docs_due = True
            return
        with diag.phase("library-docs"):
            write_library_docs(self.vault, list(self.specs.values()))

    def _promoted_before(
        self, sid: str, gid: str, seen: dict[str, set[str]], unread: dict[str, OSError]
    ) -> bool:
        """Whether ``gid`` was ever current (a rollback stands: it is not promoted again). The current
        pointers and :data:`PROMOTED_NAME` first; the whole ledger only when they do not name it, read
        once per source and run, tried again when the share refuses. Every sealed version a run
        planned read the 212 MB ledger, with no retry, while the ingest lock was held: 73 times for
        ``--source era5-daily``, and one refusal ended the run before its pending version (2026-11-04
        trawl)."""
        if gid in self.vault.promoted_before(sid, ledger=False):
            return True
        if sid not in seen:
            # A ledger refused past its retries is not waited for again per sealed version, under the
            # lock; the cheap pointer check above is still made for each (it may answer).
            if sid in unread:
                raise unread[sid]
            try:
                seen[sid] = nasretry.retrying(
                    f"read the ledger for {sid}", lambda: self.vault.promoted_before(sid)
                )
            except OSError as exc:
                unread[sid] = exc
                raise
        return gid in seen[sid]

    def _ingest(self, vp: VersionPlan) -> bool:
        sid, gid = vp.source_id, vp.generation_id
        spec = self.specs[sid]
        self._say(f"{sid}/{gid}: adopting {len(vp.files)} file(s)")
        try:
            if not self._adopt_all(vp):
                return False
            with diag.phase("seal", source=sid, generation=gid):
                gen = self.vault.seal(sid, gid, parity_percent=10 if spec.irreplaceable else None)
        except (IntegrityError, VaultError, OSError) as exc:
            vp.status, vp.reason = VersionStatus.FAILED, f"{type(exc).__name__}: {exc}"
            self._say(f"  FAILED: {vp.reason} (files left in place)")
            return False
        vp.status = VersionStatus.INGESTED
        vp.promoted = self._maybe_promote(gen)
        if self.vault.ledger is not None:
            self.vault.ledger.append(
                "ingest.adopted",
                f"{sid}/{gid}",
                {
                    "incoming_versions": list(vp.versions),
                    "files": len(vp.files),
                    "verified": sum(f.verifiable for f in vp.files),
                    "unverifiable": [f.target.name for f in vp.files if not f.verifiable],
                    "promoted": vp.promoted,
                },
            )
        return True

    def _adopt_all(self, vp: VersionPlan) -> bool:
        """Adopt every file of ``vp`` into staging; ``False`` when ``max_seconds`` ran out first, or
        when a file whose check was left for now (:meth:`_classify`) is not complete after all.

        One :meth:`FileVault.adopt_many` call (one thread, so files are read one at a time as
        before): the staging record is read once per run and rewritten in batches. Each
        :meth:`FileVault.adopt` read the whole record twice and rewrote it per new file; a resumed
        slice of crs-reports (7.9 MB record, 18,257 entries) spent 0.46 s per file only to skip what
        it had, and aozora's slices re-checked recorded files for an hour and added none (2026-11-05
        deep dive).

        **What an earlier run adopted is not handed to the vault again.** Handing it over cost three
        calls to the share per file (48 ms a file on 2026-12-02; see :meth:`_classify` for the
        figures), all spent before the first new file. A file is taken as adopted, without a call,
        only when all of this holds:

        * the staging record names it. The vault writes an entry only after it has hashed the file
          in staging, verified it and published it under its name, and writes the record whole (a
          temporary, then a rename), so no entry is ever of bytes that were not verified. The
          record lives in the staging directory it describes: there is no second journal that
          could disagree with it;
        * this run's listing of its staging directory has its name, and no ``.adopting`` name
          beside it (``staged_whole``);
        * it is not in ``_incoming`` (a copy that came back is hashed against the staged one);
        * the record's entry answers every checksum the plan gives now (:func:`_record_answers`).

        Any other file goes to the vault as before, which decides by its own checks: a file
        published but not recorded (a run killed between the rename and the next write of the
        record, at most :data:`ADOPT_FLUSH_FILES` files or :data:`ADOPT_FLUSH_SECONDS`) is hashed
        again and recorded; an ``.adopting`` leftover is finished. Two things the vault checked
        per file and per slice are now checked once, at the seal, which was already making both
        checks and signs nothing that fails them (``FileVault._write_manifest``): that every
        recorded file is in staging (and nothing unrecorded is), and that each still has its
        recorded size. A recorded file removed between slices is seen sooner than that, by the
        listing: it is MISSING in the plan and the version is not offered for adoption at all.
        Two states the seal does not cover, both left by a seal that signed and then stopped. A
        signed manifest already in staging beside the record, which it takes as it is: the sizes are
        asked for here then (:meth:`_check_sizes_under_a_manifest`). And a signed manifest in staging
        with the record gone (the seal removed it and was refused the move to the library): nothing
        is recorded, so every file goes to the vault, which hashes it again and records what it
        finds. A file cut short in between fails there when the plan gives a checksum for it; with
        none, the short bytes are recorded, the old manifest no longer matches the record, and a new
        one is written and signed over them. That one is older than the listings (the same before
        f03718a) and is left open.

        Files are taken in order of cost: new ones, then recorded ones whose incoming copy came back
        (both copies hashed). A verified file replaces a different one staged by an interrupted
        ingest of the same version (re-fetched since: the plan is the newer truth, H2); the vault
        refuses unverifiable bytes that would replace staged ones either way. The share refused for
        a moment (ECONNABORTED, EAGAIN): the vault retries the file, and the whole call is tried
        again (recorded files are skipped; a NARA partition of 401 files failed on one, and its lane
        fetched it all again, 2026-10-28).

        A ``deferred`` file has its size and settle time checked here, just before the vault takes
        it. One that fails stops the adoption there: the version is INCOMPLETE (exit 4), what was
        adopted stays recorded, and the next run checks that file again. A file stays ``deferred``
        until the vault reports it adopted, and what ``todo`` found is kept per try of the call:
        the first version cleared the mark on the file that failed, the share refused the record's
        last write, the call was tried again and handed the short file over unchecked; with no
        checksum in the plan it was adopted (2026-12-02 second review). A deferred file that is
        gone is handed over all the same: the vault knows whether it adopted it in the try before,
        and fails on a file that is nowhere.

        **A run's first file is taken whatever the clock says** (one per run, across its versions:
        ``--max-seconds 0`` over six one-file versions ingested all six when it was one per
        version): ``max_seconds`` is looked at from the second file on. A version nothing of which
        is staged is checked whole by the plan, one ``stat`` per file, on the slice's own clock: at
        7 ms each, some 514,000 files are the whole hour, the slice yielded before its first file,
        nothing was staged, and the next slice began the same way, for ever (2026-12-02 review).
        With one file adopted and recorded the next slice is a resumed one, whose plan is the
        listings."""
        sid, gid = vp.source_id, vp.generation_id
        staging = self.vault.staging_path(sid, gid)
        record = nasretry.retrying(f"read the staging record of {sid}/{gid}", lambda: read_staging(staging))

        def adopted(f: FilePlan) -> bool:
            entry = record.get(f.target.relpath)
            return (
                entry is not None
                and f.state is FileState.STAGED
                and f.staged_whole
                and _record_answers(entry, f.checksums)
            )

        taken: list[FilePlan] = []  # adopted by an earlier run: not handed to the vault again
        rest: list[FilePlan] = []
        for f in vp.files:
            (taken if adopted(f) else rest).append(f)
        known = len(taken)
        rest.sort(key=lambda f: 2 if f.target.relpath in record else 1)  # stable: plan order within
        by_rel = {f.target.relpath: f for f in rest}
        stopped = False
        unready: list[tuple[FilePlan, FileState, str]] = []  # at most one: where this try stopped
        skipped: set[str] = set()  # a set: the call may be tried again
        last = time.monotonic()

        def todo() -> Iterator[tuple[Path, str, Sequence[Checksum]]]:
            nonlocal stopped
            # Each try of the call starts clean: nothing a try before it found is taken for granted.
            stopped = False
            unready.clear()
            for f in rest:
                late = self.max_seconds is not None and time.monotonic() - self._started > self.max_seconds
                if late and self._handed:
                    stopped = True
                    return
                if f.deferred:
                    state, note = self._state(f.target, f.path)
                    if state not in (FileState.COMPLETE, FileState.MISSING):
                        unready.append((f, state, note))
                        return
                self._handed = True
                yield f.path, f.target.relpath, f.checksums

        def done(rel: str, adopted: bool) -> None:
            nonlocal last
            f = by_rel[rel]
            f.state, f.deferred = FileState.STAGED, False
            now = time.monotonic()
            if adopted:
                how = "verified" if f.verifiable else "unverifiable"
                self._say(f"  {f.target.name}: {how} ({now - last:.1f}s)")
            else:
                skipped.add(rel)
            last = now

        if rest:
            nasretry.retrying(
                f"adopt {sid}/{gid}",
                lambda: self.vault.adopt_many(
                    sid,
                    gid,
                    todo(),
                    workers=1,
                    flush_every=ADOPT_FLUSH_FILES,
                    flush_seconds=ADOPT_FLUSH_SECONDS,
                    replace_staged=True,
                    on_file=done,
                ),
            )
        if known or skipped:
            self._say(f"  {known + len(skipped)} file(s) adopted by an earlier run, unchanged")
        if unready:
            f, f.state, f.note = unready[0]
            f.deferred = False  # looked at, and reported as what it is
            why = f"{f.target.name}: {f.state.value}" + (f" ({f.note})" if f.note else "")
            vp.status, vp.reason = VersionStatus.INCOMPLETE, f"{why}; the files before it are adopted"
            self._say(f"  stopped at {vp.reason}; run again when it is complete")
            return False
        if stopped:
            vp.status, vp.reason = VersionStatus.YIELDED, f"stopped after {self.max_seconds:.0f} s"
            self._say(f"  yielded after {self.max_seconds:.0f} s; run again to continue")
            return False
        if taken:
            self._check_sizes_under_a_manifest(staging, taken, record)
        return True

    def _check_sizes_under_a_manifest(
        self, staging: Path, taken: Sequence[FilePlan], record: Mapping[str, ManifestEntry]
    ) -> None:
        """The recorded size of every file in ``taken`` (adopted by an earlier run, not handed to the
        vault by this one), asked of the share, when staging already holds a ``MANIFEST.json``.

        The seal checks every recorded size only when it writes the manifest. A seal that stopped
        after signing, with the staging record still there (the share refused the record's removal,
        the last step; or the run was killed before it), leaves a manifest the next seal takes as it
        is when it lists the recorded files with the recorded digests: no size is asked for again
        (``FileVault._staged_manifest_current``). The vault's per-file check in ``adopt_many`` stood
        in front of that seal in every run; without it a file cut short in between was sealed under
        a manifest that gives its old size (2026-12-02 verification). One call for the manifest's
        name per sealing run of a resumed version, and one per file only in that state. Each call is
        tried again by itself when the share refuses it: a refusal at the last file does not ask for
        every size before it again."""
        what = f"check the staged sizes of {staging.parent.name}/{staging.name}"
        if not nasretry.retrying(what, (staging / MANIFEST_NAME).exists):
            return
        for f in taken:
            rel = f.target.relpath
            staged = staging / rel
            if nasretry.retrying(what, lambda staged=staged: staged.stat().st_size) != record[rel].size:
                raise VaultError(f"{rel}: size changed since ingest")

    def _ingest_arxiv(self, vp: ArxivSnapshotPlan) -> bool:
        """Seal every ready chunk of an arXiv snapshot as its own part generation."""
        sid = vp.source_id
        sealed = 0
        for chunk in vp.chunks:
            if chunk.state is not ChunkState.READY:
                continue
            gid = chunk.generation_id
            started = time.monotonic()
            manifest = vp.snapshot_dir / "manifests" / f"{chunk.name}.jsonl"
            items: list[tuple[Path, str, Sequence[Checksum]]] = []
            taken: set[str] = set()  # relpaths adopt_many reported as staged

            def staged(rel: str, _adopted: bool, taken: set[str] = taken) -> None:
                taken.add(rel)

            try:
                items = list(chunk.items(vp.snapshot_dir))
                self.vault.stage(sid, gid)
                n = self.vault.adopt_many(sid, gid, items, workers=self.hash_workers, on_file=staged)
                self.vault.adopt(sid, gid, manifest, f"upstream/manifests/{manifest.name}")
                self.vault.seal(sid, gid)
            except (IntegrityError, VaultError, OSError, ValueError) as exc:
                if isinstance(exc, IntegrityError) and self._arxiv_redo(vp, chunk, items, taken):
                    continue  # one damaged PDF: asked for again or given up on; the other chunks go on
                chunk.state = ChunkState.FAILED
                chunk.note = f"{chunk.name}: {type(exc).__name__}: {exc}"
                vp.status, vp.reason = VersionStatus.FAILED, chunk.note
                self._say(f"  {sid}/{gid}: FAILED {vp.reason} (files left in place)")
                break
            chunk.state = ChunkState.SEALED
            sealed += 1
            self._say(f"  {sid}/{gid}: {n} files verified and sealed ({time.monotonic() - started:.1f}s)")
            self._arxiv_redo_settled(vp, chunk)
            if self.vault.ledger is not None:
                self.vault.ledger.append(
                    "ingest.adopted",
                    f"{sid}/{gid}",
                    {"incoming_versions": [vp.snapshot], "chunk": chunk.name, "files": n, "promoted": False},
                )
        failed = vp.status is VersionStatus.FAILED
        vp.refresh()
        if failed or any(c.state is ChunkState.FAILED for c in vp.chunks):
            # Also when chunks after the failing one are still ready, and when the failed chunk was
            # given up on by an earlier run (the plan shows it FAILED): never "ingested", exit 0.
            vp.status = VersionStatus.FAILED
        elif not any(c.state is ChunkState.REDO for c in vp.chunks):
            vp.status = VersionStatus.INGESTED  # a redo pending: not done (refresh says incomplete)
        return sealed > 0

    def _arxiv_redo(
        self,
        vp: ArxivSnapshotPlan,
        chunk: ArxivChunk,
        items: Sequence[tuple[Path, str, Sequence[Checksum]]],
        taken: set[str],
    ) -> bool:
        """After an IntegrityError in ``chunk``: when the cause is one incoming PDF whose bytes do not
        match the manifest's MD5, ask the pull for that file again (or give up on the chunk at the
        cap) and return True. False for every other cause: the caller fails the chunk as before.

        Only that cause is cured by a download. The vault raises IntegrityError elsewhere too (a
        read-back that disagrees with a fetch, an ``expected`` digest, staged bytes that no longer
        match their record at the seal, a file already staged whose bytes went bad): there the
        incoming file is fine or absent, and fetching it again would loop for nothing (2026-11-10
        review). So the cause is not read from the message: the failing file is the first one
        ``adopt_many`` did not report (it reports in order and stops at the first failure; the vault
        has renamed it back to its place), and its MD5 is computed here, once.

        The files before it stay adopted and recorded; when the chunk is offered again they are
        skipped without a read, the fetched file and the rest are adopted, and the part is sealed.

        The redo is of the one file. The chunk is never handed back to the pull: its adopted files
        are gone from ``_incoming``, and a pull that listed the chunk again would fetch them all a
        second time."""
        sid, gid = vp.source_id, chunk.generation_id
        culprit = next((it for it in items if it[1] not in taken), None)
        if culprit is None:
            return False
        path, relpath, checksums = culprit
        want = next((c.hexdigest for c in checksums if c.algorithm == "md5"), None)
        rel = relpath.removeprefix("upstream/")  # the manifest's path: pdf/<archive>/<yymm>/<file>
        tries, nth, why = 0, 0, ""
        try:
            if want is None or path.is_symlink() or not path.is_file() or _md5_of(path) == want:
                return False
            entries = read_arxiv_redo(self.arxiv_state_dir, vp.snapshot)
            before = entries.get(rel)
            if before is not None:
                base, tries = before.base, before.tries + 1
            else:
                # No line (the first failure, or the owner removed a given-up line to try again): the
                # numbering goes on after the pull's records of this path, so an old "fetched" line
                # can never answer the new request (2026-11-13 review: it did, the plan offered a
                # chunk whose file was moved aside, and every run failed on the missing file).
                refetched = read_arxiv_refetched(self.arxiv_state_dir, vp.snapshot)
                base = max((t for p, t in refetched if p == rel), default=0)
                tries = base + 1
            nth = tries - base
            if nth >= ARXIV_REDO_TRIES:
                why = (
                    f"{rel} failed its MD5 {nth} times, fetched again in between; given up "
                    f"(file left in place; to try again, remove its line from "
                    f"{arxiv_redo_file(self.arxiv_state_dir, vp.snapshot)})"
                )
                entries[rel] = ArxivRedo(chunk.name, rel, tries, failed=True, reason=why, base=base)
                write_arxiv_redo(self.arxiv_state_dir, vp.snapshot, entries)
            else:
                # Recorded first, moved second: a run killed in between leaves a damaged file in place
                # that the pull moves aside itself; the other order would leave a file missing with
                # nothing asking for it.
                entries[rel] = ArxivRedo(chunk.name, rel, tries, base=base)
                write_arxiv_redo(self.arxiv_state_dir, vp.snapshot, entries)
        except OSError as exc:
            self._say(f"  {sid}/{gid}: {rel} not queued for a redo ({type(exc).__name__}: {exc})")
            return False
        if nth >= ARXIV_REDO_TRIES:
            chunk.state, chunk.note = ChunkState.FAILED, f"{chunk.name}: {why}"
            vp.status, vp.reason = VersionStatus.FAILED, chunk.note
            self._say(f"  {sid}/{gid}: FAILED {chunk.note}")
            if self.alert is not None:
                try:
                    self.alert(
                        f"ingest:{sid}:{vp.snapshot}:{chunk.name}", f"arXiv {vp.snapshot}, chunk {chunk.note}"
                    )
                except (
                    Exception
                ) as exc:  # the cap is recorded; an alert store in trouble must not end the run
                    self._say(f"  {sid}/{gid}: alert not raised ({type(exc).__name__}: {exc})")
            return True
        where = "left in place (the pull moves it aside)"
        try:
            where = f"moved to {_move_damaged(vp.snapshot_dir, rel, tries).relative_to(vp.snapshot_dir)}"
        except OSError as exc:
            where += f": {type(exc).__name__}: {exc}"
        chunk.state, chunk.redo_files = ChunkState.REDO, 1
        chunk.note = f"{chunk.name}: redo pending (1 file, try {nth} of {ARXIV_REDO_TRIES})"
        self._say(
            f"  {sid}/{gid}: {rel} does not match its MD5 (try {nth} of {ARXIV_REDO_TRIES}); {where}; "
            "redo pending: the pull fetches this one file again"
        )
        return True

    def _arxiv_redo_settled(self, vp: ArxivSnapshotPlan, chunk: ArxivChunk) -> None:
        """A sealed chunk needs its redo lines no longer (never worth failing a sealed chunk for)."""
        try:
            entries = read_arxiv_redo(self.arxiv_state_dir, vp.snapshot)
            kept = {k: e for k, e in entries.items() if e.chunk != chunk.name}
            if len(kept) != len(entries):
                write_arxiv_redo(self.arxiv_state_dir, vp.snapshot, kept)
        except OSError as exc:
            self._say(f"  {vp.source_id}/{chunk.generation_id}: redo lines not cleared ({exc})")

    def _maybe_promote(self, gen: Generation) -> bool:
        """Promote unless a newer generation is current (for a partitioned source, ADR-0010: a newer
        generation *of the same partition*): an older backfill must not replace it. Natural order
        (``-r10`` after ``-r4``), checked under the pointer lock with the write (audit 2026-10-12, M3).
        """
        return self.vault.promote_if_newer(gen.source_id, gen.generation_id)

    # --- rsync mirror (Gutenberg) --------------------------------------------------------------

    def ingest_mirror(self, *, dry_run: bool) -> VersionPlan:
        root = self.incoming / MIRROR_SOURCE / MIRROR_DIR
        gid = datetime.now(UTC).strftime("%Y-%m-%d")
        vp = VersionPlan(MIRROR_SOURCE, gid, (MIRROR_DIR,))
        if MIRROR_SOURCE not in self.specs:
            vp.status, vp.reason = VersionStatus.SKIPPED, "source is not in the registry"
            return vp
        if not root.is_dir():
            vp.status, vp.reason = VersionStatus.SKIPPED, f"no mirror at {root}"
            return vp
        if self.rsync_check():
            vp.status, vp.reason = VersionStatus.SKIPPED, "an rsync process is running"
            return vp
        files = sorted(_walk_files(root))
        vp.files = [
            FilePlan(
                Target(MIRROR_SOURCE, MIRROR_DIR, p.name, (), "rsync", None, None, {}), p, FileState.COMPLETE
            )
            for p in files
        ]
        if (self.vault.library_path(MIRROR_SOURCE, gid) / "MANIFEST.json").is_file():
            vp.status = VersionStatus.SEALED
            return vp
        vp.status = VersionStatus.READY
        if dry_run:
            return vp
        try:
            self.vault.stage(MIRROR_SOURCE, gid)
            for i, f in enumerate(vp.files, start=1):
                rel = f.path.relative_to(root).as_posix()
                self.vault.ingest(MIRROR_SOURCE, gid, f.path, f"upstream/{rel}")  # copy: keep the mirror
                if i % 1000 == 0:
                    self._say(f"  {i:,}/{len(vp.files):,} files")
            gen = self.vault.seal(MIRROR_SOURCE, gid)
        except (IntegrityError, VaultError, OSError) as exc:
            vp.status, vp.reason = VersionStatus.FAILED, f"{type(exc).__name__}: {exc}"
            return vp
        vp.status = VersionStatus.INGESTED
        vp.promoted = self._maybe_promote(gen)
        self._library_docs()
        return vp


# --- arXiv PDF mirror ------------------------------------------------------------------------------


def default_arxiv_state_dir() -> Path:
    """Where ``tools/arxiv_pull.py`` records finished chunks (local disk, never the NAS)."""
    if env := os.environ.get("WSP_ARXIV_STATE_DIR"):
        return Path(env)
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "whisipedia" / "arxiv"


class ChunkState(StrEnum):
    READY = "ready"
    SEALED = "sealed"
    IN_PROGRESS = "in-progress"
    REDO = "redo-pending"  # a damaged PDF was asked for again; not offered until the pull has fetched it
    FAILED = "failed"


# --- arXiv redo: one damaged PDF of a finished chunk, fetched again by the pull ---------------------
#
# Two files beside ``done-<snapshot>.txt``, each with ONE writer. The pull runs for days and keeps
# what it read; a single file that both sides rewrote would lose an ingest's entry to the pull's
# rewrite from its older view (2026-11-10 review). So neither side ever writes the other's file:
#
# * ``redo-<snapshot>.jsonl``: only ``wsp ingest`` writes it (the whole file, tmp + rename, and only
#   one ingest runs at a time: the ingest lock). One line per file:
#   ``{"chunk", "path", "tries", "failed", "reason"}``. ``tries`` counts the times the file failed its
#   MD5 at adoption; ``failed`` is set at :data:`ARXIV_REDO_TRIES` and nothing is fetched after it.
# * ``refetched-<snapshot>.jsonl``: only ``tools/arxiv_pull.py`` writes it, by appending
#   ``{"path", "tries"}`` once the file is back in ``pdf/`` and matches the manifest's MD5.
#
# An entry is open (the chunk "redo pending") while no refetched line has its path AND its tries, so
# a second failure of the same file (tries 2) is open again without anyone editing the other file.

ARXIV_REDO_TRIES = 3  # the same file failing its MD5 this many times fails the chunk for good
ARXIV_DAMAGED_DIR = "_damaged"  # under the snapshot folder, outside pdf/: no manifest path reaches it


@dataclass(frozen=True, slots=True)
class ArxivRedo:
    chunk: str
    path: str  # the manifest's path, pdf/<archive>/<yymm>/<file>
    tries: int  # the request's number; the pull answers (path, tries)
    failed: bool = False
    reason: str = ""
    base: int = 0  # tries before this count began (a line the owner removed to try again)


def arxiv_redo_file(state_dir: Path, snapshot: str) -> Path:
    return state_dir / f"redo-{snapshot}.jsonl"


def arxiv_refetched_file(state_dir: Path, snapshot: str) -> Path:
    return state_dir / f"refetched-{snapshot}.jsonl"


def _state_lines(path: Path) -> Iterator[Mapping[str, Any]]:
    """The JSON objects of a state file. A missing file is empty; a line that does not parse (an append
    cut short, an edit by hand) is skipped: the plan of every source must not fail on it."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            yield cast(Mapping[str, Any], item)


def read_arxiv_redo(state_dir: Path, snapshot: str) -> dict[str, ArxivRedo]:
    """Ingest's redo entries of a snapshot, by manifest path."""
    out: dict[str, ArxivRedo] = {}
    for item in _state_lines(arxiv_redo_file(state_dir, snapshot)):
        chunk, path, tries = item.get("chunk"), item.get("path"), item.get("tries")
        if isinstance(chunk, str) and isinstance(path, str) and isinstance(tries, int):
            base = item.get("base")
            out[path] = ArxivRedo(
                chunk,
                path,
                tries,
                bool(item.get("failed")),
                str(item.get("reason") or ""),
                base if isinstance(base, int) else 0,
            )
    return out


def write_arxiv_redo(state_dir: Path, snapshot: str, entries: Mapping[str, ArxivRedo]) -> None:
    """Replace the redo file as a whole (tmp, fsync, rename): the pull reads the old or the new one."""
    state_dir.mkdir(parents=True, exist_ok=True)
    target = arxiv_redo_file(state_dir, snapshot)
    tmp = target.with_name(target.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for e in entries.values():
            row = {"chunk": e.chunk, "path": e.path, "tries": e.tries, "failed": e.failed, "reason": e.reason}
            if e.base:
                row["base"] = e.base
            fh.write(json.dumps(row) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


def read_arxiv_refetched(state_dir: Path, snapshot: str) -> set[tuple[str, int]]:
    """``(path, tries)`` of every redo the pull has fetched again and checked."""
    out: set[tuple[str, int]] = set()
    for item in _state_lines(arxiv_refetched_file(state_dir, snapshot)):
        path, tries = item.get("path"), item.get("tries")
        if isinstance(path, str) and isinstance(tries, int):
            out.add((path, tries))
    return out


def _md5_of(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as fh:
        while block := fh.read(8 << 20):
            digest.update(block)
    return digest.hexdigest()


def _move_damaged(snapshot_dir: Path, rel: str, tries: int) -> Path:
    """Move a damaged PDF to ``_damaged/<archive>/<yymm>/<file>.try<N>`` (never deleted: the bytes show
    what the share did to it). Not under ``pdf/`` and not named ``*.pdf``."""
    first = aside = snapshot_dir / ARXIV_DAMAGED_DIR / f"{rel.removeprefix('pdf/')}.try{tries}"
    n = 1
    while aside.exists():  # a rename would replace it: every damaged copy keeps a name of its own
        n += 1
        aside = first.with_name(f"{first.name}.{n}")
    aside.parent.mkdir(parents=True, exist_ok=True)
    os.rename(snapshot_dir / rel, aside)
    return aside


def config_alert(cfg: Mapping[str, Any]) -> Callable[[str, str], None]:
    """``alert(key, message)`` for :class:`Ingestor` on the orchestrator's alerts (the store and sinks
    ``wsp alerts raise`` uses; a warning; nothing when there is no state DB)."""

    def alert(key: str, message: str) -> None:
        from wsp_cli.notify import _alerter  # pyright: ignore[reportPrivateUsage]
        from wsp_orchestrator.alerts import Alert, Severity

        pair = _alerter(cfg)
        if pair is None:
            return
        alerter, store = pair
        try:
            alerter.raise_(Alert(key, Severity.WARNING, message))
        finally:
            store.close()

    return alert


@dataclass
class ArxivChunk:
    name: str  # <archive>-<yymm>
    generation_id: str
    state: ChunkState
    files: int = 0
    bytes: int = 0
    manifest: Path | None = None  # in _incoming, or already staged after an interrupted run
    redo_files: int = 0  # PDFs asked for again that the pull has not fetched yet
    note: str = ""  # why it failed or waits; shown in the plan's reason

    def items(self, snapshot_dir: Path) -> Iterator[tuple[Path, str, Sequence[Checksum]]]:
        """``(incoming path, relpath, [md5])`` for every manifest entry."""
        if self.manifest is None:
            return
        for path, _size, md5 in read_chunk_manifest(self.manifest):
            yield snapshot_dir / path, f"upstream/{path}", (Checksum("md5", md5),)


def read_chunk_manifest(path: Path) -> list[tuple[str, int, str]]:
    """``(path, size, md5)`` of a chunk manifest; paths must stay under ``pdf/``."""
    out: list[tuple[str, int, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = cast(Mapping[str, Any], json.loads(line))
        rel = str(item["path"])
        if not rel.startswith("pdf/") or ".." in rel.split("/"):
            raise ValueError(f"{path.name}: unsafe path {rel!r}")
        out.append((rel, int(item["size"]), str(item["md5"]).lower()))
    return out


_CHUNK_FILE_STATE = {
    ChunkState.SEALED: FileState.STAGED,
    ChunkState.READY: FileState.COMPLETE,
    ChunkState.IN_PROGRESS: FileState.DOWNLOADING,
    ChunkState.REDO: FileState.DOWNLOADING,
    ChunkState.FAILED: FileState.COMPLETE,
}


@dataclass
class ArxivSnapshotPlan(VersionPlan):
    """One arXiv snapshot folder. Its rows ("files") are chunks; each becomes a part generation."""

    snapshot_dir: Path = field(default_factory=Path)
    snapshot: str = ""
    chunks: list[ArxivChunk] = field(default_factory=list[ArxivChunk])

    def refresh(self) -> None:
        self.files = [
            FilePlan(
                Target(self.source_id, self.snapshot, c.name, (), "arxiv-pull", None, c.bytes or None, {}),
                self.snapshot_dir / "manifests" / f"{c.name}.jsonl",
                _CHUNK_FILE_STATE[c.state],
                (Checksum("md5", "per-file"),),  # every PDF is checked against the manifest's MD5
            )
            for c in self.chunks
        ]
        count = {s: sum(c.state is s for c in self.chunks) for s in ChunkState}
        ready = [c for c in self.chunks if c.state is ChunkState.READY]
        self.reason = (
            f"chunks: {count[ChunkState.SEALED]} sealed, {len(ready)} ready "
            f"({sum(c.files for c in ready):,} PDFs, {sum(c.bytes for c in ready) / 1e9:.1f} GB), "
            f"{count[ChunkState.IN_PROGRESS]} in progress, {count[ChunkState.FAILED]} failed"
        )
        redo = [c for c in self.chunks if c.state is ChunkState.REDO]
        if redo:
            self.reason += f", {len(redo)} redo pending ({sum(c.redo_files for c in redo)} file(s))"
        # Why a chunk failed or waits (the counts alone hid it); a few, the line is one table cell
        notes = [c.note for c in self.chunks if c.note and c.state in (ChunkState.FAILED, ChunkState.REDO)]
        if notes:
            more = f" (+{len(notes) - 3} more)" if len(notes) > 3 else ""
            self.reason += "; " + "; ".join(notes[:3]) + more
        if ready:
            self.status = VersionStatus.READY
        elif count[ChunkState.FAILED]:
            self.status = VersionStatus.FAILED
        elif self.chunks and not count[ChunkState.IN_PROGRESS] and not redo:
            self.status = VersionStatus.SEALED
        else:
            self.status = VersionStatus.INCOMPLETE


def _chunk_complete_on_disk(snapshot_dir: Path, manifest: Path) -> bool:
    """Readiness without pull state: every entry present with its size, no aria2 control file."""
    for rel, size, _md5 in read_chunk_manifest(manifest):
        path = snapshot_dir / rel
        try:
            if path.stat().st_size != size or path.with_name(path.name + CONTROL_SUFFIX).exists():
                return False
        except FileNotFoundError:
            return False
    return True


def plan_arxiv(vault: FileVault, root: Path, state_dir: Path) -> list[ArxivSnapshotPlan]:
    """Read-only plan of every arXiv snapshot under ``_incoming/arxiv`` (see the module docstring)."""
    plans: list[ArxivSnapshotPlan] = []
    if not root.is_dir():
        return plans
    parts = [g.generation_id for g in vault.generations(ARXIV_SOURCE)]
    for snap in sorted(p for p in root.iterdir() if p.is_dir()):
        manifests = snap / "manifests"
        done_file = state_dir / f"done-{snap.name}.txt"
        done = set(done_file.read_text(encoding="utf-8").split()) if done_file.is_file() else None
        redo: dict[str, list[ArxivRedo]] = {}
        for entry in read_arxiv_redo(state_dir, snap.name).values():
            redo.setdefault(entry.chunk, []).append(entry)
        refetched = read_arxiv_refetched(state_dir, snap.name) if redo else set[tuple[str, int]]()
        prefix = f"{snap.name}.pdf."
        names = {p.stem for p in manifests.glob("*.jsonl")} if manifests.is_dir() else set[str]()
        names |= {g.removeprefix(prefix) for g in parts if g.startswith(prefix)}
        vp = ArxivSnapshotPlan(ARXIV_SOURCE, snap.name, (snap.name,), snapshot_dir=snap, snapshot=snap.name)
        for name in sorted(names):
            gid = prefix + name
            manifest = manifests / f"{name}.jsonl"
            staged = vault.staging_path(ARXIV_SOURCE, gid) / "upstream" / "manifests" / f"{name}.jsonl"
            if (vault.library_path(ARXIV_SOURCE, gid) / "MANIFEST.json").is_file():
                vp.chunks.append(ArxivChunk(name, gid, ChunkState.SEALED))
            elif staged.is_file():  # interrupted after the manifest was adopted: finish it
                entries = read_chunk_manifest(staged)
                size = sum(e[1] for e in entries)
                vp.chunks.append(ArxivChunk(name, gid, ChunkState.READY, len(entries), size, staged))
            elif not manifest.is_file():
                vp.chunks.append(ArxivChunk(name, gid, ChunkState.IN_PROGRESS))
            elif given_up := [e for e in redo.get(name, []) if e.failed]:
                # Given up on (ARXIV_REDO_TRIES): shown as failed, never offered again by itself
                note = f"{name}: {given_up[0].reason or 'given up on ' + given_up[0].path}"
                vp.chunks.append(ArxivChunk(name, gid, ChunkState.FAILED, note=note))
            elif waiting := [e for e in redo.get(name, []) if (e.path, e.tries) not in refetched]:
                # Not offered until the pull has the file back: adopting now would fail on the gap
                note = f"{name}: redo pending ({len(waiting)} file(s), the pull fetches them again)"
                vp.chunks.append(ArxivChunk(name, gid, ChunkState.REDO, redo_files=len(waiting), note=note))
            elif (name in done) if done is not None else _chunk_complete_on_disk(snap, manifest):
                entries = read_chunk_manifest(manifest)
                size = sum(e[1] for e in entries)
                vp.chunks.append(ArxivChunk(name, gid, ChunkState.READY, len(entries), size, manifest))
            else:
                vp.chunks.append(ArxivChunk(name, gid, ChunkState.IN_PROGRESS))
        vp.refresh()
        if done is None:
            vp.reason += "; no pull state file, files checked on disk"
        plans.append(vp)
    return plans


def _walk_files(root: Path) -> Iterator[Path]:
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            path = Path(dirpath) / name
            if path.is_file() and not path.is_symlink() and not name.endswith(".partial"):
                yield path


def render(report: IngestReport, out: TextIO) -> None:
    """Human summary: one line per source generation, then notes."""
    mode = "DRY RUN (nothing changed)" if report.dry_run else "ingest"
    out.write(f"wsp ingest: {mode}\n")
    header = (
        f"{'source':<24} {'generation':<12} {'status':<14} {'files':>5} {'done':>5} {'dl':>4} "
        f"{'miss':>5} {'verif.':>6} {'unverif.':>8}  note\n"
    )
    out.write(header)
    for vp in report.versions:
        checked = vp.checked()
        done = len(checked)
        waiting = vp.count(FileState.DOWNLOADING, FileState.SIZE_MISMATCH, FileState.SETTLING)
        missing = vp.count(FileState.MISSING)
        verif = sum(f.verifiable for f in checked)
        unverif = done - verif
        note = vp.reason
        unchecked = sum(f.deferred for f in vp.files)
        if unchecked:  # in _incoming by the listing; not "done": nothing has looked at them yet
            note = (note + "; " if note else "") + f"{unchecked} waiting, not looked at yet"
        if vp.promoted:
            note = (note + "; " if note else "") + "promoted"
        out.write(
            f"{vp.source_id:<24} {vp.generation_id:<12} {vp.status.value:<14} {len(vp.files):>5} {done:>5} "
            f"{waiting:>4} {missing:>5} {verif:>6} {unverif:>8}  {note}\n"
        )
    for note in report.notes:
        out.write(f"note: {note}\n")
