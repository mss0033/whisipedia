"""``wsp doctor``: is this machine ready to run the library? A 90s-style system check report.

Only reads: it never writes to the vault (the signing key may be *looked at*, never created).
Each check is ``OK``, ``WARN`` or ``FAIL``. Exit codes: 1 when a check fails; with ``--require NAME``
(repeatable), 1 when one of the named checks is not ``OK`` (a warning counts: the caller asked for that
check to pass), and 2 when a name is not a check at all (a typo must not pass silently).
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, TextIO, cast

from wsp_cli import bootstrap
from wsp_cli.service import UNITS, Runner, systemctl

CHECK_NAMES = (
    "config",
    "registry",
    "vault",
    "index",
    "disk",
    "readahead",
    "aria2",
    "par2",
    "services",
    "key",
    "ledger",
    "orchestrator",
    "integrity",
)  # in report order; each is a method of Doctor

PLACEHOLDER = "/path/to/"
GB = 10**9


class Level(StrEnum):
    OK = "OK"
    WARN = "WARN"
    FAIL = "FAIL"


@dataclass(frozen=True, slots=True)
class Check:
    name: str  # stable id for --require: config, registry, vault, index, disk, aria2, par2, ...
    title: str
    level: Level
    detail: str


def _which_version(exe: str, args: Sequence[str]) -> str | None:
    path = shutil.which(exe)
    if path is None:
        return None
    try:
        out = subprocess.run([path, *args], capture_output=True, text=True, timeout=10, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return path
    first = (out.stdout or out.stderr).strip().splitlines()
    return first[0] if first else path


READ_AHEAD_MAX_KB = 1024
"""Above this, a memory-mapped index pays the read-ahead on every random page fault: WSL's virtual
disks come up at 8192 KB and a cold search read 8-11 GB (2026-10-13); 256 KB is the installed value
(``deploy/udev/60-whisipedia-readahead.rules``)."""


def _read_ahead_kb(path: Path, *, sysfs: Path = Path("/sys"), st_dev: int | None = None) -> int | None:
    """The read-ahead of the disk holding ``path`` (a partition's is its disk's), or None when sysfs
    does not say (another OS, a network mount, a device without a queue)."""
    try:
        dev = os.stat(path).st_dev if st_dev is None else st_dev
        node = (sysfs / "dev" / "block" / f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)
        for candidate in (node, node.parent):
            setting = candidate / "queue" / "read_ahead_kb"
            if setting.is_file():
                return int(setting.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return None


def _free(path: Path) -> tuple[int, int] | None:
    try:
        du = shutil.disk_usage(path)
    except OSError:
        return None
    return du.free, du.total


def alert_standing(alerts: Sequence[Mapping[str, Any]], now: datetime) -> tuple[Level, str]:
    """What the open alerts mean for ``wsp doctor``: FAIL with any critical one, WARN with any
    warning the owner has not acknowledged, else OK. So the report is OK when nothing new is wrong:
    what the owner set aside until a date (``wsp alerts ack``) and what is only information are
    counted in the text and do not set the level. An acknowledgement that ended (its date, another
    text, a higher severity) counts again, and a critical alert cannot be acknowledged at all
    (:func:`wsp_orchestrator.alerts.ack_state`). An alert of a severity nobody knows counts as critical."""
    from wsp_cli.notify import age_days
    from wsp_orchestrator.alerts import ack_state

    if not alerts:
        return Level.OK, "no open alerts"
    acked = [a for a in alerts if ack_state(a, now) == "active"]
    live = [a for a in alerts if ack_state(a, now) != "active"]
    by: dict[str, int] = {}
    for a in live:
        # A severity nobody knows ("CRITICAL", "error", NULL) is read as the worst, not the least.
        word = str(a.get("severity") or "").strip().lower()
        severity = word if word in ("info", "warning") else "critical"
        by[severity] = by.get(severity, 0) + 1
    level = Level.FAIL if by.get("critical") else Level.WARN if by.get("warning") else Level.OK
    parts = [", ".join(f"{n} {s}" for s, n in sorted(by.items())) or "nothing new"]
    if acked:
        parts.append(f"{len(acked)} acknowledged")
    old = sorted((a for a in live if age_days(a, now) >= 7), key=lambda a: -age_days(a, now))
    if old:
        names = ", ".join(f"{a.get('key', '?')} {age_days(a, now)} d" for a in old[:3])
        parts.append(f"open 7 days or more: {len(old)} (oldest {names})")
    return level, "; ".join(parts)


def _one_line(text: str) -> str:
    return " ".join(text.split())[:80]


class Doctor:
    def __init__(
        self,
        cfg: Mapping[str, Any],
        lay: bootstrap.Layout,
        *,
        run: Runner = systemctl,
        which: Callable[[str, Sequence[str]], str | None] = _which_version,
    ) -> None:
        self.cfg = cfg
        self.lay = lay
        self.run = run
        self.which = which
        self.paths = bootstrap.paths(cfg)

    def checks(self, only: Sequence[str] | None = None) -> list[Check]:
        steps = self.steps()
        known = {name for name, _ in steps}
        out: list[Check] = [
            Check(name, name, Level.FAIL, f"no such check; known: {', '.join(n for n, _ in steps)}")
            for name in dict.fromkeys(only or ())
            if name not in known
        ]
        for name, step in steps:
            if only and name not in only:
                continue
            try:
                out.append(step())
            except Exception as exc:  # a broken check is a finding, not a crash
                out.append(Check(name, name.title(), Level.FAIL, f"{type(exc).__name__}: {exc}"))
        return out

    def steps(self) -> list[tuple[str, Callable[[], Check]]]:
        return [(name, cast(Callable[[], Check], getattr(self, name))) for name in CHECK_NAMES]

    # --- checks ---

    def config(self) -> Check:
        local = self.lay.config_dir / "local.toml"
        root = str(bootstrap.section(self.cfg, "vault").get("root", ""))
        if root.startswith(PLACEHOLDER) or not root:
            return Check("config", "Configuration", Level.FAIL, f"vault.root not set ({local})")
        where = "config/local.toml" if local.is_file() else "defaults + environment (no local.toml)"
        return Check("config", "Configuration", Level.OK, f"loaded from {where}")

    def registry(self) -> Check:
        specs = bootstrap.load_sources(self.cfg, self.lay)
        active = sum(1 for s in specs if s.status.value == "active")
        overlay = bootstrap.overlay_path(self.cfg, self.lay)
        extra = " + local overlay" if overlay.is_file() else ""
        return Check("registry", "Source registry", Level.OK, f"{len(specs)} sources, {active} active{extra}")

    def vault(self) -> Check:
        root = self.paths.vault_root
        if root is None or not root.is_dir():
            return Check(
                "vault", "Vault (NAS)", Level.FAIL, f"{root} is not reachable (is the share mounted?)"
            )
        if not (root / "library").is_dir():
            return Check("vault", "Vault (NAS)", Level.WARN, f"{root} has no library/ yet")
        writable = os.access(root, os.W_OK)
        sources = sum(1 for d in (root / "library").iterdir() if d.is_dir() for _ in d.iterdir())
        level = Level.OK if writable else Level.WARN
        return Check(
            "vault", "Vault (NAS)", level, f"{sources} source shelves{'' if writable else ', READ-ONLY'}"
        )

    def index(self) -> Check:
        root = self.paths.index_root
        if root is None or not root.is_dir():
            return Check("index", "Search index", Level.FAIL, f"{root} does not exist; run `wsp index build`")
        refinery = self.paths.refinery
        refined = len([p for p in refinery.iterdir() if p.is_dir()]) if refinery.is_dir() else 0
        catalog = len(list((root / "catalog").glob("*.json"))) if (root / "catalog").is_dir() else 0
        lexical = (root / "lexical").is_dir()
        level = Level.OK if lexical and refined else Level.WARN
        return Check(
            "index",
            "Search index",
            level,
            f"{refined} refined sources, catalog for {catalog}, lexical {'ok' if lexical else 'missing'}",
        )

    def disk(self) -> Check:
        parts: list[str] = []
        level = Level.OK
        for label, path, minimum in (
            ("vault", self.paths.vault_root, 500 * GB),
            ("index", self.paths.index_root, 50 * GB),
        ):
            if path is None:
                continue
            free = _free(path)
            if free is None:
                continue
            parts.append(f"{label} {free[0] / 1e12:.2f} TB free of {free[1] / 1e12:.1f}")
            if free[0] < minimum or free[0] < 0.05 * free[1]:
                level = Level.WARN
        return Check("disk", "Disk space", level, "; ".join(parts) or "no paths configured")

    def readahead(self) -> Check:
        root = self.paths.index_root
        if root is None or not root.exists():
            return Check("readahead", "Disk read-ahead", Level.OK, "no index root yet")
        kb = _read_ahead_kb(root)
        if kb is None:
            return Check("readahead", "Disk read-ahead", Level.OK, "not reported by sysfs")
        if kb > READ_AHEAD_MAX_KB:
            return Check(
                "readahead",
                "Disk read-ahead",
                Level.WARN,
                f"{kb} KB on the index disk: a cold search reads gigabytes"
                " (docs/runbooks/install-services.md, 'Disk read-ahead')",
            )
        return Check("readahead", "Disk read-ahead", Level.OK, f"{kb} KB on the index disk")

    def aria2(self) -> Check:
        found = self.which("aria2c", ["--version"])
        if found is None:
            return Check(
                "aria2", "aria2c", Level.WARN, "not on PATH (only needed for acquirer.fetcher = 'aria2')"
            )
        return Check("aria2", "aria2c", Level.OK, found)

    def par2(self) -> Check:
        found = self.which("par2", ["--version"])
        if found is None:
            return Check("par2", "par2 (parity)", Level.FAIL, "not on PATH: no bit-rot repair without it")
        scope = bootstrap.section(self.cfg, "vault").get("parity_scope", "all")
        return Check("par2", "par2 (parity)", Level.OK, f"{found}; scope {scope}")

    def services(self) -> Check:
        """Every unit is running, or, for a service a timer starts, is in order between its runs:
        its timer is running and its last run did not fail. Such a service is ``inactive`` most of
        the day by nature, and that used to make this check WARN every day with nothing wrong."""
        states: list[str] = []
        level = Level.OK
        for unit in UNITS:  # the nightly index build too: it was left out, being inactive by day
            name = unit.removeprefix("whisipedia-")
            timer = unit.removesuffix(".service") + ".timer"
            code, msg = self.run(["is-active", unit])
            if code == 127:
                return Check("services", "Services", Level.WARN, "systemctl not available")
            if msg in ("active", "activating"):
                states.append(f"{name}={msg}")
            elif unit.endswith(".service") and timer in UNITS and msg == "inactive":
                _, timer_state = self.run(["is-active", timer])
                code, shown = self.run(["show", unit, "-p", "LoadState", "-p", "Result"])
                props = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
                if timer_state != "active":
                    level = Level.WARN
                    states.append(f"{name}=inactive, its timer {timer_state or 'unknown'}")
                elif code != 0 or props.get("LoadState") != "loaded":
                    # systemd answers Result=success for a unit that does not exist: a service that
                    # was deleted or masked under a timer still running must not read "timer ok".
                    level = Level.WARN
                    states.append(f"{name}=not loaded ({props.get('LoadState') or _one_line(shown) or code})")
                elif props.get("Result") != "success":
                    level = Level.WARN
                    states.append(f"{name}=last run {props.get('Result') or 'unknown'}")
                else:
                    states.append(f"{name}=timer ok")
            else:  # failed, or stopped with nothing to start it
                level = Level.WARN
                states.append(f"{name}={msg or 'unknown'}")
        return Check("services", "Services", level, ", ".join(states))

    def key(self) -> Check:
        vault = bootstrap.section(self.cfg, "vault")
        configured = str(vault.get("signing_key") or "")
        key = (
            Path(configured).expanduser()
            if configured
            else bootstrap.config_home() / bootstrap.SIGNING_KEY_NAME
        )
        if not key.is_file():
            return Check("key", "Signing key", Level.FAIL, f"{key} missing (manifests cannot be verified)")
        mode = key.stat().st_mode & 0o077
        if mode:
            return Check("key", "Signing key", Level.WARN, f"{key.name} is readable by others (chmod 600)")
        published = 0
        if self.paths.vault_root is not None and (self.paths.vault_root / "keys").is_dir():
            published = len(list((self.paths.vault_root / "keys").glob("*.pub")))
        return Check("key", "Signing key", Level.OK, f"{key.name} (0600); {published} public key(s) in vault")

    def ledger(self) -> Check:
        if self.paths.vault_root is None or not (self.paths.vault_root / "ledger").is_dir():
            return Check("ledger", "Ledger", Level.WARN, "no ledger yet")
        from wsp_vault.ledger import JsonlLedger

        signer = bootstrap.load_signer(self.cfg, self.lay, create=False)
        ledger = JsonlLedger(self.paths.vault_root / "ledger", signer)
        problem = ledger.verify_detail(recent_days=2)
        days = len(ledger.day_files())
        if problem:
            return Check("ledger", "Ledger (fast verify)", Level.FAIL, problem)
        return Check(
            "ledger",
            "Ledger (fast verify)",
            Level.OK,
            f"newest {min(2, days)} of {days} day file(s) verified",
        )

    def orchestrator(self) -> Check:
        raw = str(bootstrap.section(self.cfg, "orchestrator").get("state_db") or "")
        state = Path(raw).expanduser() if raw else None
        if state is None or not state.is_file():
            return Check(
                "orchestrator", "Orchestrator state", Level.WARN, "no state DB yet (daemon never ran)"
            )
        with closing(sqlite3.connect(f"file:{state}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            # Every column, by name: a database from before acknowledgements has none of theirs.
            alerts = [dict(r) for r in db.execute("SELECT * FROM alerts WHERE resolved_at IS NULL")]
            jobs = db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('pending','running')").fetchone()[0]
        level, summary = alert_standing(alerts, datetime.now(UTC))
        return Check("orchestrator", "Orchestrator state", level, f"{summary}; {jobs} queued job(s)")

    def integrity(self) -> Check:
        """Source integrity (ADR-0009): provenance coverage, checksum channels, holds, drift."""
        from wsp_cli.integrity import channel_summary, read_integrity_state

        raw = str(bootstrap.section(self.cfg, "orchestrator").get("state_db") or "")
        state = read_integrity_state(Path(raw).expanduser() if raw else None)
        specs = [s for s in bootstrap.load_sources(self.cfg, self.lay) if s.status.value == "active"]
        channels = channel_summary(state, [s.id for s in specs])
        counts: dict[str, int] = {}
        for status in channels.values():
            counts[status] = counts.get(status, 0) + 1
        sealed = with_prov = 0
        root = self.paths.vault_root
        if root is not None and (root / "library").is_dir():
            for manifest in (root / "library").glob("*/*/*/MANIFEST.json"):
                sealed += 1
                with_prov += (manifest.parent / "PROVENANCE.json").is_file()
        parts = [
            f"provenance {with_prov}/{sealed} generation(s)",
            "channels " + (", ".join(f"{n} {k}" for k, n in sorted(counts.items())) or "none"),
            f"{state.pinned_hosts} pinned host(s)",
        ]
        critical = [a for a in state.drift_alerts if a.get("severity") == "critical"]
        drift = [a for a in state.drift_alerts if str(a.get("key", "")).startswith("origin-drift:")]
        if state.held:
            parts.append(
                f"{len(state.held)} held: "
                + ", ".join(f"{h['source_id']}/{h['version']}" for h in state.held)
            )
        if drift:
            parts.append(f"{len(drift)} origin drift alert(s)")
        if critical:
            parts.append(f"{len(critical)} possible compromise(s): runbook held-release")
        level = (
            Level.FAIL
            if critical
            else Level.WARN
            if (state.held or drift or counts.get("mismatch"))
            else Level.OK
        )
        return Check("integrity", "Source integrity", level, "; ".join(parts))


_ICON = {Level.OK: "[ OK ]", Level.WARN: "[WARN]", Level.FAIL: "[FAIL]"}


def render(checks: Sequence[Check], out: TextIO) -> None:
    width = 74
    bar = "+" + "=" * (width - 2) + "+"
    out.write(f"{bar}\n|{'W H I S I P E D I A   S Y S T E M   D O C T O R':^{width - 2}}|\n")
    out.write(f"|{'(c) 1996-style diagnostics -- best viewed at 80x25':^{width - 2}}|\n{bar}\n")
    for c in checks:
        label = f" {c.title} ".ljust(24, ".")
        out.write(f" {_ICON[c.level]} {label} {c.detail}\n")
    fails = sum(c.level is Level.FAIL for c in checks)
    warns = sum(c.level is Level.WARN for c in checks)
    verdict = "ALL SYSTEMS GO" if not fails and not warns else f"{fails} FAILURE(S), {warns} WARNING(S)"
    out.write(f"{bar}\n|{verdict:^{width - 2}}|\n{bar}\n")


def exit_code(checks: Sequence[Check], require: Sequence[str] | None = None) -> int:
    """0 all good; 1 a check failed (with ``require``: a required check is not OK); 2 unknown names."""
    if require:
        if any(name not in CHECK_NAMES for name in require):
            return 2
        return 0 if all(c.level is Level.OK for c in checks if c.name in require) else 1
    return 1 if any(c.level is Level.FAIL for c in checks) else 0
