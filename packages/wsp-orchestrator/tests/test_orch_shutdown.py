"""The daemon stops promptly on SIGTERM (systemd TimeoutStopSec=120; target < 15 s)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from wsp_core.model import Generation, ReleaseState, SourceSpec
from wsp_orchestrator.clock import ManualClock
from wsp_orchestrator.jobs import JobKind
from wsp_orchestrator.orchestrator import Orchestrator
from wsp_orchestrator.pipeline import ABANDONED_STEPS_META, RefineResult
from wsp_orchestrator.settings import OrchestratorSettings
from wsp_orchestrator.testing import FakeFetcher, FakeWorld, make_settings, make_spec


def test_default_grace_is_well_under_systemd_timeout() -> None:
    cfg = {"orchestrator": {"state_db": "/nonexistent/x.sqlite3", "workdir": "/nonexistent/w"}}
    assert OrchestratorSettings.from_config(cfg).shutdown_grace_seconds <= 10


def _orchestrator(
    tmp_path: Path, scrub: Callable[[int, int], None], **extra: Any
) -> tuple[Orchestrator, FakeWorld]:
    clock = ManualClock(datetime(2026, 10, 15, tzinfo=UTC))
    world = FakeWorld.build(tmp_path, clock, [make_spec("src")])
    wiring = world.wiring(**extra)
    wiring.scrub = scrub
    orch = Orchestrator(make_settings(tmp_path, scrub_slices=1), wiring, clock=clock, check_local=False)
    return orch, world


def _start_scrub(orch: Orchestrator) -> None:
    orch.queue.enqueue(JobKind.SCRUB_SLICE, "0", now=orch.clock.now(), payload={"slice": 0, "slices": 1})
    assert orch.dispatch() >= 1


def test_cooperative_job_is_cancelled_and_finishes(tmp_path: Path) -> None:
    stop = threading.Event()
    started = threading.Event()

    def scrub(index: int, count: int) -> None:
        started.set()
        stop.wait(3600)  # a scrub that honours its should_stop

    orch, _ = _orchestrator(tmp_path, scrub, on_shutdown=[stop.set])
    _start_scrub(orch)
    assert started.wait(5)
    t0 = time.monotonic()
    assert orch.shutdown(grace_seconds=5) is True
    assert time.monotonic() - t0 < 2
    orch.close()


def test_stubborn_job_is_abandoned_after_the_grace_period(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()

    def scrub(index: int, count: int) -> None:
        started.set()
        release.wait(3600)  # ignores cancellation

    orch, _ = _orchestrator(tmp_path, scrub)
    _start_scrub(orch)
    assert started.wait(5)
    t0 = time.monotonic()
    assert orch.shutdown(grace_seconds=0.5) is False
    assert time.monotonic() - t0 < 2
    assert all(t.daemon for t in threading.enumerate() if t.name.startswith("wsp-job"))
    fetcher = orch.wiring.fetcher
    assert isinstance(fetcher, FakeFetcher)
    assert fetcher.cancelled  # the fetcher's cancel() was called too
    release.set()
    orch.close()


@pytest.mark.skipif(sys.platform != "linux", reason="POSIX signals")
def test_daemon_exits_within_15s_of_sigterm_even_with_a_stubborn_job(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    orch = {
        "state_db": str(tmp_path / "state" / "o.sqlite3"),
        "workdir": str(tmp_path / "work"),
        "metrics_path": str(tmp_path / "metrics" / "o.prom"),
        "poll_interval_seconds": 0.05,
        "scrub_slices": 1,
        "shutdown_grace_seconds": 3,
        "wiring": "wsp_orchestrator.testing:stubborn_wiring",
    }
    text = '[acquirer]\ncycle = "monthly"\n[orchestrator]\n' + "".join(
        f"{k} = {json.dumps(v)}\n" for k, v in orch.items()
    )
    (cfg_dir / "default.toml").write_text(text)
    env = {**os.environ, "WSP_NO_LOCAL_CONFIG": "1"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "wsp_orchestrator.daemon", "--config-dir", str(cfg_dir)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        marker = tmp_path / "work" / "stubborn-started"
        deadline = time.monotonic() + 30
        while not marker.exists() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.05)
        assert marker.exists(), "the stubborn job never started"
        t0 = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        code = proc.wait(timeout=15)
        elapsed = time.monotonic() - t0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert elapsed < 15
    assert code == 0
    assert proc.stderr is not None
    log = proc.stderr.read().decode()
    assert "shutdown grace expired" in log
    assert "non-daemon threads still running" in log


# --- the stop is recorded at the request, not after the grace (2026-11-10) ---------------------------
# The VM was gone 5 s after SIGTERM, inside the 10 s grace: the running mark was still set and the
# steps left running were not written down, so the next start saw an unclean stop and counted a
# crash for each of them.


class _Killed(BaseException):
    """The process is gone (the VM stopped) at this point."""


def _stuck_in_refine(tmp_path: Path) -> tuple[Orchestrator, FakeWorld, threading.Event]:
    """A started daemon whose one release sits in a refine that ignores cancellation."""
    clock = ManualClock(datetime(2026, 11, 10, tzinfo=UTC))
    world = FakeWorld.build(tmp_path, clock, [make_spec("src")])
    world.adapters["src"].add_release("2026-10-01", {"a.zim": b"a" * 1000})
    orch = Orchestrator(
        make_settings(tmp_path, scrub_slices=1), world.wiring(), clock=clock, check_local=False
    )
    started, release = threading.Event(), threading.Event()

    def refine(source: SourceSpec, generation: Generation, generation_dir: Path) -> RefineResult:
        started.set()
        release.wait(3600)
        return world.refinery.refine(source, generation, generation_dir)

    orch.pipeline.refine = refine
    orch.start()
    deadline = time.monotonic() + 20
    while not started.is_set() and time.monotonic() < deadline:
        orch.scheduler.tick()
        orch.dispatch()
        started.wait(0.02)
    assert started.is_set(), "the release never reached its refine step"
    return orch, world, release


def _step_token(orch: Orchestrator) -> str:
    rec = orch.store.get_release("src", "2026-10-01")
    assert rec is not None
    assert rec.step_token is not None
    return rec.step_token


def test_a_shutdown_request_is_recorded_before_the_grace(tmp_path: Path) -> None:
    orch, _, release = _stuck_in_refine(tmp_path)
    token = _step_token(orch)
    assert orch.store.get_meta("daemon:running") is not None
    stopper = threading.Thread(target=orch.shutdown, kwargs={"grace_seconds": 30}, daemon=True)
    stopper.start()

    def recorded() -> bool:
        return orch.store.get_meta("daemon:running") is None and token in json.loads(
            orch.store.get_meta(ABANDONED_STEPS_META) or "[]"
        )

    deadline = time.monotonic() + 5
    while not recorded() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert recorded(), "nothing was recorded within 5 s of the request"
    assert stopper.is_alive(), "recorded during the grace, not after it"
    release.set()
    stopper.join(20)
    assert not stopper.is_alive()
    orch.close()


def test_a_daemon_killed_during_its_grace_starts_clean(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    orch, world, _ = _stuck_in_refine(tmp_path)

    def gone() -> int:
        raise _Killed

    orch.running_jobs = gone  # type: ignore[method-assign] - the first thing the grace loop asks
    with pytest.raises(_Killed):
        orch.shutdown(grace_seconds=30)
    # the kernel drops the dead process's flock; its job thread never gets to write anything
    assert orch._daemon_lock is not None  # pyright: ignore[reportPrivateUsage]
    os.close(orch._daemon_lock)  # pyright: ignore[reportPrivateUsage]
    orch._daemon_lock = None  # pyright: ignore[reportPrivateUsage]
    orch.store.close()
    orch.waker.close()

    again = Orchestrator(
        make_settings(tmp_path, scrub_slices=1), world.wiring(), clock=orch.clock, check_local=False
    )
    with caplog.at_level("INFO", logger="wsp.orchestrator"):
        again.start()
    [started] = [r for r in caplog.records if r.getMessage() == "orchestrator started"]
    fields: dict[str, Any] = started.fields  # type: ignore[attr-defined]
    assert fields["unclean_previous_stop"] is False
    assert fields["crashed_steps"] == 0
    assert json.loads(again.store.get_meta("daemon:unclean_starts") or "[]") == []
    rec = again.store.get_release("src", "2026-10-01")
    assert rec is not None
    assert (rec.state, rec.crash_count, rec.step_token) == (ReleaseState.SEALED, 0, None)
    assert "crashed:src/2026-10-01" not in again.alerter.open_keys()
    again.close()


# --- a stop that does not finish has an end (2026-12-02) ----------------------------------------------
# The daemon was over its MemoryHigh and throttled by the kernel: the SIGTERM handler ran 81 s late,
# the main thread did not reach the end of shutdown() in the 39 s left, systemd sent SIGKILL at
# TimeoutStopSec and the next start logged unclean_previous_stop.


def test_a_stop_the_main_thread_does_not_finish_is_recorded_and_ends_the_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wsp_orchestrator import daemon

    clock = ManualClock(datetime(2026, 10, 15, tzinfo=UTC))
    world = FakeWorld.build(tmp_path, clock, [make_spec("src")])
    settings = make_settings(tmp_path)
    config = {
        "acquirer": {"cycle": "quarterly", "user_agent": "Whisipedia-test/0", "health_probe_interval": "P2W"},
        "orchestrator": {
            "state_db": str(settings.state_db),
            "workdir": str(settings.workdir),
            "poll_interval_seconds": 0.05,
            "shutdown_grace_seconds": 0.1,
        },
    }
    monkeypatch.setattr(daemon, "STOP_DEADLINE_MARGIN_SECONDS", 0.2)
    released = threading.Event()
    seen: dict[str, Any] = {}

    def stuck(self: Orchestrator, grace_seconds: float | None = None) -> bool:
        seen["orch"] = self
        seen["mark_at_stop"] = self.store.get_meta("daemon:running")
        released.wait(30)  # the main thread, not getting anywhere
        return False

    monkeypatch.setattr(Orchestrator, "shutdown", stuck)
    exits: list[tuple[int, str | None, bool]] = []

    def hard_exit(code: int) -> None:  # stands for os._exit: what the process left behind
        orch = seen["orch"]
        exits.append((code, orch.store.get_meta("daemon:running"), orch.stopping.is_set()))
        released.set()

    stop = threading.Event()
    timer = threading.Timer(0.3, stop.set)
    timer.start()
    t0 = time.monotonic()
    try:
        daemon.run(
            config,
            wiring=world.wiring(),
            clock=clock,
            stop=stop,
            install_signals=False,
            check_local=False,
            hard_exit=hard_exit,
        )
    finally:
        timer.cancel()
        released.set()
    assert seen["mark_at_stop"] is not None  # the stop had not been recorded by anyone
    assert exits == [(0, None, True)]  # left on its own, the stop written down as a clean one
    assert time.monotonic() - t0 < 10


def test_a_stop_that_finishes_in_time_is_not_cut_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wsp_orchestrator import daemon

    clock = ManualClock(datetime(2026, 10, 15, tzinfo=UTC))
    world = FakeWorld.build(tmp_path, clock, [make_spec("src")])
    settings = make_settings(tmp_path)
    config = {
        "acquirer": {"cycle": "quarterly", "user_agent": "Whisipedia-test/0", "health_probe_interval": "P2W"},
        "orchestrator": {
            "state_db": str(settings.state_db),
            "workdir": str(settings.workdir),
            "poll_interval_seconds": 0.05,
            "shutdown_grace_seconds": 0.1,
        },
    }
    monkeypatch.setattr(daemon, "STOP_DEADLINE_MARGIN_SECONDS", 0.3)
    exits: list[int] = []
    stop = threading.Event()
    timer = threading.Timer(0.2, stop.set)
    timer.start()
    try:
        code = daemon.run(
            config,
            wiring=world.wiring(),
            clock=clock,
            stop=stop,
            install_signals=False,
            check_local=False,
            hard_exit=exits.append,
        )
    finally:
        timer.cancel()
    time.sleep(0.8)  # well past the deadline
    assert (code, exits) == (0, [])
    assert not [t for t in threading.enumerate() if t.name == "wsp-stop-deadline"]


def test_the_deadline_runs_from_the_arrival_of_the_signal_not_from_its_handler(tmp_path: Path) -> None:
    """On 2026-12-02 the Python handler ran 81 s after SIGTERM. The interpreter writes the signal's
    number to the wakeup pipe the instant it arrives: that starts the clock, with the main thread
    doing nothing at all (no handler has run, `stop` was never set), and the stop is recorded."""
    from wsp_orchestrator import daemon

    orch, _ = _orchestrator(tmp_path, lambda index, count: None)
    orch.start()
    read_fd, write_fd = os.pipe()
    exits: list[tuple[int, str | None, bool]] = []
    done = threading.Event()

    def hard_exit(code: int) -> None:
        exits.append((code, orch.store.get_meta("daemon:running"), orch.stopping.is_set()))
        done.set()

    def asked() -> bool:
        try:
            return daemon.signal_arrived(read_fd, orch)
        finally:
            os.close(read_fd)

    thread = threading.Thread(
        target=daemon.stop_deadline, args=(orch, asked, threading.Event(), 0.2, hard_exit), daemon=True
    )
    thread.start()
    try:
        os.write(write_fd, bytes([signal.SIGCHLD]))  # another signal wakes the loop, starts nothing
        time.sleep(0.5)
        assert exits == []
        assert orch.store.get_meta("daemon:running") is not None
        os.write(write_fd, bytes([signal.SIGTERM]))
        assert done.wait(10)
        assert exits == [(0, None, True)]
        assert orch.waker.wait(0)  # and the main loop was woken for it
    finally:
        os.close(write_fd)
        thread.join(5)
        orch.close()


def test_a_daemon_that_ends_without_a_signal_leaves_no_deadline_thread(tmp_path: Path) -> None:
    from wsp_orchestrator import daemon

    orch, _ = _orchestrator(tmp_path, lambda index, count: None)
    read_fd, write_fd = os.pipe()
    exits: list[int] = []

    def asked() -> bool:
        try:
            return daemon.signal_arrived(read_fd, orch)
        finally:
            os.close(read_fd)

    thread = threading.Thread(
        target=daemon.stop_deadline, args=(orch, asked, threading.Event(), 0.0, exits.append), daemon=True
    )
    thread.start()
    os.close(write_fd)
    thread.join(5)
    orch.close()
    assert (thread.is_alive(), exits) == (False, [])


# --- verification of 2026-12-03: the same, in a real process with a real SIGTERM ----------------------

_STUCK_MAIN_THREAD = """
import sys, threading
from wsp_orchestrator import daemon
from wsp_orchestrator.orchestrator import Orchestrator

