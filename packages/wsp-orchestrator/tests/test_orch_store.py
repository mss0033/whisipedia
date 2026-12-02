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


def test_the_ack_columns_are_added_once_to_an_old_database(tmp_path: Path) -> None:
    """A database made before acknowledgements: its alerts table gets the four columns on the next
    open, its rows stay, the schema version does not move (older code refuses a newer one)."""
    path = tmp_path / "state.sqlite3"
    StateStore(path, check_local=False).close()
    db = sqlite3.connect(path)
    db.executescript(
        "DROP TABLE alerts;"
        "CREATE TABLE alerts (key TEXT PRIMARY KEY, severity TEXT NOT NULL, message TEXT NOT NULL,"
        " data_json TEXT NOT NULL, raised_at TEXT NOT NULL, resolved_at TEXT);"
        f"INSERT INTO alerts VALUES ('trawl:frus', 'warning', 'timeout', '{{}}', '{TS}', NULL);"
    )
    version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    db.commit()
    db.close()
    for _ in range(2):  # the second open finds them and adds nothing
        store = StateStore(path, check_local=False)
        columns = [str(r[1]) for r in store.query("PRAGMA table_info(alerts)")]
        assert columns[6:] == [
            "acked_until",
            "ack_note",
            "ack_message",
            "ack_severity",
            "acked_at",
            "ack_raised_at",
        ]
        [row] = store.open_alerts()
        assert (row["key"], row["message"], row["acked_until"]) == ("trawl:frus", "timeout", None)
        assert store.query("SELECT value FROM meta WHERE key='schema_version'")[0][0] == version
        store.close()


