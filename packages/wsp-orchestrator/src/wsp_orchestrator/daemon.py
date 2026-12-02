"""Daemon entry point: ``wsp_orchestrator.daemon:run(config)`` (PLAN §6.5).

The main loop ticks the scheduler (catch-up on start), dispatches jobs to a bounded worker pool,
runs the watchdog, writes Prometheus-text metrics (at most every ``metrics_interval_seconds``) and
sleeps until something can be enqueued or a job finishes (:class:`~wsp_orchestrator.orchestrator.Waker`,
no polling of due-but-blocked work). SIGTERM/SIGINT trigger a prompt shutdown (well inside systemd's
``TimeoutStopSec``): the handler sets ``Orchestrator.stopping`` itself, so no new job or step starts
from that instant, and the wakeup fd interrupts the sleep; downloads, hashing, scrub, parity and heavy
step units are cancelled, pipelines stop between steps, the daemon waits at most
``shutdown_grace_seconds`` (10 s) and exits; anything unfinished resumes on the next start. Job
threads are daemon threads, and ``main`` leaves with ``os._exit`` if a library left a non-daemon
thread behind, so nothing can hold the process open. A second signal exits immediately.

A stop that does not get there has an end too (:func:`stop_deadline`): a thread that waits for the
stop, and ``STOP_DEADLINE_MARGIN_SECONDS`` after the grace records the stop as a clean one and leaves
with ``os._exit``. On 2026-12-02 the daemon was over its ``MemoryHigh`` (the scrub inventory, see
``wsp_vault.scrub``), the kernel throttled it, the handler ran 81 s after SIGTERM and the main thread
did not reach the end of ``shutdown`` in the 39 s left: systemd killed it at ``TimeoutStopSec`` and
the next start counted an unclean stop.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import FrameType
from typing import Any, cast

from wsp_core.config import load_config
from wsp_orchestrator.clock import Clock
from wsp_orchestrator.jsonlog import configure_logging
from wsp_orchestrator.orchestrator import Orchestrator, Wiring
from wsp_orchestrator.settings import OrchestratorSettings, SettingsError

log = logging.getLogger("wsp.orchestrator.daemon")

# After the grace, how long the main thread has to finish the stop before the daemon leaves without
# it. Grace (10 s) + this is a quarter of systemd's TimeoutStopSec (120 s).
STOP_DEADLINE_MARGIN_SECONDS = 20.0
_RECORD_WAIT_SECONDS = 5.0  # for the write that records the stop, when the deadline has passed

WiringFactory = Callable[[Mapping[str, Any]], object]  # checked at runtime


def load_wiring(spec: str | None, config: Mapping[str, Any]) -> Wiring:
    """Import ``package.module:factory`` and call it with the config to build the :class:`Wiring`."""
    if not spec or ":" not in spec:
        raise SettingsError("orchestrator.wiring must be 'package.module:factory'")
    module_name, _, attr = spec.partition(":")
    factory = cast(WiringFactory, getattr(importlib.import_module(module_name), attr))
    wiring = factory(config)
    if not isinstance(wiring, Wiring):
        raise SettingsError(f"{spec} returned {type(wiring).__name__}, expected Wiring")
    return wiring


def _install_signals(
    stop: threading.Event, orch: Orchestrator, wakeup_fd: int | None = None
) -> dict[int, Any]:
    """SIGTERM/SIGINT: set ``orch.stopping`` and ``stop`` at once (audit H7).

    The main thread never waits on either Event (it sleeps in ``select`` on the waker pipe), so
    setting them here cannot deadlock on their locks. ``wakeup_fd``: where the interpreter writes the
    number of a signal the instant it arrives (``signal.set_wakeup_fd``), long before this handler
    may run; :func:`stop_deadline` reads it and wakes the main loop (None: the main loop's own waker).
    """

    def handler(signum: int, _frame: FrameType | None) -> None:
        name = signal.Signals(signum).name
        if stop.is_set():  # second signal: the owner wants it gone now
            log.warning("second signal, exiting immediately", extra={"fields": {"signal": name}})
            _flush_logs()
            os._exit(128 + signum)
        orch.stopping.set()  # no job or step starts from now on
        stop.set()
        log.info("shutdown requested", extra={"fields": {"signal": name}})

    previous: dict[int, Any] = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous[sig] = signal.signal(sig, handler)
    fd = orch.waker.write_fd if wakeup_fd is None else wakeup_fd
    previous[_WAKEUP] = signal.set_wakeup_fd(fd, warn_on_full_buffer=False)
    return previous


_WAKEUP = -1  # key under which _install_signals keeps the previous wakeup fd
_STOP_SIGNALS = bytes((signal.SIGTERM, signal.SIGINT))


def stop_deadline(
    orch: Orchestrator,
    asked: Callable[[], bool],
    stopped: threading.Event,
    seconds: float,
    hard_exit: Callable[[int], None],
) -> None:
    """Wait until a stop is asked for (``asked`` returns True; False: the daemon ended without one);
    if the main thread has not finished the stop ``seconds`` later, record it and leave.

    Its own thread, and it takes nothing the main thread may hold before it leaves: the clock starts
    when the signal ARRIVES (the wakeup pipe), not when the Python handler gets to run on the main
    thread, which was 81 s later on 2026-12-02; the record (the one ``shutdown`` makes: steps left
    running are stopped on purpose, the running mark is gone) and the log line are made by one more
    thread that is waited for a few seconds only, since the state DB or the log's lock may be what the
    main thread is stuck in."""
    if not asked() or stopped.wait(max(0.0, seconds)):
        return
    orch.stopping.set()

    def record() -> None:
        orch.record_stop()
        log.warning(
            "the stop did not finish in time; it is recorded and the daemon exits",
            extra={"fields": {"after_s": seconds}},
        )
        _flush_logs()

    recorder = threading.Thread(target=record, name="wsp-stop-record", daemon=True)
    recorder.start()
    recorder.join(_RECORD_WAIT_SECONDS)
    hard_exit(0)


def signal_arrived(read_fd: int, orch: Orchestrator) -> bool:
    """Block until SIGTERM or SIGINT arrives (True) or the pipe is closed (False). Every signal is
    passed on to the main loop's waker, which this pipe replaced as the wakeup fd."""
    while True:
        try:
            data = os.read(read_fd, 64)
        except OSError:
            return False
        if not data:
            return False
        orch.waker.notify()
        if any(b in _STOP_SIGNALS for b in data):
            return True


def run(
    config: Mapping[str, Any],
    *,
    wiring: Wiring | None = None,
    clock: Clock | None = None,
    stop: threading.Event | None = None,
    install_signals: bool = True,
    check_local: bool = True,
    hard_exit: Callable[[int], None] = os._exit,
) -> int:
    """Run the orchestrator until ``stop`` is set or SIGTERM/SIGINT arrives. Returns an exit code.

    ``hard_exit``: how the process is left when the stop does not finish (:func:`stop_deadline`)."""
    settings = OrchestratorSettings.from_config(config)
    configure_logging(settings.log_level)
    wiring = wiring or load_wiring(settings.wiring, config)
    stop = stop or threading.Event()
    orch = Orchestrator(settings, wiring, clock=clock, check_local=check_local)
    stopped = threading.Event()
    previous: dict[int, Any] = {}
    sig_w: int | None = None
    asked: Callable[[], bool] = stop.wait  # without signals (tests, embedding): the Event is the request
    if install_signals:
        sig_r, sig_w = os.pipe()
        os.set_blocking(sig_w, False)
        previous = _install_signals(stop, orch, sig_w)

        def asked() -> bool:
            try:
                return signal_arrived(sig_r, orch)
            finally:
                os.close(sig_r)

    threading.Thread(
        target=stop_deadline,
        args=(
            orch,
            asked,
            stopped,
            settings.shutdown_grace_seconds + STOP_DEADLINE_MARGIN_SECONDS,
            hard_exit,
        ),
        name="wsp-stop-deadline",
        daemon=True,
    ).start()
    try:
        orch.start()
        while not stop.is_set() and not orch.stopping.is_set():
            orch.scheduler.tick()
            orch.dispatch()
            orch.maybe_watchdog()
            orch.maybe_refresh_metrics()
            orch.waker.wait(orch.sleep_seconds())
    finally:
        try:
            clean = orch.shutdown()
        finally:
            for sig, old in previous.items():
                if sig == _WAKEUP:
                    signal.set_wakeup_fd(old)
                else:
                    signal.signal(sig, old)
            orch.close()
            stopped.set()  # before the two below: a deadline thread they wake finds the stop done
            stop.set()
            if sig_w is not None:
                os.close(sig_w)  # the deadline thread reads the end of the pipe and ends
        log.info("orchestrator stopped", extra={"fields": {"clean": clean}})
    return 0


def _flush_logs() -> None:
    for handler in logging.getLogger().handlers + logging.getLogger("wsp").handlers:
        with contextlib.suppress(Exception):  # best effort while exiting
            handler.flush()
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()


def lingering_threads() -> list[threading.Thread]:
    """Non-daemon threads (other than main) that would make the interpreter wait at exit."""
    main_thread = threading.main_thread()
    return [t for t in threading.enumerate() if t is not main_thread and not t.daemon and t.is_alive()]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wsp-orchestrator", description="Whisipedia orchestrator daemon")
    parser.add_argument("--config-dir", type=Path, default=Path("config"), help="directory with default.toml")
    args = parser.parse_args(argv)
    code = run(load_config(cast(Path, args.config_dir)))
    left = lingering_threads()
    if left:
        # e.g. an executor inside an abandoned job: the interpreter would join it at exit and the
        # service would outlive TimeoutStopSec. All state is durable (SQLite, atomic vault writes).
        log.warning(
            "exiting with non-daemon threads still running",
            extra={"fields": {"threads": [t.name for t in left]}},
        )
        _flush_logs()
        os._exit(code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
