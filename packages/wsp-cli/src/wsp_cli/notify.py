"""Alerts that reach the owner: Windows notifications from WSL.

Until 2026-10-14 alerts were only stored: 41 were open and nothing told the owner. Two channels now:

* critical alerts show as a Windows notification when they are raised (:class:`WindowsToastSink`,
  at most a few an hour, so a burst cannot flood the screen);
* every morning ``wsp alerts digest --notify`` (whisipedia-digest.timer) sums up what was raised in
  the last day, the trawler's findings included, in one notification.

Notifications go through Windows PowerShell's own app identity, so nothing is installed or
registered on Windows. Off WSL (no ``powershell.exe``) both are quiet no-ops.
"""

from __future__ import annotations

import argparse
import base64
import logging
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO
from xml.sax.saxutils import escape

from wsp_cli import bootstrap
from wsp_orchestrator.alerts import Alert, AlertSink, Severity, ack_state
from wsp_orchestrator.store import ALERT_ACK_MAX as ACK_MAX
from wsp_orchestrator.store import SEVERITY_RANK

log = logging.getLogger("wsp.cli.notify")

POWERSHELL = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
# Windows PowerShell's registered app id: a toast needs one, and this one exists on every Windows.
APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
RANK = {Severity.INFO: 0, Severity.WARNING: 1, Severity.CRITICAL: 2}
TOAST_TIMEOUT = 60.0
GROUP_OVER = 3  # more alerts of one kind than this are one digest line


def toast_script(title: str, body: str) -> str:
    """The PowerShell that shows one notification. The text, escaped for XML, travels base64-encoded:
    PowerShell ends a '...' string at a curly quote as well (2026-10-26 review: an alert quoting
    a curly apostrophe broke the script), and base64 has no quote of any kind."""
    xml = (
        '<toast><visual><binding template="ToastGeneric">'
        f"<text>{escape(title[:120])}</text><text>{escape(body[:600])}</text>"
        "</binding></visual></toast>"
    )
    packed = base64.b64encode(xml.encode("utf-8")).decode("ascii")
    return (
        "$ErrorActionPreference = 'Stop'\n"
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] > $null\n"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
        "ContentType = WindowsRuntime] > $null\n"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        f"$xml.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{packed}')))\n"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}')"
        ".Show([Windows.UI.Notifications.ToastNotification]::new($xml))\n"
    )


def show_toast(
    title: str,
    body: str,
    *,
    powershell: Path = POWERSHELL,
    run: Callable[..., Any] = subprocess.run,
) -> bool:
    """Show a Windows notification; False (logged) when it cannot. Never raises."""
    if not powershell.exists():
        return False
    encoded = base64.b64encode(toast_script(title, body).encode("utf-16-le")).decode("ascii")
    try:
        done = run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            timeout=TOAST_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("notification failed: %s", exc)
        return False
    if done.returncode != 0:
        log.warning("notification failed: exit %s", done.returncode)
        return False
    return True


class WindowsToastSink:
    """An :class:`~wsp_orchestrator.alerts.AlertSink`: alerts of ``min_severity`` or worse as Windows
    notifications, at most ``max_per_hour``, shown from a thread so the daemon never waits on them."""

    def __init__(
        self,
        *,
        min_severity: Severity = Severity.CRITICAL,
        max_per_hour: int = 4,
        show: Callable[[str, str], bool] = show_toast,
        monotonic: Callable[[], float] = time.monotonic,
        background: bool = True,
    ) -> None:
        self.min_severity = min_severity
        self.max_per_hour = max_per_hour
        self._show = show
        self._monotonic = monotonic
        self._background = background
        self._sent: deque[float] = deque()
        self._lock = threading.Lock()

    def deliver(self, alert: Alert) -> None:
        if RANK[alert.severity] < RANK[self.min_severity]:
            return
        now = self._monotonic()
        with self._lock:
            while self._sent and now - self._sent[0] > 3600:
                self._sent.popleft()
            if len(self._sent) >= self.max_per_hour:
                return  # the morning digest still lists it
            self._sent.append(now)
        title = f"Whisipedia: {alert.severity.value} alert"
        if self._background:
            threading.Thread(target=self._show, args=(title, alert.message), daemon=True).start()
        else:
            self._show(title, alert.message)