print("daemon module:", daemon.__file__, file=sys.stderr, flush=True)
daemon.STOP_DEADLINE_MARGIN_SECONDS = 1.0


def stuck(self):
    open(sys.argv[2], "w").close()
    threading.Event().wait()  # the main thread in a call that never returns


Orchestrator.dispatch = stuck
raise SystemExit(daemon.main(["--config-dir", sys.argv[1]]))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="POSIX signals")
def test_a_daemon_whose_main_thread_is_stuck_leaves_by_itself_after_sigterm_and_starts_clean(
    tmp_path: Path,
) -> None:
    """Nothing faked but the place where the main thread hangs: the signal reaches the deadline
    thread through the wakeup pipe, the process ends with code 0 long before systemd would kill it
    (``TimeoutStopSec`` 120 s; here the grace is 0.2 s and the margin 1 s), and the state DB it leaves
    says the stop was a clean one. Without the deadline the process stays until it is killed."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    state_db = tmp_path / "state" / "o.sqlite3"
    orch = {
        "state_db": str(state_db),
        "workdir": str(tmp_path / "work"),
        "metrics_path": str(tmp_path / "metrics" / "o.prom"),
        "poll_interval_seconds": 0.05,
        "shutdown_grace_seconds": 0.2,
        "wiring": "wsp_orchestrator.testing:demo_wiring",
    }
    text = '[acquirer]\ncycle = "monthly"\n[orchestrator]\n' + "".join(
        f"{k} = {json.dumps(v)}\n" for k, v in orch.items()
    )
    (cfg_dir / "default.toml").write_text(text)
    marker = tmp_path / "stuck"
    proc = subprocess.Popen(
        [sys.executable, "-c", _STUCK_MAIN_THREAD, str(cfg_dir), str(marker)],
        env={**os.environ, "WSP_NO_LOCAL_CONFIG": "1"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    code: int | None = None
    try:
        deadline = time.monotonic() + 30
        while not marker.exists() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.05)
        assert marker.exists(), "the daemon never reached its loop"
        running = _meta(state_db, "daemon:running")
        t0 = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        try:
            code = proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            code = None  # still there: only a kill ends it
        elapsed = time.monotonic() - t0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.stderr is not None
    log = proc.stderr.read().decode()
    assert running is not None  # the mark of a running daemon was set when the signal came
    assert code == 0, f"after {elapsed:.1f} s: {log[-2000:]}"
    assert 1.0 <= elapsed < 10
    assert "the stop did not finish in time" in log
    assert "orchestrator stopped" not in log  # the main thread never got to the end of the stop
    assert _meta(state_db, "daemon:running") is None  # the next start does not count an unclean stop
    assert json.loads(_meta(state_db, ABANDONED_STEPS_META) or "null") == []


def _meta(state_db: Path, key: str) -> str | None:
    import sqlite3

    db = sqlite3.connect(state_db, timeout=10)
    try:
        row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    finally:
        db.close()
    return None if row is None else str(row[0])


@pytest.mark.parametrize("recorded", [True, False])
def test_a_stop_recorded_by_the_deadline_skips_no_recovery_of_a_step_cut_in_the_middle(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, recorded: bool
) -> None:
    """What "recorded as clean" changes at the next start, with a refine step cut in the middle by
    the exit: the step's token is cleared and its job is put back either way, so the step runs
    again from its start; only the counting differs (no unclean stop, no crash against the release).
    Not recorded (the kill of 2026-12-02): the same recovery, plus an unclean stop and one crash."""
    from wsp_orchestrator import daemon

    orch, world, _ = _stuck_in_refine(tmp_path)
    token = _step_token(orch)
    if recorded:
        exits: list[int] = []
        daemon.stop_deadline(orch, lambda: True, threading.Event(), 0.0, exits.append)
        assert exits == [0]
        assert json.loads(orch.store.get_meta(ABANDONED_STEPS_META) or "[]") == [token]
    # the process is gone here (os._exit): its job thread writes nothing more, its flock is dropped
    assert orch._daemon_lock is not None  # pyright: ignore[reportPrivateUsage]
    os.close(orch._daemon_lock)  # pyright: ignore[reportPrivateUsage]
    orch._daemon_lock = None  # pyright: ignore[reportPrivateUsage]
    orch.store.close()
    orch.waker.close()

    again = Orchestrator(
        make_settings(tmp_path, scrub_slices=1), world.wiring(), clock=orch.clock, check_local=False
    )
    caplog.clear()  # the first start is in it when an earlier test configured the logging
    with caplog.at_level("INFO", logger="wsp.orchestrator"):
        again.start()
    [started] = [r for r in caplog.records if r.getMessage() == "orchestrator started"]
    fields: dict[str, Any] = started.fields  # type: ignore[attr-defined]
    rec = again.store.get_release("src", "2026-10-01")
    assert rec is not None
    # either way: the job that ran the step is back in the queue and the step is free to start again
    assert fields["recovered_jobs"] >= 1
    assert (rec.state, rec.step_token) == (ReleaseState.SEALED, None)
    assert again.queue.active(JobKind.FETCH_RELEASE, "src/2026-10-01") is not None
    # the counting
    assert fields["unclean_previous_stop"] is (not recorded)
    assert fields["crashed_steps"] == (0 if recorded else 1)
    assert rec.crash_count == (0 if recorded else 1)
    again.close()
