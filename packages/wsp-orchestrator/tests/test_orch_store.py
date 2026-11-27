"""State store schema migrations."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from wsp_orchestrator.store import StateStore

TS = "2026-10-01T00:00:00.000000Z"


def test_schema_v1_is_migrated_to_current(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "INSERT INTO meta VALUES ('schema_version', '1');"
        "CREATE TABLE releases (source_id TEXT NOT NULL, version TEXT NOT NULL, state TEXT NOT NULL,"
        " attempts INTEGER NOT NULL DEFAULT 0, generation_id TEXT NOT NULL, ref_json TEXT NOT NULL,"
        " plan_json TEXT, local_files_json TEXT NOT NULL DEFAULT '[]', doc_count INTEGER, size_bytes INTEGER,"
        " hold_reason TEXT, approved INTEGER NOT NULL DEFAULT 0, last_error TEXT, next_attempt_at TEXT,"
        " created_at TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (source_id, version));"
        "INSERT INTO releases(source_id, version, state, generation_id, ref_json, created_at, updated_at)"
        f" VALUES ('s', 'v', 'planned', 'v', '{{}}', '{TS}', '{TS}');"
    )
    db.commit()
    db.close()
    store = StateStore(path, check_local=False)
    rec = store.get_release("s", "v")
    assert rec is not None
    assert rec.fetched == {}
    assert store.get_meta("schema_version") == "5"
    assert store.offers("s") is None
    store.close()


def test_offers_and_proposal_status(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    store = StateStore(tmp_path / "state.sqlite3", check_local=False)
    now = datetime(2026, 10, 1, tzinfo=UTC)
    store.put_offers("s", [{"generation_id": "2026-09", "version": "2026-09", "published": None}], now)
    offers = store.offers("s")
    assert offers is not None
    assert offers[0][0]["generation_id"] == "2026-09"
    assert offers[1] == now
    pid = store.add_proposal("k", "review", {"title": "t"}, now)
    assert store.proposal_keys() == {"k"}
    assert store.set_proposal_status(pid, "rejected")
    assert store.proposals() == []
    assert len(store.proposals(status=None)) == 1
    store.close()


def test_refresh_alert_touches_only_an_open_alert_with_another_text(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.sqlite3", check_local=False)
    t0 = datetime(2026, 11, 1, 12, tzinfo=UTC)

    def row(key: str) -> tuple[str, str, str, str, str | None]:
        [r] = store.query("SELECT * FROM alerts WHERE key=?", (key,))
        return (r["severity"], r["message"], r["data_json"], r["raised_at"], r["resolved_at"])

    assert store.open_alert("stuck:a/1", "warning", "old text", {"state": "refined"}, t0)
    assert store.open_alert("stuck:b/1", "warning", "other", {}, t0)
    before = row("stuck:a/1")
    assert not store.refresh_alert("stuck:a/1", "old text", {"state": "refined"}), "the same text: no change"
    assert row("stuck:a/1") == before
    assert store.refresh_alert("stuck:a/1", "new text", {"state": "indexed"})
    severity, message, data, raised_at, resolved_at = row("stuck:a/1")
    assert (severity, message, resolved_at) == ("warning", "new text", None)
    assert "indexed" in data
    assert raised_at == before[3], "the same alert: the day it was raised stays"
    assert row("stuck:b/1")[1] == "other", "only the alert asked for"
    assert not store.refresh_alert("stuck:none/1", "text", {}), "an unknown key opens nothing"
    assert store.query("SELECT 1 FROM alerts WHERE key='stuck:none/1'") == []
    assert store.resolve_alert("stuck:a/1", t0 + timedelta(days=1))
    resolved = row("stuck:a/1")
    assert not store.refresh_alert("stuck:a/1", "later text", {}), "a resolved alert is history"
    assert row("stuck:a/1") == resolved
    store.close()


def test_an_open_alert_raised_again_takes_the_report_made_now(tmp_path: Path) -> None:
    """Check-in 2026-11-26: ``lane:lane-tcp:a`` read critical "Host is down" for eight days after the
    NAS outage of 11-18, through days of the same ingest going well: a raise on an open key did nothing."""
    from wsp_orchestrator.alerts import Alert, Alerter, Severity

    class At:
        when = datetime(2026, 11, 18, 22, 56, tzinfo=UTC)

        def now(self) -> datetime:
            return self.when

    class Sink:
        def __init__(self) -> None:
            self.seen: list[tuple[str, str]] = []

        def deliver(self, alert: Alert) -> None:
            self.seen.append((alert.severity.value, alert.message))

    store = StateStore(tmp_path / "state.sqlite3", check_local=False)
    sink, clock = Sink(), At()
    alerter = Alerter(store, cast(Any, clock), [sink])
    key = "lane:lane-tcp:a"

    def row() -> tuple[str, str, str, object]:
        [r] = store.query("SELECT * FROM alerts WHERE key=?", (key,))
        return str(r["severity"]), str(r["message"]), str(r["raised_at"]), r["resolved_at"]

    down = Alert(key, Severity.CRITICAL, "ingest failed (exit 1): [Errno 112] Host is down")
    assert alerter.raise_(down)
    raised_at = row()[2]
    clock.when += timedelta(days=7)
    assert not alerter.raise_(down)
    assert not alerter.restate(down), "the same report: nothing changes"
    # As severe: the text follows, the date stays, nobody is told again.
    again = Alert(key, Severity.CRITICAL, "ingest failed (exit 1): VaultError: x.adopting")
    assert alerter.restate(again)
    assert row() == ("critical", again.message, raised_at, None)
    # Less severe: a lane's summary warning after its critical failure does not hide it ...
    slices = Alert(key, Severity.WARNING, "ingest not finished after 48 one-hour slices")
    assert not alerter.restate(slices)
    assert row()[:2] == ("critical", again.message)
    # ... unless the raiser says the worse cause is over.
    assert alerter.restate(slices, lower=True)
    assert row() == ("warning", slices.message, raised_at, None)
    assert sink.seen == [("critical", down.message)], "told once so far"
    # More severe: news. Told again, and dated now (the digest's "new" goes by the date).
    clock.when += timedelta(days=1)
    assert alerter.restate(down)
    assert sink.seen == [("critical", down.message)] * 2
    assert row()[0] == "critical"
    assert row()[2] > raised_at
    # Not for an alert that is resolved, or was never raised: restating opens nothing.
    assert alerter.resolve(key)
    assert not alerter.restate(slices, lower=True)
    assert row()[3] is not None
    assert not alerter.restate(Alert("lane:lane-tcp:b", Severity.WARNING, "x"))
    assert store.query("SELECT 1 FROM alerts WHERE key='lane:lane-tcp:b'") == []
    store.close()