def alert_sinks(cfg: Mapping[str, Any]) -> list[AlertSink]:
    """The configured sinks (``[alerts]``): a Windows notification sink unless turned off."""
    section = bootstrap.section(cfg, "alerts")
    if not bool(section.get("windows_toast", True)) or not POWERSHELL.exists():
        return []
    return [
        WindowsToastSink(
            min_severity=Severity(str(section.get("toast_min_severity", "critical"))),
            max_per_hour=int(section.get("toast_max_per_hour", 4)),
        )
    ]


OLD_AFTER = timedelta(days=7)
DIGEST_LINES = 50
LINE_MAX = 300  # a digest line; one alert may list a hundred sources


def _kind(alert: Mapping[str, Any]) -> str:
    return str(alert.get("key", "")).split(":", 1)[0]


def _short(text: object, width: int = LINE_MAX) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= width else flat[: width - 1] + "…"


def _group(alert: Mapping[str, Any]) -> str:
    """What a still-open alert is listed under: its kind and, for a key of three parts or more, the
    part after it (``lane:lane-govinfo``, ``job-dead:discover``), so one failing lane's many alerts
    are not the line another lane's alert disappears into."""
    parts = str(alert.get("key", "")).split(":")
    return ":".join(parts[:2]) if len(parts) > 2 else parts[0]


def _severity(alert: Mapping[str, Any]) -> str:
    """The alert's severity as the digest sorts it: "info", "warning", or "critical" for everything
    else. A severity nobody knows ("CRITICAL", "error", NULL: some other writer's row) is read as
    the worst, never as the least; its line shows the word the row holds."""
    word = str(alert.get("severity") or "").strip().lower()
    return word if word in (Severity.INFO.value, Severity.WARNING.value) else Severity.CRITICAL.value


def _label(alert: Mapping[str, Any]) -> str:
    word = str(alert.get("severity"))
    return word if word in SEVERITY_RANK else f"severity {word!r}"


def critical_lines(still: Sequence[Mapping[str, Any]], now: datetime) -> list[str]:
    """A line of its own for every critical alert that is open and was not raised today, oldest first."""
    return [
        f"[{_label(a)}, open {age_days(a, now)} d] {a.get('key', '?')}: {_short(a.get('message', ''))}"
        for a in sorted(still, key=lambda a: (-age_days(a, now), str(a.get("key", ""))))
        if _severity(a) == Severity.CRITICAL.value
    ]


