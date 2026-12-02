"""wsp quality run: a drop is measured against the best recent run, not only the previous one; a slower
search against the best quiet run, never one beside the index build."""

from __future__ import annotations

import argparse
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from wsp_cli.quality import REGRESSION, baseline, regression


def test_a_drop_stays_a_drop_until_quality_recovers(tmp_path: Path) -> None:
    """2026-10-26 review #46: week 3 at the same low score resolved week 2's alert."""
    for name, score in (("2026-10-01.json", 0.62), ("2026-10-08.json", 0.55), ("2026-10-15.json", 0.55)):
        (tmp_path / name).write_text(json.dumps({"ndcg10": score}))
    best = baseline(tmp_path, "2026-10-22.json")
    assert best is not None
    assert best["ndcg10"] == 0.62
    fallen = regression(0.55, best)
    assert fallen is not None
    assert fallen > REGRESSION  # still a regression in week 4
    back = regression(0.61, best)
    assert back is not None
    assert back <= REGRESSION  # recovered


def test_latency_is_measured_against_the_best_quiet_run_only(tmp_path: Path) -> None:
    """2026-11-05 deep dive: the 11-01 run sat inside a catch-up index build; reports from before the
    contention was recorded are not a baseline."""
    from wsp_cli.quality import latency_baseline, latency_regressed

    rows: tuple[tuple[str, dict[str, Any]], ...] = (
        ("2026-10-14.json", {"p50_ms": 3336.0}),  # contention not recorded
        ("2026-11-08.json", {"p50_ms": 4000.0, "contended": []}),
        ("2026-11-15.json", {"p50_ms": 900.0, "contended": ["index"]}),  # beside the build
        ("2026-11-22.json", {"p50_ms": 3500.0, "contended": []}),
    )
    for name, row in rows:
        (tmp_path / name).write_text(json.dumps(row))
    assert latency_baseline(tmp_path, "2026-12-01.json") == 3500.0
    assert latency_baseline(tmp_path, "2026-11-10.json") == 4000.0
    assert latency_baseline(tmp_path, "2026-11-01.json") is None
    assert latency_baseline(tmp_path, "2026-12-01.json", runs=1) == 3500.0
    assert latency_regressed(7001.0, 3500.0)
    assert not latency_regressed(7000.0, 3500.0)
    assert not latency_regressed(1900.0, 100.0)  # 19 times slower, but under 2 s: no news


