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
    assert summary == (
        "2 new alert(s) in the last day (1 critical, 1 warning); 3 open in all; 1 critical open (oldest 0 d)."
    )
    assert lines == ["[critical] b: msg b", "[warning] msg a", "[warning, open 1 d] c: msg c"]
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
    assert summary == (
        "No new alerts in the last day; 10 open in all (6 job-dead, 2 lane, 1 trawl, …);"
        " 10 open for 7 days or more (oldest 7 d)."
    )
    assert digest_lines(rows[:4], NOW)[0] == (  # one kind: no split
        "No new alerts in the last day; 4 open in all; 4 open for 7 days or more (oldest 7 d)."
    )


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


def _alert(key: str, severity: str, days: float, message: str = "", **more: Any) -> dict[str, Any]:
    return {
        "key": key,
        "severity": severity,
        "message": message or f"{key} failed",
        "raised_at": (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "resolved_at": None,
        **more,
    }


def _acked(alert: dict[str, Any], *, days_ago: float = 1, until_days: float = 30) -> dict[str, Any]:
    stamp = "%Y-%m-%dT%H:%M:%S.%fZ"
    return {
        **alert,
        "acked_at": (NOW - timedelta(days=days_ago)).strftime(stamp),
        "acked_until": (NOW + timedelta(days=until_days)).strftime(stamp),
        "ack_note": "known",
        "ack_message": alert["message"],
        "ack_raised_at": alert["raised_at"],
        "ack_severity": alert["severity"],
    }


def test_the_digest_names_still_open_alerts_by_kind_with_their_age() -> None:
    """An alert was named in the digest of the day it was raised and never again: lane-govinfo's
    appeared on 2026-10-28 while the lane went on failing for weeks, and a critical alert of 11-15
    was a bare "1 critical" in a total. Every open alert is in the lines, every day."""
    rows = [
        _alert("lane:lane-govinfo:b1", "warning", 31.5),
        _alert("lane:lane-govinfo:b2", "warning", 30.2),
        _alert("lane:lane-nara:rg-143", "critical", 10.4, "ingest failed: Host is down"),
        _alert("crashed:open-library/2026-10-31", "critical", 13.9, "crashed in sealed 2 times"),
        _alert("orchestrator-rss", "warning", 12.0, "1,078 MiB against 1,024 MiB"),
        _alert("failed-for-good:itu", "info", 3.0),
        _alert("trawl:frus", "warning", 0.2, "timeout"),
        {**_alert("gone:x", "critical", 20), "resolved_at": "2026-11-01T00:00:00.000000Z"},
        {**_alert("odd:no-date", "warning", 0), "raised_at": "some day"},
    ]
    summary, lines = digest_lines(rows, NOW)
    assert summary == (
        "1 new alert(s) in the last day (1 warning); 8 open in all (3 lane, 1 crashed, 1 failed-for-good, …);"
        " 2 critical open (oldest 13 d); 5 open for 7 days or more (oldest 31 d)."
    )
    assert lines == [
        "[critical, open 13 d] crashed:open-library/2026-10-31: crashed in sealed 2 times",
        "[critical, open 10 d] lane:lane-nara:rg-143: ingest failed: Host is down",
        "[warning] timeout",
        "[warning, open up to 31 d] 2 alerts of lane:lane-govinfo:"
        " lane:lane-govinfo:b1, lane:lane-govinfo:b2",
        "[warning, open 12 d] orchestrator-rss: 1,078 MiB against 1,024 MiB",
        "[info, open 3 d] failed-for-good:itu: failed-for-good:itu failed",
        "[warning, open 0 d] odd:no-date: odd:no-date failed",
    ]
    # One lane's many old alerts are not the line another lane's alert disappears into, and a group
    # names its newest member beside its oldest.
    lanes = [_alert(f"lane:lane-govinfo:b{i}", "warning", 30 - i) for i in range(5)]
    lanes += [_alert("lane:lane-nara:new", "warning", 2, "NAS down"), _alert("lane:refresh:itu", "info", 4)]
    assert digest_lines(lanes, NOW)[1] == [
        "[warning, open up to 30 d] 5 alerts of lane:lane-govinfo: lane:lane-govinfo:b0,"
        " lane:lane-govinfo:b1, lane:lane-govinfo:b2, …; newest lane:lane-govinfo:b4 (26 d)",
        "[info, open 4 d] lane:refresh:itu: lane:refresh:itu failed",
        "[warning, open 2 d] lane:lane-nara:new: NAS down",
    ]
    # A long text (one alert that lists a hundred sources) is cut, and five fresh criticals are five lines.
    long = digest_lines([_alert("owner-action:x", "warning", 3, "kiwix-a, " * 200)], NOW)[1]
    assert len(long[0]) < 340
    assert long[0].endswith("…")
    burst = [_alert(f"lane:lane-nara:rg-{i}", "critical", 0.1, f"rg-{i} down") for i in range(5)]
    assert digest_lines(burst, NOW)[1] == [f"[critical] lane:lane-nara:rg-{i}: rg-{i} down" for i in range(5)]


def test_the_digest_puts_what_must_be_read_before_its_cut(tmp_path: Path, monkeypatch: Any) -> None:
    """The command prints 50 lines. With 60 new warnings, an old critical alert and an acknowledgement
    that ended were lines 61 and 63: cut. They come first, and a cut says how much it left out."""

    opened, run = _alerts_cli(tmp_path, monkeypatch)
    now = datetime.now(UTC)
    store = opened()
    for kind in range(20):
        for i in range(3):
            store.open_alert(
                f"kind{kind:02}:s{i}", "warning", f"new {kind}/{i}", {}, now - timedelta(hours=1)
            )
    store.open_alert(
        "crashed:open-library/1", "critical", "crashed twice", {}, now - timedelta(days=12, hours=1)
    )
    store.open_alert("stuck:kiwix-fr", "warning", "waiting", {}, now - timedelta(days=20))
    store.ack_alerts(
        key="stuck:kiwix-fr",
        prefix=None,
        until=now + timedelta(days=5),
        note="n",
        now=now - timedelta(days=1),
    )
    store.refresh_alert("stuck:kiwix-fr", "waiting for wsp retry", {})
    # A row some other writer left with a severity nobody knows is read as the worst, not the least.
    store.open_alert("odd:x", "error", "odd severity", {}, now - timedelta(hours=2))
    store.close()
    code, said = run("digest")
    assert code == 0
    printed = said.splitlines()
    assert printed[0] == (
        "61 new alert(s) in the last day (1 critical, 60 warning); 63 open in all (3 kind00, 3 kind01,"
        " 3 kind02, …); 2 critical open (oldest 12 d); 2 open for 7 days or more (oldest 20 d);"
        " 1 acknowledgement(s) ended."
    )
    assert printed[1:4] == [
        "  [severity 'error'] odd:x: odd severity",
        "  [critical, open 12 d] crashed:open-library/1: crashed twice",
        "  [ack ended: the alert changed or was raised again] stuck:kiwix-fr: waiting for wsp retry",
    ]
    assert len(printed) == 52
    assert printed[-1] == "  … and 14 more line(s): `wsp alerts list`"
    # More critical alerts than the command prints lines: not one of them is cut, nor the old one
    # behind them, nor the acknowledgement that ended.
    store = opened()
    for i in range(55):
        store.open_alert(
            f"lane:lane-nara:rg-{i:02}", "critical", "Host is down", {}, now - timedelta(hours=3)
        )
    store.close()
    printed = run("digest")[1].splitlines()
    assert printed[1:56] == [f"  [critical] lane:lane-nara:rg-{i:02}: Host is down" for i in range(55)]
    assert printed[56:] == [
        "  [severity 'error'] odd:x: odd severity",
        "  [critical, open 12 d] crashed:open-library/1: crashed twice",
        "  [ack ended: the alert changed or was raised again] stuck:kiwix-fr: waiting for wsp retry",
        "  … and 61 more line(s): `wsp alerts list`",
    ]


def test_the_digest_leaves_out_what_is_acknowledged_and_says_when_that_ended() -> None:
    """What the owner set aside until a date is counted, not listed. Not a critical alert, not an
    alert that says something else now, and not past its date: those are back in the lines."""
    known = _acked(_alert("no-checksums:rfc", "warning", 40, "rfc publishes no checksums"))
    changed = _acked(_alert("owner-action:kiwix-checksum", "warning", 20, "2 sources wait: a, b"))
    changed["message"] = "3 sources wait: a, b, c"
    worse = {**_acked(_alert("lane:lane-tcp:a", "warning", 9, "ingest failed")), "severity": "critical"}
    # Fixed since it was acknowledged and back today, word for word: news, not what was set aside.
    again = _acked(_alert("unit-failed:whisipedia-index.service", "warning", 0.1, "the index build failed"))
    ended = _acked(_alert("stuck:kiwix-fr", "warning", 25, "waiting"), days_ago=20, until_days=-0.5)
    long_over = _acked(_alert("stuck:kiwix-ru", "warning", 25, "waiting"), days_ago=20, until_days=-5)
    summary, lines = digest_lines([known, again, changed, worse, ended, long_over], NOW)
    assert summary == (
        "1 new alert(s) in the last day (1 warning); 5 open in all (2 stuck, 1 lane, 1 owner-action, …);"
        " 1 critical open (oldest 9 d); 4 open for 7 days or more (oldest 25 d);"
        " 4 acknowledgement(s) ended; 1 acknowledged."
    )
    # An acknowledgement that ended is named every day, not only on the day it ended (kiwix-ru's was
    # five days ago): a digest that did not run that day is not the end of it.
    assert lines == [
        "[critical, open 9 d] lane:lane-tcp:a: ingest failed",
        "[ack ended: the alert changed or was raised again] owner-action:kiwix-checksum:"
        " 3 sources wait: a, b, c",
        "[ack ended: its date passed] stuck:kiwix-fr: waiting",
        "[ack ended: its date passed] stuck:kiwix-ru: waiting",
        "[ack ended: the alert changed or was raised again] unit-failed:whisipedia-index.service:"
        " the index build failed",
        "[warning] the index build failed",
        "[warning, open up to 25 d] 2 alerts of stuck: stuck:kiwix-fr, stuck:kiwix-ru",
        "[warning, open 20 d] owner-action:kiwix-checksum: 3 sources wait: a, b, c",
    ]
    # A database from before acknowledgements (no such columns): everything is shown.
    plain = [_alert("no-checksums:rfc", "warning", 40)]
    assert digest_lines(plain, NOW)[0].endswith("1 open in all; 1 open for 7 days or more (oldest 40 d).")