def still_open_lines(still: Sequence[Mapping[str, Any]], now: datetime) -> list[str]:
    """One line for each group of alerts (not critical: :func:`critical_lines`) that are open and
    were not raised today, with their age: the alerts the digest used to show once, on the day they
    were raised (lane-govinfo's appeared on 2026-10-28 and never again, while the lane failed 1,442
    times). The group with the oldest alert first; a group names its three oldest and its newest."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for a in still:
        if _severity(a) != Severity.CRITICAL.value:
            groups.setdefault(_group(a), []).append(a)
    lines: list[str] = []
    for name, group in sorted(groups.items(), key=lambda kv: (-max(age_days(a, now) for a in kv[1]), kv[0])):
        group.sort(key=lambda a: (-age_days(a, now), str(a.get("key", ""))))
        oldest, newest = group[0], group[-1]
        worst = max((str(a.get("severity", "")) for a in group), key=lambda v: SEVERITY_RANK.get(v, 1))
        if len(group) == 1:
            lines.append(
                f"[{worst}, open {age_days(oldest, now)} d] {oldest.get('key', '?')}:"
                f" {_short(oldest.get('message', ''))}"
            )
        else:
            names = ", ".join(str(a.get("key", "?")) for a in group[:3])
            if len(group) > 3:
                names += f", …; newest {newest.get('key', '?')} ({age_days(newest, now)} d)"
            lines.append(
                f"[{worst}, open up to {age_days(oldest, now)} d] {len(group)} alerts of {name}: {names}"
            )
    return lines


def digest_lines(
    alerts: Sequence[Mapping[str, Any]], now: datetime, *, since: timedelta = timedelta(days=1)
) -> tuple[str, list[str]]:
    """(one-line summary, detail lines) of the open alerts: :func:`digest` with its two lists of
    lines as one, those that must be read first."""
    summary, must, rest = digest(alerts, now, since=since)
    return summary, must + rest


def digest(
    alerts: Sequence[Mapping[str, Any]], now: datetime, *, since: timedelta = timedelta(days=1)
) -> tuple[str, list[str], list[str]]:
    """(one-line summary, the lines that must be read, the other lines) of the open alerts.

    Must be read, and never cut by the command: every critical alert, new or old, each on a line of
    its own with its key, and every alert whose acknowledgement ended (named as such every day
    until it is resolved or acknowledged again, not only on the day it ended: a digest that did
    not run that day must not be the end of it). The other lines: the alerts raised since
    ``now - since``, then every other open one by group with its age (:func:`still_open_lines`).

    An acknowledged alert (``wsp alerts ack``, while it holds: :func:`ack_state`) is in neither the
    counts nor the lines, new or old; the summary says how many there are. A critical alert is
    never acknowledged, and a severity nobody knows is read as critical (:func:`_severity`)."""
    cutoff = now - since
    acked = 0
    still: list[Mapping[str, Any]] = []
    for a in alerts:
        if a.get("resolved_at") is not None:
            continue
        if ack_state(a, now) == "active":
            acked += 1
        else:
            still.append(a)
    fresh: list[Mapping[str, Any]] = []
    older: list[Mapping[str, Any]] = []
    for a in still:
        raised = raised_at(a)
        if raised is not None and raised >= cutoff:
            fresh.append(a)
        else:
            older.append(a)  # a row without a readable date as well: it is open, so it is shown
    by = {s: sum(1 for a in fresh if _severity(a) == s.value) for s in Severity}
    open_total = len(still)
    parts = [f"{n} {s.value}" for s, n in sorted(by.items(), key=lambda kv: -RANK[kv[0]]) if n]
    # The open total by kind: 133 of 193 were one burst of job-dead for one known cause, and the
    # bare total said nothing of the other 60 (2026-11-05 deep dive).
    kinds_open: dict[str, int] = {}
    for a in still:
        kinds_open[_kind(a)] = kinds_open.get(_kind(a), 0) + 1
    top = sorted(kinds_open.items(), key=lambda kv: (-kv[1], kv[0]))
    split = (
        " (" + ", ".join(f"{n} {k}" for k, n in top[:3]) + (", …" if len(top) > 3 else "") + ")"
        if open_total > GROUP_OVER and len(top) > 1
        else ""
    )
    # What a notification must not leave out, whatever day it was raised: an open critical, how
    # much has been open for more than a week, an acknowledgement that no longer holds.
    critical = [a for a in still if _severity(a) == Severity.CRITICAL.value]
    aged = [a for a in still if age_days(a, now) >= OLD_AFTER.days]
    ended = sorted(
        (a for a in still if ack_state(a, now) in ("expired", "changed")), key=lambda a: str(a.get("key", ""))
    )
    tail = ""
    if critical:
        tail += f"; {len(critical)} critical open (oldest {max(age_days(a, now) for a in critical)} d)"
    if aged:
        tail += (
            f"; {len(aged)} open for {OLD_AFTER.days} days or more"
            f" (oldest {max(age_days(a, now) for a in aged)} d)"
        )
    if ended:
        tail += f"; {len(ended)} acknowledgement(s) ended"
    if acked:
        tail += f"; {acked} acknowledged"
    totals = f"{open_total} open in all{split}{tail}."
    summary = (
        f"{len(fresh)} new alert(s) in the last day ({', '.join(parts)}); {totals}"
        if fresh
        else f"No new alerts in the last day; {totals}"
    )
    fresh.sort(key=lambda a: str(a.get("key", "")))
    must = [
        f"[{_label(a)}] {a.get('key', '?')}: {_short(a.get('message', ''))}"
        for a in fresh
        if _severity(a) == Severity.CRITICAL.value
    ]
    must.extend(critical_lines(older, now))
    for a in ended:
        why = "its date passed" if ack_state(a, now) == "expired" else "the alert changed or was raised again"
        must.append(f"[ack ended: {why}] {a.get('key', '?')}: {_short(a.get('message', ''))}")
    # Many alerts of one kind (36 "dormant upstream" after a discovery pass) read as one line each
    # would bury the rest: more than GROUP_OVER of a kind become one line naming a few.
    kinds: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for a in sorted(fresh, key=lambda a: -SEVERITY_RANK.get(_severity(a), 1)):
        if _severity(a) != Severity.CRITICAL.value:
            kinds.setdefault((_severity(a), _kind(a)), []).append(a)
    rest: list[str] = []
    for (sev, kind), group in kinds.items():
        if len(group) > GROUP_OVER:
            names = ", ".join(str(a.get("key", "?")).split(":", 1)[-1] for a in group[:3])
            rest.append(f"[{sev}] {len(group)} alerts of kind {kind}: {names}, …")
        else:
            rest.extend(f"[{sev}] {_short(a.get('message', ''))}" for a in group)
    rest.extend(still_open_lines(older, now))
    return summary, must, rest


def _parse(value: object) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None
    return when if when is None or when.tzinfo else when.replace(tzinfo=UTC)


def cmd_alerts_digest(args: argparse.Namespace, out: TextIO) -> int:
    from wsp_cli.trawl import recent_failures, summary_path
    from wsp_orchestrator.store import StateStore

    lay = bootstrap.layout(args.config_dir)
    cfg = bootstrap.load(lay)
    state_db = Path(str(bootstrap.section(cfg, "orchestrator").get("state_db") or ""))
    rows: list[Mapping[str, Any]] = []
    if state_db.is_file():
        store = StateStore(state_db, check_local=False)
        try:
            rows = [dict(r) for r in store.query("SELECT * FROM alerts")]
        finally:
            store.close()
    now = datetime.now(UTC)
    summary, must, rest = digest(rows, now)
    trawl = ""
    path = summary_path(cfg)
    if path.is_file():
        import json

        data = json.loads(path.read_text(encoding="utf-8"))
        bad = recent_failures(data, now, timedelta(days=1))
        trawl = f"Trawler: {int(data.get('pages', 0)):,} pages checked; " + (
            f"{sum(f.count for f in bad)} failed in the last day." if bad else "none failed in the last day."
        )
    out.write(summary + "\n")
    if trawl:
        out.write(trawl + "\n")
    # Every line that must be read, however many; the others up to DIGEST_LINES lines in all.
    shown = rest[: max(0, DIGEST_LINES - len(must))]
    for line in (*must, *shown):
        out.write(f"  {line}\n")
    if len(shown) < len(rest):  # never cut without a word
        out.write(f"  … and {len(rest) - len(shown)} more line(s): `wsp alerts list`\n")
    if args.notify:
        body = summary + (f"\n{trawl}" if trawl else "") + "\nDetails: wsp://system or `wsp alerts digest`."
        show_toast("Whisipedia: morning report", body)
    return 0


def _alerter(cfg: Mapping[str, Any]) -> Any:
    """An :class:`~wsp_orchestrator.alerts.Alerter` on the orchestrator's state DB with the configured
    sinks (so a critical alert raised from a script shows as a notification too), or None."""
    from wsp_orchestrator.alerts import Alerter
    from wsp_orchestrator.clock import SystemClock
    from wsp_orchestrator.store import StateStore

    state_db = Path(str(bootstrap.section(cfg, "orchestrator").get("state_db") or ""))
    if not state_db.is_file():
        return None
    store = StateStore(state_db, check_local=False)
    return Alerter(store, SystemClock(), [*alert_sinks(cfg)]), store


def cmd_alerts_raise(args: argparse.Namespace, out: TextIO) -> int:
    """``wsp alerts raise``: open an alert from a script (the collection lanes). Open already: it
    takes the report given now if that is as severe or more (:meth:`Alerter.restate`); ``--replace``:
    also if it is less severe (the script knows the worse cause is over)."""
    cfg = bootstrap.load(bootstrap.layout(args.config_dir))
    pair = _alerter(cfg)
    if pair is None:
        out.write("alerts: no orchestrator state DB; nothing raised\n")
        return 0
    alerter, store = pair
    try:
        # A sink shows its notification from a thread; wait for it: this process exits right after.
        for sink in alerter.sinks:
            if isinstance(sink, WindowsToastSink):
                sink._background = False  # pyright: ignore[reportPrivateUsage]
        alert = Alert(args.key, Severity(args.severity), args.message)
        raised = alerter.raise_(alert)
        restated = not raised and alerter.restate(alert, lower=bool(getattr(args, "replace", False)))
    finally:
        store.close()
    said = "raised" if raised else "already open, restated" if restated else "already open"
    out.write(f"{args.key}: {said}\n")
    return 0


def cmd_alerts_resolve(args: argparse.Namespace, out: TextIO) -> int:
    """``wsp alerts resolve``: close an alert from a script once its cause is gone."""
    cfg = bootstrap.load(bootstrap.layout(args.config_dir))
    pair = _alerter(cfg)
    if pair is None:
        return 0
    alerter, store = pair
    try:
        resolved = alerter.resolve(args.key)
    finally:
        store.close()
    if resolved:
        out.write(f"{args.key}: resolved\n")
    return 0


def raised_at(alert: Mapping[str, Any]) -> datetime | None:
    """When the alert was raised, or None for a row without a readable date."""
    return _parse(alert.get("raised_at"))


def age_days(alert: Mapping[str, Any], now: datetime) -> int:
    """Whole days the alert has been open; 0 for a row without a readable date."""
    when = raised_at(alert)
    return max(0, (now - when).days) if when else 0


def _selection(args: argparse.Namespace) -> tuple[str | None, str | None] | str:
    """(key, prefix) of ``wsp alerts ack`` / ``unack``, or the reason it is refused."""
    key, prefix = getattr(args, "key", None), getattr(args, "prefix", None)
    if key is not None and prefix is not None:
        return "give KEY or --prefix, not both"
    if key is None and prefix is None:
        return "give KEY or --prefix"
    if not str(key if prefix is None else prefix).strip():
        return "an empty key or prefix would match every alert"
    if prefix is not None and prefix.find(":") < 1:
        return (
            f"--prefix {prefix!r} must name a whole kind of key, with its ':' (lane: or lane:lane-govinfo:)"
        )
    return key, prefix


def _state_store(args: argparse.Namespace) -> Any:
    """The orchestrator's state store for one short command, or None when there is no database."""
    from wsp_orchestrator.store import StateStore

    cfg = bootstrap.load(bootstrap.layout(args.config_dir))
    state_db = Path(str(bootstrap.section(cfg, "orchestrator").get("state_db") or ""))
    return StateStore(state_db, check_local=False) if state_db.is_file() else None


