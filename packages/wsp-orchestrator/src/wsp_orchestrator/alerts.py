"""Alerts: persisted and de-duplicated, so each condition is raised once until resolved (PLAN §12.6)."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from wsp_orchestrator.clock import Clock
from wsp_orchestrator.store import ALERT_ACK_MAX, SEVERITY_RANK, StateStore, parse_ts

log = logging.getLogger("wsp.orchestrator.alerts")


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass(frozen=True, slots=True)
class Alert:
    key: str  # stable identity, e.g. "retention-window:wikidata"
    severity: Severity
    message: str
    data: Mapping[str, object] = field(default_factory=dict[str, object])


def ack_state(row: Mapping[str, Any], now: datetime) -> str:
    """Where an alert row stands with the owner's acknowledgement (``wsp alerts ack``):

    * ``"none"``: never acknowledged (or the row is from a database without the columns);
    * ``"active"``: acknowledged, and it is still the alert that was acknowledged;
    * ``"expired"``: the date has passed (or the row claims a longer run than ``ALERT_ACK_MAX``);
    * ``"changed"``: it says something else now, or is more severe, than when it was acknowledged,
      or it was raised after that (resolved and raised again: a condition that came back; its
      ``raised_at`` is not the one it had then);
    * ``"critical"``: it is critical. A critical alert is never set aside, whatever the row holds.

    Only ``"active"`` takes an alert out of the counts. Every doubt (a date that does not parse, a
    severity nobody knows, no stored text) reads as not acknowledged: the alert is shown."""
    until_text = row.get("acked_until")
    if not until_text:
        return "none"
    severity = str(row.get("severity") or "")
    if severity not in SEVERITY_RANK or SEVERITY_RANK[severity] >= SEVERITY_RANK["critical"]:
        return "critical"
    was = str(row.get("ack_severity") or "")
    if (
        row.get("ack_message") is None
        or str(row.get("message")) != str(row.get("ack_message"))
        or was not in SEVERITY_RANK
        or SEVERITY_RANK[severity] > SEVERITY_RANK[was]
    ):
        return "changed"
    try:
        until = parse_ts(str(until_text))
        since = parse_ts(str(row.get("acked_at") or "")) if row.get("acked_at") else None
    except ValueError:
        return "expired"
    if until is None or since is None or until - since > ALERT_ACK_MAX or since > now:
        return "expired"  # no date it was made, or a longer run than any acknowledgement is given
    try:
        raised = parse_ts(str(row.get("raised_at") or "")) if row.get("raised_at") else None
    except ValueError:
        raised = None
    if raised is None or raised > since or str(row.get("raised_at")) != str(row.get("ack_raised_at") or ""):
        # Raised (again, or more severe) after it was acknowledged: that is news, whatever it says.
        # An alert that was fixed and comes back must not come back silent. Known by its raised_at
        # being another one than at the acknowledgement, not only by its being later: this machine's
        # clock runs fast and is stepped back, so a raise minutes after the acknowledgement can carry
        # the earlier stamp of the two (and one in the same microsecond the same).
        return "changed"
    return "active" if until > now else "expired"


def acknowledged(row: Mapping[str, Any], now: datetime) -> bool:
    """True while the owner's acknowledgement of this alert holds (:func:`ack_state` is "active")."""
    return ack_state(row, now) == "active"


@runtime_checkable
class AlertSink(Protocol):
    """Delivery channel (desktop notification, ntfy, email...). Must not raise for delivery failures."""

    def deliver(self, alert: Alert) -> None: ...


class Alerter:
    def __init__(self, store: StateStore, clock: Clock, sinks: Sequence[AlertSink] = ()) -> None:
        self.store = store
        self.clock = clock
        self.sinks = tuple(sinks)

    def raise_(self, alert: Alert) -> bool:
        """Open the alert and deliver it if it is not already open. Returns True if newly raised."""
        if not self.store.open_alert(
            alert.key, alert.severity.value, alert.message, alert.data, self.clock.now()
        ):
            return False
        log.warning("alert raised", extra={"fields": {"alert": alert.key, "severity": alert.severity.value}})
        for sink in self.sinks:
            try:
                sink.deliver(alert)
            except Exception:
                log.exception("alert sink failed", extra={"fields": {"alert": alert.key}})
        return True

    def refresh(self, alert: Alert, *, data_too: bool = False) -> bool:
        """Rewrite the text of an alert that is open (it describes something that moved on). Not
        delivered to the sinks and not a new alert: the date it was raised stays. ``data_too``: also
        when only its data is new."""
        if data_too:
            return self.store.refresh_alert(alert.key, alert.message, alert.data, data_too=True)
        return self.store.refresh_alert(alert.key, alert.message, alert.data)

    def restate(self, alert: Alert, *, lower: bool = False) -> bool:
        """An open alert raised again by the one who owns its key (a lane, for its item): it takes the
        report made now, if that is as severe as the alert or more (:meth:`StateStore.restate_alert`);
        more severe, it is delivered to the sinks again and dated now. ``lower``: also a less severe
        report, from a raiser that knows the worse cause is over. True if the alert changed.

        2026-11-26: ``lane:lane-tcp:a`` still read critical "ingest failed: [Errno 112] Host is down"
        eight days after the NAS outage, while the lane had the item ingesting in slices for days: a
        raise on an open key did nothing."""
        before = self.store.restate_alert(
            alert.key, alert.severity.value, alert.message, alert.data, self.clock.now(), lower=lower
        )
        if before is None:
            return False
        if SEVERITY_RANK[alert.severity.value] > SEVERITY_RANK.get(before, 0):
            log.warning(
                "alert more severe", extra={"fields": {"alert": alert.key, "severity": alert.severity.value}}
            )
            for sink in self.sinks:
                try:
                    sink.deliver(alert)
                except Exception:
                    log.exception("alert sink failed", extra={"fields": {"alert": alert.key}})
        return True

    def resolve(self, key: str) -> bool:
        return self.store.resolve_alert(key, self.clock.now())

    def open_keys(self) -> list[str]:
        return [str(r["key"]) for r in self.store.open_alerts()]