def test_an_acknowledgement_holds_only_for_the_alert_that_was_acknowledged(tmp_path: Path) -> None:
    """The review's two holes: an acknowledged key raised again as critical kept its acknowledgement
    (the upsert sets the severity and leaves the rest), and it kept it for 90 days whatever the alert
    said next. Neither a critical nor another text nor a higher severity is ever "acknowledged"."""
    import pytest

    from wsp_orchestrator.alerts import ack_state, acknowledged

    store = StateStore(tmp_path / "state.sqlite3", check_local=False)
    t0 = datetime(2026, 11, 1, tzinfo=UTC)
    until = t0 + timedelta(days=30)

    def state(key: str, at: datetime = t0 + timedelta(days=1)) -> str:
        [r] = store.query("SELECT * FROM alerts WHERE key=?", (key,))
        assert acknowledged(dict(r), at) == (ack_state(dict(r), at) == "active")
        return ack_state(dict(r), at)

    for key, severity in (
        ("trawl:a", "warning"),
        ("trawl:b", "info"),
        ("trawl:c", "critical"),
        ("lane:x", "warning"),
    ):
        assert store.open_alert(key, severity, f"{key} failed", {}, t0)
    assert state("trawl:a") == "none"
    assert store.ack_alerts(key=None, prefix="trawl:", until=until, note="known", now=t0) == [
        "trawl:a",
        "trawl:b",
    ]
    assert [state(k) for k in ("trawl:a", "trawl:b", "trawl:c", "lane:x")] == [
        "active",
        "active",
        "none",
        "none",
    ]
    assert state("trawl:a", until + timedelta(seconds=1)) == "expired"

    # A text that changes while the alert is open ends it.
    assert store.ack_alerts(key="lane:x", prefix=None, until=until, note="known", now=t0) == ["lane:x"]
    assert state("lane:x") == "active"
    assert store.refresh_alert("lane:x", "lane:x failed 1,442 times", {})
    assert state("lane:x") == "changed"
    # ...and the same words again are what was acknowledged, again.
    assert store.refresh_alert("lane:x", "lane:x failed", {})
    assert state("lane:x") == "active"
    # Resolved and raised again, the same report word for word: it came back, and that is news.
    assert store.resolve_alert("trawl:a", t0 + timedelta(hours=1))
    assert state("trawl:a") == "active", "a resolved row keeps it; nobody reads it while resolved"
    assert store.open_alert("trawl:a", "warning", "trawl:a failed", {}, t0 + timedelta(hours=2))
    assert state("trawl:a") == "changed"
    # More severe than when it was acknowledged: info -> warning, and anything -> critical.
    assert store.restate_alert("trawl:b", "warning", "trawl:b failed", {}, t0 + timedelta(hours=5)) == "info"
    assert state("trawl:b") == "changed"
    t6 = t0 + timedelta(hours=6)
    assert store.ack_alerts(key="trawl:b", prefix=None, until=until, note="known", now=t6) == ["trawl:b"]
    assert state("trawl:b") == "active"
    assert store.restate_alert("trawl:b", "critical", "trawl:b failed", {}, t6 + timedelta(hours=1))
    assert state("trawl:b") == "critical", "the same words, critical now: never hidden"
    assert store.restate_alert(
        "trawl:b", "warning", "trawl:b failed", {}, t6 + timedelta(hours=2), lower=True
    )
    assert state("trawl:b") == "changed", "it was critical since: not what was set aside"
    # A critical alert cannot be acknowledged at all.
    assert store.ack_alerts(key="trawl:c", prefix=None, until=until, note="known", now=t0) == []
    assert state("trawl:c") == "none"
    # The store itself refuses a longer run than 90 days, or one that is already over.
    for bad in (t0 + timedelta(days=90, seconds=1), t0, t0 - timedelta(days=1)):
        with pytest.raises(ValueError, match="90 days"):
            store.ack_alerts(key="lane:x", prefix=None, until=bad, note="n", now=t0)
    assert store.ack_alerts(key="lane:x", prefix=None, until=t0 + timedelta(days=90), note="n", now=t0)
    assert state("lane:x", t0 + timedelta(days=89, hours=23)) == "active"
    assert state("lane:x", t0 + timedelta(days=90)) == "expired"
    # A row nobody can read is shown, not hidden.
    odd = {
        "severity": "warning",
        "message": "m",
        "ack_message": "m",
        "ack_severity": "warning",
        "acked_at": "2026-10-31T00:00:00.000000Z",
        "raised_at": "2026-10-20T00:00:00.000000Z",
        "ack_raised_at": "2026-10-20T00:00:00.000000Z",
    }
    assert ack_state({**odd, "acked_until": "2026-12-01T00:00:00.000000Z"}, t0) == "active"
    # No acknowledgement runs past 90 days, whoever wrote the row: not by a far date, not without
    # the day it was made, not made "tomorrow".
    assert ack_state({**odd, "acked_until": "2027-01-29T00:00:00.000001Z"}, t0) == "expired"
    assert ack_state({**odd, "acked_until": "2026-12-01T00:00:00.000000Z", "acked_at": None}, t0) == "expired"
    late = {**odd, "acked_at": "2026-11-02T00:00:00.000000Z"}
    assert ack_state({**late, "acked_until": "2026-12-01T00:00:00.000000Z"}, t0) == "expired"
    assert ack_state({**odd, "acked_until": "next week"}, t0) == "expired"
    for raised in ("2026-10-31T00:00:00.000001Z", "some day", None):  # raised since, or nobody knows
        assert (
            ack_state({**odd, "acked_until": "2026-12-01T00:00:00.000000Z", "raised_at": raised}, t0)
            == "changed"
        )
    assert (
        ack_state({**odd, "acked_until": "2026-12-01T00:00:00.000000Z", "severity": "fatal"}, t0)
        == "critical"
    )
    assert (
        ack_state({**odd, "acked_until": "2026-12-01T00:00:00.000000Z", "ack_message": None}, t0) == "changed"
    )
    assert ack_state({"severity": "warning", "message": "m"}, t0) == "none", "a row without the columns"
    # Raised again is known without comparing two readings of the clock: an earlier raised_at than
    # the one acknowledged, or none stored, is another raise all the same.
    for was in ("2026-10-21T00:00:00.000000Z", None):
        assert (
            ack_state({**odd, "acked_until": "2026-12-01T00:00:00.000000Z", "ack_raised_at": was}, t0)
            == "changed"
        )
    store.close()