def test_the_run_waits_for_the_index_build_within_its_cap(tmp_path: Path) -> None:
    from wsp_cli.locks import exclusive
    from wsp_cli.quality import wait_for_build

    clock = [0.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    assert wait_for_build(tmp_path, sleep=sleep, monotonic=lambda: clock[0]) == 0.0  # nothing held
    with exclusive(tmp_path, "index"):
        waited = wait_for_build(tmp_path, wait=3600, poll=300, sleep=sleep, monotonic=lambda: clock[0])
    assert waited == 3600.0  # capped: the run goes on, recorded as contended


def test_a_slower_quiet_run_opens_the_latency_warning_and_a_busy_one_says_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import wsp_oracle.evaluation as evaluation
    from wsp_cli import bootstrap, quality
    from wsp_cli.locks import exclusive, lock_dir_for
    from wsp_oracle.evaluation import EvalReport
    from wsp_orchestrator.store import StateStore

    state_db = tmp_path / "state" / "orchestrator.sqlite3"
    state_db.parent.mkdir()
    StateStore(state_db, check_local=False).close()
    cfg = {
        "orchestrator": {"state_db": str(state_db)},
        "index": {"root": str(tmp_path / "index")},
        # This test is about "slower than before" alone: the absolute line and the ceiling are off.
        "quality": {"latency_warn_p50_ms": 0, "latency_warn_p95_ms": 0, "baseline_ceiling_ms": 0},
    }
    p50 = [0.0]

    def load(_lay: object) -> dict[str, Any]:
        return cfg

    def evaluate(*_a: object, **_k: object) -> EvalReport:
        return EvalReport("api", 1, 0.6, 0.7, 0.5, p50[0], p50[0], p50[0])

    def nothing(_arg: object) -> list[object]:
        return []

    monkeypatch.setattr(bootstrap, "load", load)
    monkeypatch.setattr(evaluation, "evaluate", evaluate)
    monkeypatch.setattr(evaluation, "api_searcher", nothing)
    monkeypatch.setattr(evaluation, "load_gold", nothing)
    week = iter(range(10))

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Clock:  # one run a week
            return cls(2026, 11, 8, 8, 17, tzinfo=UTC) + timedelta(weeks=next(week))

    monkeypatch.setattr(quality, "datetime", Clock)
    args = argparse.Namespace(config_dir=tmp_path, api="http://x", gold=None, alerts=True)

    def run(ms: float) -> str:
        p50[0] = ms
        out = io.StringIO()
        assert quality.cmd_quality_run(args, out) == 0
        return out.getvalue()

    def latency_alert() -> list[dict[str, Any]]:
        store = StateStore(state_db, check_local=False)
        try:
            return [dict(r) for r in store.query("SELECT * FROM alerts WHERE key = 'quality:latency'")]
        finally:
            store.close()

    run(3000.0)  # the first quiet run: the baseline
    assert "median latency 9000 ms; the best of the quiet runs 3000 ms" in run(9000.0)
    (opened,) = latency_alert()
    assert opened["resolved_at"] is None
    assert "median 9.0 s against 3.0 s" in opened["message"]

    def no_wait(_lock_dir: Path) -> float:  # the build outlived the run's wait
        return 0.0

    monkeypatch.setattr(quality, "wait_for_build", no_wait)
    with exclusive(lock_dir_for(tmp_path / "index"), "index"):
        assert "latency not judged: index ran beside it" in run(2500.0)
    assert latency_alert()[0]["resolved_at"] is None  # a run beside the index build resolves nothing
    saved = sorted((tmp_path / "state" / "quality").glob("*.json"))
    assert json.loads(saved[-1].read_text())["contended"] == ["index"]
    run(4000.0)  # quiet, within twice the baseline
    assert latency_alert()[0]["resolved_at"] is not None


def test_ingest_beside_a_run_is_recorded_but_latency_is_still_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-11-05 review: the lanes hold the ingest lock nearly all day; a run gated on it was never
    judged and never made a baseline, so the slowdown the latency warning is for stayed silent."""
    import wsp_oracle.evaluation as evaluation
    from wsp_cli import bootstrap, quality
    from wsp_cli.locks import exclusive, lock_dir_for
    from wsp_oracle.evaluation import EvalReport
    from wsp_orchestrator.store import StateStore

    state_db = tmp_path / "state" / "orchestrator.sqlite3"
    state_db.parent.mkdir()
    StateStore(state_db, check_local=False).close()
    cfg = {
        "orchestrator": {"state_db": str(state_db)},
        "index": {"root": str(tmp_path / "index")},
        # This test is about "slower than before" alone: the absolute line and the ceiling are off.
        "quality": {"latency_warn_p50_ms": 0, "latency_warn_p95_ms": 0, "baseline_ceiling_ms": 0},
    }
    p50 = [0.0]

    def load(_lay: object) -> dict[str, Any]:
        return cfg

    def evaluate(*_a: object, **_k: object) -> EvalReport:
        return EvalReport("api", 1, 0.6, 0.7, 0.5, p50[0], p50[0], p50[0])

    def nothing(_arg: object) -> list[object]:
        return []

    monkeypatch.setattr(bootstrap, "load", load)
    monkeypatch.setattr(evaluation, "evaluate", evaluate)
    monkeypatch.setattr(evaluation, "api_searcher", nothing)
    monkeypatch.setattr(evaluation, "load_gold", nothing)
    week = iter(range(10))

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Clock:
            return cls(2026, 11, 8, 8, 17, tzinfo=UTC) + timedelta(weeks=next(week))

    monkeypatch.setattr(quality, "datetime", Clock)
    args = argparse.Namespace(config_dir=tmp_path, api="http://x", gold=None, alerts=True)

    def run(ms: float) -> str:
        p50[0] = ms
        out = io.StringIO()
        assert quality.cmd_quality_run(args, out) == 0
        return out.getvalue()

    def latency_alert() -> list[dict[str, Any]]:
        store = StateStore(state_db, check_local=False)
        try:
            return [dict(r) for r in store.query("SELECT * FROM alerts WHERE key = 'quality:latency'")]
        finally:
            store.close()

    lock_dir = lock_dir_for(tmp_path / "index")
    with exclusive(lock_dir, "ingest"):  # held at the run's start and its end, as the lanes hold it
        run(4000.0)  # the baseline, though ingest ran beside it
        out = run(16000.0)
    assert "latency not judged" not in out
    assert "median latency 16000 ms (ingest ran beside it); the best of the quiet runs 4000 ms" in out
    (opened,) = latency_alert()
    assert opened["resolved_at"] is None
    saved = [json.loads(p.read_text()) for p in sorted((tmp_path / "state" / "quality").glob("*.json"))]
    assert [(r["contended"], r["ingest_busy"]) for r in saved] == [([], True), ([], True)]
    assert run(5000.0).count("ingest ran beside it") == 0  # ingest done: judged, recovered
    assert latency_alert()[0]["resolved_at"] is not None


def _state(alert: Any, key: str) -> str:
    """ "none", "open" or "resolved": where the alert ``key`` stands."""
    row = alert(key)
    return "none" if row is None else "open" if row["resolved_at"] is None else "resolved"


def _quality_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: dict[str, Any] | None = None
) -> Any:
    """``wsp quality run --alerts`` once a week over a fresh state: (run(p50, p95) -> output,
    alert(key) -> row or None, state_db). ``lines``: the ``[quality]`` section (None: the defaults)."""
    import wsp_oracle.evaluation as evaluation
    from wsp_cli import bootstrap, quality
    from wsp_oracle.evaluation import EvalReport
    from wsp_orchestrator.store import StateStore

    state_db = tmp_path / "state" / "orchestrator.sqlite3"
    state_db.parent.mkdir()
    StateStore(state_db, check_local=False).close()
    cfg: dict[str, Any] = {
        "orchestrator": {"state_db": str(state_db)},
        "index": {"root": str(tmp_path / "index")},
    }
    if lines is not None:
        cfg["quality"] = lines
    measured = [0.0, 0.0]

    def load(_lay: object) -> dict[str, Any]:
        return cfg

    def evaluate(*_a: object, **_k: object) -> EvalReport:
        if measured[0] < 0:  # the library does not answer
            raise ConnectionRefusedError("[Errno 111] Connection refused")
        return EvalReport("api", 150, 0.6, 0.7, 0.5, measured[0], measured[1], measured[1])

    def nothing(_arg: object) -> list[object]:
        return []

    monkeypatch.setattr(bootstrap, "load", load)
    monkeypatch.setattr(evaluation, "evaluate", evaluate)
    monkeypatch.setattr(evaluation, "api_searcher", nothing)
    monkeypatch.setattr(evaluation, "load_gold", nothing)
    week = iter(range(50))

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Clock:  # one run a week
            return cls(2026, 11, 8, 8, 17, tzinfo=UTC) + timedelta(weeks=next(week))

    monkeypatch.setattr(quality, "datetime", Clock)
    args = argparse.Namespace(config_dir=tmp_path, api="http://x", gold=None, alerts=True)

    def run(p50: float, p95: float | None = None) -> str:
        measured[:] = [p50, p50 if p95 is None else p95]
        out = io.StringIO()
        assert quality.cmd_quality_run(args, out) == 0
        return out.getvalue()

    def alert(key: str) -> dict[str, Any] | None:
        store = StateStore(state_db, check_local=False)
        try:
            rows = [dict(r) for r in store.query("SELECT * FROM alerts WHERE key = ?", (key,))]
        finally:
            store.close()
        return rows[0] if rows else None

    return run, alert, state_db


def test_a_slow_run_opens_quality_slow_without_any_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-11-08: the weekly run measured a median of 11.3 s and a p95 of 20.5 s and raised nothing:
    the only latency alert compared a run with earlier ones, there was none, and from then on 11.3 s
    was the baseline. A run is also held against an absolute line, which needs no earlier run."""
    run, alert, _ = _quality_runs(tmp_path, monkeypatch)
    out = run(11305.2, 20521.0)
    assert "latency against the absolute line: median 11.3 s over 2.0 s, p95 20.5 s over 8.0 s" in out
    opened = alert("quality:slow")
    assert opened is not None
    assert (opened["severity"], opened["resolved_at"]) == ("warning", None)
    assert "median 11.3 s over 2.0 s, p95 20.5 s over 8.0 s" in opened["message"]
    # The next week it is far worse. The alert is open, so nothing new is raised: its text must say
    # what was measured now, not what was measured the first week.
    run(30000.0, 61000.0)
    worse = alert("quality:slow")
    assert worse is not None
    assert "median 30.0 s over 2.0 s, p95 61.0 s over 8.0 s" in worse["message"]
    assert (worse["raised_at"], worse["resolved_at"]) == (opened["raised_at"], None)
    # Only the p95 over its line is slow as well.
    assert "latency against the absolute line: p95 9.0 s over 8.0 s" in run(1500.0, 9000.0)
    only = alert("quality:slow")
    assert only is not None
    assert only["resolved_at"] is None
    assert "median" not in only["message"].split("(")[0]


def test_a_run_under_both_lines_resolves_quality_slow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, alert, _ = _quality_runs(tmp_path, monkeypatch)
    run(6200.0, 24000.0)
    assert _state(alert, "quality:slow") == "open"
    assert "latency against the absolute line: within it" in run(1800.0, 7900.0)
    assert _state(alert, "quality:slow") == "resolved"


def test_a_run_beside_the_index_build_neither_opens_nor_resolves_quality_slow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wsp_cli import quality
    from wsp_cli.locks import exclusive, lock_dir_for

    run, alert, _ = _quality_runs(tmp_path, monkeypatch)

    def no_wait(_lock_dir: Path) -> float:  # the build outlived the run's wait
        return 0.0

    monkeypatch.setattr(quality, "wait_for_build", no_wait)
    lock_dir = lock_dir_for(tmp_path / "index")
    with exclusive(lock_dir, "index"):
        out = run(30000.0, 60000.0)
    assert "latency not judged: index ran beside it" in out
    assert "absolute line" not in out
    assert alert("quality:slow") is None, "a slow run beside the build opens nothing"
    run(9000.0, 20000.0)
    assert _state(alert, "quality:slow") == "open"
    with exclusive(lock_dir, "index"):
        run(500.0, 900.0)
    assert _state(alert, "quality:slow") == "open", "nor does a fast one resolve it"


def test_a_report_over_the_ceiling_is_never_the_latency_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first quiet report ever saved had a median of 11.3 s, so "twice the best quiet run" was
    22.6 s. A run over the ceiling is not a baseline; the first run under it is."""
    from wsp_cli.quality import latency_baseline
    from wsp_orchestrator.store import StateStore

    run, alert, state_db = _quality_runs(tmp_path, monkeypatch)
    directory = tmp_path / "state" / "quality"
    run(11305.0)
    assert latency_baseline(directory, "9") == 11305.0, "without a ceiling, as it was"
    assert latency_baseline(directory, "9", ceiling_ms=2000.0) is None
    out = run(15000.0)
    assert "the best of the quiet runs" not in out, "nothing to compare with yet"
    assert alert("quality:latency") is None
    run(1500.0)  # a healthy quiet run: the baseline from now on
    out = run(3500.0)
    assert "median latency 3500 ms; the best of the quiet runs 1500 ms" in out
    assert _state(alert, "quality:latency") == "open", "slower than before, relative"
    assert _state(alert, "quality:slow") == "open", "and over the line, absolute"
    # An older "slower than before" alert with no baseline left to judge it by: a run within the
    # absolute line closes it; a run over the line leaves it beside quality:slow.
    for path in directory.glob("*.json"):
        path.unlink()
    run(9000.0)
    assert _state(alert, "quality:latency") == "open"
    run(1200.0)
    assert _state(alert, "quality:latency") == "resolved"
    StateStore(state_db, check_local=False).close()


def test_zero_turns_each_absolute_line_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from wsp_cli.quality import too_slow

    assert too_slow(11305.0, 20521.0, 0, 0) is None
    assert too_slow(11305.0, 20521.0, 0, 8000) == "p95 20.5 s over 8.0 s"
    assert too_slow(11305.0, 20521.0, 2000, 0) == "median 11.3 s over 2.0 s"
    assert too_slow(2000.0, 8000.0, 2000, 8000) is None, "on the line is within it"
    off = {"latency_warn_p50_ms": 0, "latency_warn_p95_ms": 0, "baseline_ceiling_ms": 0}
    run, alert, _ = _quality_runs(tmp_path, monkeypatch, off)
    out = run(11305.0, 20521.0)
    assert "absolute line" not in out
    assert alert("quality:slow") is None


def test_a_line_nobody_can_read_is_the_default_not_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A typo in the configuration must not silence the alert."""
    odd = {"latency_warn_p50_ms": "2s", "latency_warn_p95_ms": -1}
    run, alert, _ = _quality_runs(tmp_path, monkeypatch, odd)
    assert "median 11.3 s over 2.0 s, p95 20.5 s over 8.0 s" in run(11305.0, 20521.0)
    assert alert("quality:slow") is not None


def test_a_run_that_measured_nothing_resolves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No query was asked (the run's budget went on waiting): a median of 0 is not a fast search."""
    from wsp_orchestrator.store import StateStore

    run, alert, state_db = _quality_runs(tmp_path, monkeypatch)
    run(9000.0, 30000.0)
    store = StateStore(state_db, check_local=False)
    store.open_alert("quality:latency", "warning", "search got slower", {}, datetime(2026, 11, 1, tzinfo=UTC))
    store.close()
    out = run(0.0, 0.0)
    assert "latency against the absolute line: not judged" in out
    assert _state(alert, "quality:slow") == "open"
    assert _state(alert, "quality:latency") == "open"


def test_a_run_that_cannot_reach_the_library_raises_an_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slowest search there is: the API down, or one query outlasting every retry. The run
    ended with nothing saved and nothing raised, and its unit failing told nobody."""
    run, alert, _ = _quality_runs(tmp_path, monkeypatch)
    run(9000.0, 30000.0)
    with pytest.raises(ConnectionRefusedError):
        run(-1.0)
    failed = alert("quality:run-failed")
    assert failed is not None
    assert failed["resolved_at"] is None
    assert "could not finish: ConnectionRefusedError" in failed["message"]
    assert _state(alert, "quality:slow") == "open", "what was open stays open"
    run(0.0)  # a run that asked nothing has not shown the library is back
    assert _state(alert, "quality:run-failed") == "open"
    run(1500.0, 3000.0)
    assert _state(alert, "quality:run-failed") == "resolved"


def test_the_ceiling_never_leaves_a_slowdown_with_nothing_to_catch_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ceiling takes slow runs out of the baseline because the median line says "slow" in their
    place. With the lines off, or a line raised above the ceiling, it must not also take away the
    comparison with earlier runs: 6 s becoming 60 s would raise nothing at all."""
    off = {"latency_warn_p50_ms": 0, "latency_warn_p95_ms": 0}  # the ceiling left at its default
    run, alert, _ = _quality_runs(tmp_path, monkeypatch, off)
    run(6000.0)
    out = run(60000.0)
    assert "median latency 60000 ms; the best of the quiet runs 6000 ms" in out
    assert _state(alert, "quality:latency") == "open"


def test_a_raised_line_raises_the_ceiling_with_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    near = {"latency_warn_p50_ms": 12000, "latency_warn_p95_ms": 25000}  # a line near November's values
    run, alert, _ = _quality_runs(tmp_path, monkeypatch, near)
    assert "latency against the absolute line: within it" in run(3000.0, 9000.0)
    out = run(11000.0, 20000.0)  # under the line, and nearly four times slower than last week
    assert "the best of the quiet runs 3000 ms" in out
    assert _state(alert, "quality:latency") == "open"
    assert alert("quality:slow") is None


def test_the_shipped_configuration_and_the_code_agree_and_odd_values_are_the_default() -> None:
    import tomllib

    from wsp_cli import quality

    root = Path(__file__).resolve().parents[3]
    shipped = tomllib.loads((root / "config" / "default.toml").read_text(encoding="utf-8"))["quality"]
    assert shipped == {
        "latency_warn_p50_ms": quality.WARN_P50_MS,
        "latency_warn_p95_ms": quality.WARN_P95_MS,
        "baseline_ceiling_ms": quality.BASELINE_CEILING_MS,
    }
    ms = quality._ms  # pyright: ignore[reportPrivateUsage]
    for odd in ("2s", -1, float("inf"), float("nan"), "inf", True, False, None, [2000]):
        assert ms({"x": odd}, "x", 2000.0) == 2000.0, odd
    assert ms({"x": 0}, "x", 2000.0) == 0.0, "0 is off, said on purpose"
    assert ms({"x": "3500"}, "x", 2000.0) == 3500.0
    assert ms({}, "x", 2000.0) == 2000.0