def cmd_alerts_ack(args: argparse.Namespace, out: TextIO, *, now: datetime | None = None) -> int:
    """``wsp alerts ack``: set open alerts aside until a date, with the reason. Never a critical one,
    never for more than 90 days, and only as the alert reads now (``StateStore.ack_alerts``)."""
    now = now or datetime.now(UTC)
    chosen = _selection(args)
    if isinstance(chosen, str):
        out.write(f"alerts ack: {chosen}\n")
        return 2
    try:
        day = datetime.strptime(str(args.until), "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        out.write(f"alerts ack: --until {args.until!r} is not a date (YYYY-MM-DD)\n")
        return 2
    until = day + timedelta(hours=23, minutes=59, seconds=59)  # through the end of that day (UTC)
    if until <= now:
        out.write(f"alerts ack: --until {args.until} is in the past\n")
        return 2
    if until > now + ACK_MAX:
        out.write(
            f"alerts ack: --until is more than {ACK_MAX.days} days ahead; an acknowledgement is not a mute\n"
        )
        return 2
    note = str(args.note or "").strip()
    if not note:
        out.write("alerts ack: --note must say why\n")
        return 2
    store = _state_store(args)
    if store is None:
        out.write("alerts: no orchestrator state DB; nothing acknowledged\n")
        return 1
    try:
        key, prefix = chosen
        keys = store.ack_alerts(key=key, prefix=prefix, until=until, note=note, now=now)
        said = {str(r["key"]): r for r in store.open_alerts()}
        critical = [
            str(r["key"])
            for r in store.open_alerts()
            if r["severity"] == "critical"
            and (r["key"] == key if prefix is None else str(r["key"]).startswith(prefix))
        ]
    finally:
        store.close()
    for name in keys:  # with what was acknowledged: the owner sets aside this text, not the key for good
        text = " ".join(str(said[name]["message"]).split())[:100] if name in said else ""
        out.write(f"{name}: acknowledged until {args.until} (UTC) as it reads now: {text}\n")
    for name in critical:
        out.write(f"{name}: critical, not acknowledged (a critical alert is resolved, not set aside)\n")
    if not keys:
        out.write("alerts ack: no open alert was acknowledged\n")
        return 1
    return 0


def cmd_alerts_unack(args: argparse.Namespace, out: TextIO) -> int:
    """``wsp alerts unack``: take an acknowledgement off."""
    chosen = _selection(args)
    if isinstance(chosen, str):
        out.write(f"alerts unack: {chosen}\n")
        return 2
    store = _state_store(args)
    if store is None:
        out.write("alerts: no orchestrator state DB\n")
        return 1
    try:
        keys = store.unack_alerts(key=chosen[0], prefix=chosen[1])
    finally:
        store.close()
    for name in keys:
        out.write(f"{name}: acknowledgement removed\n")
    if not keys:
        out.write("alerts unack: no acknowledged alert matched\n")
        return 1
    return 0


ACK_SAID = {
    "expired": "ack ended {until}",
    "changed": "ack ended: the alert changed",
    "critical": "ack void: critical",
}


def list_lines(
    alerts: Sequence[Mapping[str, Any]], now: datetime, *, every: bool = False, older_than: int = 0
) -> list[str]:
    """``wsp alerts list``: the open alerts, oldest first, one line each with its age in days. An
    acknowledged alert is left out unless ``every`` and counted in the last line; one whose
    acknowledgement ended (its date, another text, a higher severity) is shown and says so."""
    rows = [a for a in alerts if a.get("resolved_at") is None]
    rows.sort(key=lambda a: (raised_at(a) or now, str(a.get("key", ""))))
    lines: list[str] = []
    hidden = 0
    for a in rows:
        days = age_days(a, now)
        if days < older_than:
            continue
        state = ack_state(a, now)
        until = str(a.get("acked_until") or "")[:10]
        if state == "active":
            if not every:
                hidden += 1
                continue
            mark = f"  [ack until {until}: {a.get('ack_note') or ''}]"
        elif state == "none":
            mark = ""
        else:
            mark = f"  [{ACK_SAID[state].format(until=until)}]"
        message = " ".join(str(a.get("message", "")).split())
        lines.append(f"{days:>4} d  {a.get('severity', '?'):<8}  {a.get('key', '?')}{mark}  {message[:100]}")
    if hidden:
        lines.append(f"({hidden} acknowledged alert(s) not shown; --all shows them)")
    return lines


def cmd_alerts_list(args: argparse.Namespace, out: TextIO) -> int:
    """``wsp alerts list``: every open alert by name and age (the digest names only a few)."""
    store = _state_store(args)
    if store is None:
        out.write("alerts: no orchestrator state DB\n")
        return 0
    try:
        rows: list[Mapping[str, Any]] = [
            dict(r) for r in store.query("SELECT * FROM alerts WHERE resolved_at IS NULL")
        ]
    finally:
        store.close()
    now = datetime.now(UTC)
    older = max(0, int(getattr(args, "older_than", 0) or 0))
    if getattr(args, "json", False):
        import json

        rows = sorted(rows, key=lambda a: (raised_at(a) or now, str(a.get("key", ""))))
        # Every open alert, the acknowledged ones too, each with its "ack" state: a reader of JSON
        # filters for itself, and nothing is left out without a word.
        shown = [
            {**a, "age_days": age_days(a, now), "ack": ack_state(a, now)}
            for a in rows
            if age_days(a, now) >= older
        ]
        out.write(json.dumps(shown, indent=1, sort_keys=True) + "\n")
        return 0
    lines = list_lines(rows, now, every=bool(args.all), older_than=older)
    for line in lines:
        out.write(line + "\n")
    if not lines:
        out.write(
            f"no open alert is {older} days old or more ({len(rows)} open)\n" if rows else "no open alerts\n"
        )
    return 0