def test_an_acknowledgement_does_not_cover_a_raise_the_clock_dates_before_it(tmp_path: Path) -> None:
    """This machine's clock runs fast and is stepped back. An alert acknowledged at 01:05 by the fast
    clock, then resolved and raised again at 01:02 by the corrected one, carried a ``raised_at``
    earlier than its ``acked_at`` and read "acknowledged" for the 30 days: a problem that came back
    came back silent. The same for a raise in the very instant of the acknowledgement."""
    from wsp_orchestrator.alerts import ack_state

    store = StateStore(tmp_path / "state.sqlite3", check_local=False)
    t0 = datetime(2026, 11, 28, tzinfo=UTC)

    def state(key: str) -> str:
        [r] = store.query("SELECT * FROM alerts WHERE key=?", (key,))
        return ack_state(dict(r), t0 + timedelta(days=1))

    for key in ("unit-failed:a", "unit-failed:b"):
        assert store.open_alert(key, "warning", f"{key} failed", {}, t0)
    fast = t0 + timedelta(minutes=65)  # five minutes ahead of the time
    until = fast + timedelta(days=30)
    assert store.ack_alerts(key=None, prefix="unit-failed:", until=until, note="known", now=fast)
    assert [state("unit-failed:a"), state("unit-failed:b")] == ["active", "active"]
    back = t0 + timedelta(minutes=62)  # the clock was set right; this is after the acknowledgement
    assert store.resolve_alert("unit-failed:a", back)
    assert store.open_alert("unit-failed:a", "warning", "unit-failed:a failed", {}, back)
    assert state("unit-failed:a") == "changed"
    assert store.resolve_alert("unit-failed:b", fast)
    assert store.open_alert("unit-failed:b", "warning", "unit-failed:b failed", {}, fast)
    assert state("unit-failed:b") == "changed"
    # Acknowledged again as it stands now, it is set aside again; taken off, nothing of it is left.
    assert store.ack_alerts(key="unit-failed:a", prefix=None, until=until, note="again", now=fast)
    assert state("unit-failed:a") == "active"
    assert store.unack_alerts(key="unit-failed:a", prefix=None) == ["unit-failed:a"]
    [row] = store.query("SELECT * FROM alerts WHERE key='unit-failed:a'")
    assert [row[c] for c in ("acked_until", "acked_at", "ack_raised_at", "ack_message")] == [None] * 4
    store.close()


def test_ack_and_unack_take_one_key_or_one_prefix_never_everything(tmp_path: Path) -> None:
    import pytest

    store = StateStore(tmp_path / "state.sqlite3", check_local=False)
    t0 = datetime(2026, 11, 1, tzinfo=UTC)
    until = t0 + timedelta(days=30)
    for key in ("trawl:a", "trawl:b", "lane:x"):
        assert store.open_alert(key, "warning", "m", {}, t0)
    for key, prefix in (
        (None, ""),
        ("", None),
        (None, None),
        ("trawl:a", "trawl:"),
        (None, "t"),  # one letter would take every kind that starts with it
        (None, "trawl"),
        (None, ":"),
    ):
        with pytest.raises(ValueError, match=r"key|prefix"):
            store.ack_alerts(key=key, prefix=prefix, until=until, note="n", now=t0)
        with pytest.raises(ValueError, match=r"key|prefix"):
            store.unack_alerts(key=key, prefix=prefix)
    assert store.query("SELECT 1 FROM alerts WHERE acked_until IS NOT NULL") == []
    assert store.ack_alerts(key=None, prefix="trawl:", until=until, note="n", now=t0) == [
        "trawl:a",
        "trawl:b",
    ]
    assert store.ack_alerts(key="trawl", prefix=None, until=until, note="n", now=t0) == [], (
        "a key is not a prefix"
    )
    assert store.resolve_alert("trawl:b", t0)
    assert store.ack_alerts(key="trawl:b", prefix=None, until=until, note="n", now=t0) == [], (
        "only an open alert"
    )
    assert store.unack_alerts(key=None, prefix="trawl:") == ["trawl:a", "trawl:b"]
    assert store.unack_alerts(key=None, prefix="trawl:") == []
    store.close()
