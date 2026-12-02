import base64
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wsp_cli.notify import WindowsToastSink, digest_lines, show_toast, toast_script
from wsp_orchestrator.alerts import Alert, Severity

NOW = datetime(2026, 10, 14, 9, 0, tzinfo=UTC)


def test_the_script_escapes_xml_and_carries_any_quote_safely() -> None:
    """2026-10-26 review: PowerShell ends a '...' string at a curly quote too; the text now travels
    base64-encoded, so no quote of any kind reaches the script."""
    s = toast_script("A <b> & 'c'", "the owner\u2019s \u2018note\u2019, it's <done>")
    (packed,) = re.findall(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", s)
    xml = base64.b64decode(packed).decode("utf-8")
    assert "<text>A &lt;b&gt; &amp; 'c'</text>" in xml
    assert "<text>the owner\u2019s \u2018note\u2019, it's &lt;done&gt;</text>" in xml
    assert not any(q in s for q in ("\u2018", "\u2019", "it's"))


def test_show_toast_runs_powershell_with_an_encoded_command(tmp_path: Path) -> None:
    ps = tmp_path / "powershell.exe"
    ps.write_text("")
    calls: list[list[str]] = []

    def run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    assert show_toast("T", "B", powershell=ps, run=run)
    script = base64.b64decode(calls[0][-1]).decode("utf-16-le")
    (packed,) = re.findall(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", script)
    assert "<text>T</text><text>B</text>" in base64.b64decode(packed).decode("utf-8")
    assert not show_toast("T", "B", powershell=tmp_path / "missing.exe", run=run)


def test_the_sink_shows_only_serious_alerts_and_caps_the_rate() -> None:
    shown: list[tuple[str, str]] = []
    clock = [0.0]
    sink = WindowsToastSink(
        max_per_hour=2,
        show=lambda t, b: shown.append((t, b)) or True,
        monotonic=lambda: clock[0],
        background=False,
    )
    sink.deliver(Alert("w", Severity.WARNING, "dormant upstream"))
    for i in range(3):
        sink.deliver(Alert(f"c{i}", Severity.CRITICAL, f"quarantined {i}"))
    assert [b for _, b in shown] == ["quarantined 0", "quarantined 1"]  # the third waits for the digest
    clock[0] = 3601.0
    sink.deliver(Alert("c9", Severity.CRITICAL, "later"))
    assert shown[-1] == ("Whisipedia: critical alert", "later")


def test_the_digest_counts_what_is_new_and_still_open() -> None:
    def row(key: str, sev: str, hours: float, resolved: bool = False) -> dict[str, Any]:
        return {
            "key": key,
            "severity": sev,
            "message": f"msg {key}",
            "raised_at": (NOW - timedelta(hours=hours)).isoformat(),
            "resolved_at": "x" if resolved else None,
        }

    summary, lines = digest_lines(
        [
            row("a", "warning", 2),
            row("b", "critical", 5),
            row("c", "warning", 30),
            row("d", "warning", 1, True),
        ],
        NOW,
    )
    assert summary == "2 new alert(s) in the last day (1 critical, 1 warning); 3 open in all."
    assert lines == ["[critical] msg b", "[warning] msg a"]
    assert digest_lines([], NOW)[0] == "No new alerts in the last day; 0 open in all."
    many = [row(f"dormant:s{i}", "warning", 1) for i in range(5)]
    assert digest_lines(many, NOW)[1] == ["[warning] 5 alerts of kind dormant: s0, s1, s2, …"]


def test_the_open_total_is_split_by_kind_when_there_are_many() -> None:
    """2026-11-05 deep dive: "193 open in all", 133 of them one burst of job-dead for one known cause."""
    old = (NOW - timedelta(days=7)).isoformat()

    def row(key: str) -> dict[str, Any]:
        return {"key": key, "severity": "warning", "message": key, "raised_at": old, "resolved_at": None}

    rows = [row(f"job-dead:health_probe:{i}") for i in range(6)]
    rows += [row(f"lane:lane-govinfo:b{i}") for i in range(2)] + [row("watch:api-down"), row("trawl:x")]
    summary, _ = digest_lines(rows, NOW)
    assert summary == "No new alerts in the last day; 10 open in all (6 job-dead, 2 lane, 1 trawl, …)."
    assert digest_lines(rows[:4], NOW)[0] == "No new alerts in the last day; 4 open in all."  # one kind


def test_a_script_raising_an_open_alert_again_restates_it(tmp_path: Path, monkeypatch: Any) -> None:
    """``wsp alerts raise`` on an open key was a no-op: a lane's alert kept the text of its first
    failure (critical "Host is down", 2026-11-18) whatever the lane reported later."""
    import argparse
    import io

    from wsp_cli import bootstrap, notify
    from wsp_orchestrator.store import StateStore

    db = tmp_path / "state" / "orchestrator.sqlite3"
    db.parent.mkdir()
    StateStore(db, check_local=False).close()
    cfg: dict[str, Any] = {"orchestrator": {"state_db": str(db)}, "notify": {"desktop": False}}

    def returning(value: object) -> Any:
        def stub(*args: object, **kwargs: object) -> object:
            return value

        return stub

    monkeypatch.setattr(bootstrap, "layout", returning(None))
    monkeypatch.setattr(bootstrap, "load", returning(cfg))
    monkeypatch.setattr(notify, "alert_sinks", returning([]))

    def raise_(severity: str, message: str, *, replace: bool = False) -> str:
        out = io.StringIO()
        args = argparse.Namespace(
            config_dir=None, key="lane:lane-tcp:a", severity=severity, message=message, replace=replace
        )
        assert notify.cmd_alerts_raise(args, out) == 0
        return out.getvalue().removeprefix("lane:lane-tcp:a: ")

    going = "ingest not finished after 48 one-hour slices"
    assert raise_("critical", "ingest failed: Host is down") == "raised\n"
    assert raise_("critical", "ingest failed: VaultError") == "already open, restated\n"
    assert raise_("warning", going) == "already open\n", "less severe: the critical stands"
    assert raise_("warning", going, replace=True) == "already open, restated\n"
    assert raise_("warning", going, replace=True) == "already open\n"
    store = StateStore(db, check_local=False)
    [row] = store.query("SELECT severity, message FROM alerts WHERE resolved_at IS NULL")
    store.close()
    assert (row["severity"], row["message"]) == ("warning", going)


def _alerts_cli(tmp_path: Path, monkeypatch: Any) -> Any:
    """A state DB and a ``wsp alerts ...`` runner over it: (store factory, run)."""
    import io

    from wsp_cli import bootstrap, main, notify
    from wsp_orchestrator.store import StateStore

    db = tmp_path / "state" / "orchestrator.sqlite3"
    db.parent.mkdir()
    StateStore(db, check_local=False).close()
    cfg: dict[str, Any] = {"orchestrator": {"state_db": str(db)}}

    def returning(value: object) -> Any:
        def stub(*args: object, **kwargs: object) -> object:
            return value

        return stub

    monkeypatch.setattr(bootstrap, "layout", returning(None))
    monkeypatch.setattr(bootstrap, "load", returning(cfg))
    monkeypatch.setattr(notify, "alert_sinks", returning([]))

    def run(*argv: str) -> tuple[int, str]:
        out = io.StringIO()
        args = main.build_parser().parse_args(["alerts", *argv])
        return int(args.handler(args, out)), out.getvalue()

    return (lambda: StateStore(db, check_local=False)), run


def _day(days: int, start: datetime) -> str:
    return (start + timedelta(days=days)).strftime("%Y-%m-%d")


def test_ack_by_prefix_touches_only_open_non_critical_alerts(tmp_path: Path, monkeypatch: Any) -> None:
    opened, run = _alerts_cli(tmp_path, monkeypatch)
    store = opened()
    today = datetime.now(UTC)  # read once: a run across midnight must not disagree with itself
    t0 = today - timedelta(days=9)
    store.open_alert("no-checksums:rfc", "warning", "rfc publishes no checksums", {}, t0)
    store.open_alert("no-checksums:gutenberg", "critical", "worse", {}, t0)
    store.open_alert("no-checksums:old", "warning", "gone", {}, t0)
    store.resolve_alert("no-checksums:old", t0)
    store.open_alert("lane:lane-govinfo:b1", "warning", "failed", {}, t0)
    store.close()
    code, said = run(
        "ack", "--prefix", "no-checksums:", "--until", _day(30, today), "--note", "a fact about the upstream"
    )
    assert code == 0
    assert said.splitlines() == [
        f"no-checksums:rfc: acknowledged until {_day(30, today)} (UTC) as it reads now:"
        " rfc publishes no checksums",
        "no-checksums:gutenberg: critical, not acknowledged (a critical alert is resolved, not set aside)",
    ]
    store = opened()
    acked = {
        r["key"]: r["ack_note"] for r in store.query("SELECT * FROM alerts WHERE acked_until IS NOT NULL")
    }
    store.close()
    assert acked == {"no-checksums:rfc": "a fact about the upstream"}
    # What is refused, and that a refusal writes nothing.
    for argv in (
        ("ack", "--prefix", "", "--until", _day(30, today), "--note", "n"),
        ("ack", "lane:lane-govinfo:b1", "--prefix", "lane:", "--until", _day(30, today), "--note", "n"),
        ("ack", "--until", _day(30, today), "--note", "n"),
        ("ack", "--prefix", "l", "--until", _day(30, today), "--note", "n"),
        ("ack", "--prefix", "lane", "--until", _day(30, today), "--note", "n"),
        ("ack", "lane:lane-govinfo:b1", "--until", _day(120, today), "--note", "n"),
        ("ack", "lane:lane-govinfo:b1", "--until", _day(90, today), "--note", "n"),  # its end is day 91
        ("unack", "--prefix", "l"),
        ("ack", "lane:lane-govinfo:b1", "--until", _day(-2, today), "--note", "n"),
        ("ack", "lane:lane-govinfo:b1", "--until", "soon", "--note", "n"),
        ("ack", "lane:lane-govinfo:b1", "--until", _day(30, today), "--note", "  "),
        ("unack", "--prefix", ""),
        ("unack", "lane:lane-govinfo:b1", "--prefix", "lane:"),
    ):
        code, said = run(*argv)
        assert code == 2, argv
        assert said.startswith("alerts "), argv
    store = opened()
    assert [r["key"] for r in store.query("SELECT key FROM alerts WHERE acked_until IS NOT NULL")] == [
        "no-checksums:rfc"
    ]
    store.close()
    assert run("ack", "no-checksums:gutenberg", "--until", _day(30, today), "--note", "n")[0] == 1, (
        "a critical"
    )
    assert run("ack", "lane:lane-govinfo:b1", "--until", _day(89, today), "--note", "n")[0] == 0, (
        "the longest"
    )
    assert run("unack", "no-checksums:rfc") == (0, "no-checksums:rfc: acknowledgement removed\n")
    assert run("unack", "no-checksums:rfc")[0] == 1


def test_alerts_list_names_and_ages_open_alerts_oldest_first(tmp_path: Path, monkeypatch: Any) -> None:
    """An open alert was visible by name only in the digest of the day it was raised."""
    opened, run = _alerts_cli(tmp_path, monkeypatch)
    store = opened()
    now = today = datetime.now(UTC)
    store.open_alert(
        "lane:lane-govinfo:b1",
        "warning",
        "lane lane-govinfo, b1:  fetch\nfailed",
        {},
        now - timedelta(days=15, hours=1),
    )
    store.open_alert("trawl:frus", "warning", "timeout", {}, now - timedelta(days=3, hours=1))
    store.open_alert("crashed:open-library/1", "critical", "crashed twice", {}, now - timedelta(hours=2))
    store.open_alert("old:one", "warning", "over", {}, now - timedelta(days=40))
    store.resolve_alert("old:one", now)
    store.close()
    code, said = run("list")
    assert code == 0
    assert said.splitlines() == [
        "  15 d  warning   lane:lane-govinfo:b1  lane lane-govinfo, b1: fetch failed",
        "   3 d  warning   trawl:frus  timeout",
        "   0 d  critical  crashed:open-library/1  crashed twice",
    ]
    assert run("list", "--older-than", "7")[1].splitlines() == [
        "  15 d  warning   lane:lane-govinfo:b1  lane lane-govinfo, b1: fetch failed"
    ]
    assert run("ack", "trawl:frus", "--until", _day(10, today), "--note", "one page, known")[0] == 0
    assert run("list")[1].splitlines() == [
        "  15 d  warning   lane:lane-govinfo:b1  lane lane-govinfo, b1: fetch failed",
        "   0 d  critical  crashed:open-library/1  crashed twice",
        "(1 acknowledged alert(s) not shown; --all shows them)",
    ]
    assert (
        f"   3 d  warning   trawl:frus  [ack until {_day(10, today)}: one page, known]  timeout"
        in run("list", "--all")[1].splitlines()
    )
    # The alert says something else: the acknowledgement no longer covers it, and the list says so.
    store = opened()
    assert store.refresh_alert("trawl:frus", "40 pages time out", {})
    store.close()
    assert (
        "   3 d  warning   trawl:frus  [ack ended: the alert changed]  40 pages time out"
        in run("list")[1].splitlines()
    )
    import json

    assert run("ack", "lane:lane-govinfo:b1", "--until", _day(10, today), "--note", "after 11-28")[0] == 0
    listed = json.loads(run("list", "--json")[1])  # JSON leaves nothing out: it says what is set aside
    assert [(a["key"], a["age_days"], a["ack"]) for a in listed] == [
        ("lane:lane-govinfo:b1", 15, "active"),
        ("trawl:frus", 3, "changed"),
        ("crashed:open-library/1", 0, "none"),
    ]
    assert run("list", "--older-than", "30")[1] == "no open alert is 30 days old or more (3 open)\n"
