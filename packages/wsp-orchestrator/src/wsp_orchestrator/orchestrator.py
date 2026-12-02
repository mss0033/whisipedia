"""The orchestrator: wires ports to the pipeline, scheduler and job handlers, and dispatches jobs.

Real components plug in through :class:`Wiring` - every field is a wsp-core port or a plain callable,
so the vault, ledger, fetcher, adapters, refinery, index, warden and curator can be developed and
swapped independently (PLAN §12.2).

The daemon is a small control plane (audit 2026-10-11): memory-heavy steps run in child units
(``wsp_orchestrator.isolation``, wired by the composition root), one daemon owns a state DB
(``<state_db>.daemon.lock``), the main loop sleeps until something can actually be enqueued or a job
finishes (:class:`Waker`), and a watchdog returns orphaned jobs to the queue and raises alerts for
stuck releases and jobs, crash loops of the daemon and a growing RSS.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import select
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

from wsp_core.errors import OwnerActionRequiredError
from wsp_core.model import Generation, ReleaseRef, ReleaseState, SourceSpec
from wsp_core.ports import Fetcher, GenerationDependencies, Ledger, SourceAdapter, Vault
from wsp_orchestrator.alerts import Alert, Alerter, AlertSink, Severity
from wsp_orchestrator.bots import Bot, BotContext, BotResult
from wsp_orchestrator.clock import Clock, SystemClock, ensure_utc
from wsp_orchestrator.codec import release_from_json
from wsp_orchestrator.curator.proposals import ProposalRecord
from wsp_orchestrator.errors import FailureKind, classify
from wsp_orchestrator.integrity.guard import IntegrityGuard, IntegrityHooks
from wsp_orchestrator.jobs import Job, JobKind, JobQueue
from wsp_orchestrator.metrics import Metrics
from wsp_orchestrator.pipeline import (
    DocumentScreenHook,
    IndexStep,
    NoReleasesError,
    Outcome,
    RefineStep,
    ReleasePipeline,
    StepError,
    WithheldHook,
    adapter_resolver,
    drop_pause_reason,
    generation_id_for,
    pause_source,
    resume_source,
)
from wsp_orchestrator.policy import (
    Candidate,
    Decision,
    GateConfig,
    Observation,
    PauseReason,
    Proposal,
    auto_pause_findings,
    evaluate_candidate,
)
from wsp_orchestrator.retention import (
    GenerationInfo,
    GfsPolicy,
    plan_partitioned_retention,
    plan_retention,
)
from wsp_orchestrator.scheduler import GLOBAL_KEY, PARITY_KEY, Scheduler
from wsp_orchestrator.settings import OrchestratorSettings
from wsp_orchestrator.store import ReleaseRecord, StateStore, parse_ts, ts
from wsp_orchestrator.versions import version_key

log = logging.getLogger("wsp.orchestrator")

ScrubHook = Callable[[int, int], "Mapping[str, object] | None"]
"""(slice_index, slice_count) - Warden rolling scrub (PLAN §8.2). May return ``{"critical": why}``
(the repair circuit opened or the signing key is foreign: nothing was touched, the owner must look)."""
DrillHook = Callable[[], Mapping[str, object]]  # monthly chaos drill; must return {"ok": bool, ...}
DiscoveryHook = Callable[[], Iterable[Candidate]]  # Curator discovery bots (PLAN §5.3)
PrunerHook = Callable[[str, str], None]  # retire one generation (source_id, generation_id): moved aside
LastCopyHook = Callable[[str, Generation], bool]  # True if the generation holds the last copy of something
# One bounded slice of parity work (create/backfill). Gets the last-copy oracle for scope decisions;
# returns a JSON-safe summary with at least {"pending": int}.
ParityHook = Callable[[LastCopyHook], Mapping[str, object]]


@dataclass
class Wiring:
    """Everything the orchestrator drives. Built by the lead's composition root."""

    sources: Sequence[SourceSpec]
    adapters: Mapping[str, SourceAdapter]  # keyed by registry ``access.adapter`` id (or source id)
    fetcher: Fetcher
    vault: Vault
    ledger: Ledger
    refine: RefineStep
    index: IndexStep
    alert_sinks: Sequence[AlertSink] = ()
    scrub: ScrubHook | None = None
    drill: DrillHook | None = None
    discovery_bots: DiscoveryHook | None = None
    gate: GateConfig = field(default_factory=GateConfig)
    proposal_sink: Callable[[Proposal], None] | None = None
    pruner: PrunerHook | None = None
    last_copy: LastCopyHook | None = None  # override; default: what upstream served lately (store)
    bots: Sequence[Bot] = ()  # Curator bots, scheduled per bot (PLAN §5.3, §5.5)
    gate_provider: Callable[[], GateConfig] | None = None  # live budgets; falls back to ``gate``
    promoter: Callable[[Proposal], None] | None = None  # applies AUTO_PROMOTE (registry overlay)
    proposal_recorder: Callable[[ProposalRecord], object] | None = None  # proposal files
    parity: ParityHook | None = None
    integrity: IntegrityHooks | None = None  # source integrity guard (ADR-0009); None = off
    # Files document policy withheld from a release (ADR-0010): e.g. file one doc-review proposal.
    on_withheld: WithheldHook | None = None
    # Called once on shutdown (SIGTERM): cancel downloads, stop scrub/parity, kill par2 and heavy
    # step units. The fetcher's own ``cancel()`` is called too when it has one.
    on_shutdown: Sequence[Callable[[], None]] = ()
    # Document-policy screen for adapters without ``screen()`` (audit H3); ``None`` from the hook
    # means "unknown policy": the adapter's ``verify`` then always runs.
    document_screen: DocumentScreenHook | None = None
    # Cheap probe of the vault mount: an OSError while it is down defers the step (audit M1).
    storage_available: Callable[[], bool] | None = None


class Waker:
    """Wakes the main loop: a job finished, or a signal arrived (``signal.set_wakeup_fd``).

    A self-pipe rather than a ``threading.Event``: a signal handler that sets an Event the main
    thread is waiting on can deadlock on the Event's internal lock; a write to a pipe cannot.
    """

    def __init__(self) -> None:
        self._r, self._w = os.pipe()
        os.set_blocking(self._r, False)
        os.set_blocking(self._w, False)
        self._closed = False

    @property
    def write_fd(self) -> int:
        return self._w

    def notify(self) -> None:
        with contextlib.suppress(BlockingIOError, OSError):  # full pipe: a wakeup is pending anyway
            os.write(self._w, b"\0")

    def wait(self, timeout: float) -> bool:
        """Sleep until notified or ``timeout`` seconds passed. True if notified."""
        if self._closed:
            time.sleep(max(timeout, 0))
            return False
        ready, _, _ = select.select([self._r], [], [], max(timeout, 0))
        if not ready:
            return False
        with contextlib.suppress(BlockingIOError, OSError):
            while os.read(self._r, 4096):
                pass
        return True

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            os.close(self._r)
            os.close(self._w)


class DaemonLockedError(RuntimeError):
    """Another orchestrator daemon owns this state DB."""


class Handled(StrEnum):
    DONE = "done"
    DEFER = "defer"
    CANCEL = "cancel"


@dataclass(frozen=True, slots=True)
class JobResult:
    status: Handled = Handled.DONE
    run_after: datetime | None = None
    note: str | None = None


def _no_checkpoint(_point: str) -> None:
    return None


def _host(ref: ReleaseRef) -> str | None:
    for f in ref.files:
        host = urlparse(f.url).hostname
        if host:
            return host
    return None


_STUCK_PREFIX = "job-stuck:"
OWNER_PREFIX = "owner-action:"  # + the cause: the one alert for every job that waits for the owner
OWNER_LOG_EVERY = timedelta(days=1)  # one "waits for the owner" line a source in this time
OWNER_STALE_MIN = timedelta(days=3)  # a member not seen failing that way for this long is dropped
OUTCOME_WAITS = "waits"  # jobs_total{outcome}: died waiting for the owner; not "error"
STEP_SETTLES = timedelta(minutes=5)
"""A step younger than this is not yet "running" for a ``stuck:`` alert: it may be a try for a busy
lock, over in seconds (see ``check_stuck_releases``)."""


def _stuck_key(kind: JobKind, key: str) -> str:
    """The alert key of a job running too long; raised and resolved through this one helper."""
    return f"{_STUCK_PREFIX}{kind.value}:{key}"


class Orchestrator:
    def __init__(
        self,
        settings: OrchestratorSettings,
        wiring: Wiring,
        *,
        clock: Clock | None = None,
        metrics: Metrics | None = None,
        check_local: bool = True,
        checkpoint: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.wiring = wiring
        self.clock = clock or SystemClock()
        self.metrics = metrics or Metrics()
        roots = [settings.vault_root] if settings.vault_root else []
        self.store = StateStore(settings.state_db, forbidden_roots=roots, check_local=check_local)
        self.queue = JobQueue(self.store)
        self.alerter = Alerter(self.store, self.clock, wiring.alert_sinks)
        self.sources = {s.id: s for s in wiring.sources}
        self.integrity: IntegrityGuard | None = None
        if wiring.integrity is not None and wiring.integrity.settings.enabled:
            self.integrity = IntegrityGuard(
                self.store,
                wiring.fetcher,
                wiring.integrity,
                clock=self.clock,
                alerter=self.alerter,
                profiles_dir=settings.state_db.parent / "profiles",
            )
        self.pipeline = ReleasePipeline(
            store=self.store,
            sources=wiring.sources,
            adapters=adapter_resolver(wiring.adapters),
            fetcher=wiring.fetcher,
            vault=wiring.vault,
            ledger=wiring.ledger,
            refine=wiring.refine,
            index=wiring.index,
            clock=self.clock,
            workdir=settings.workdir,
            user_agent=settings.user_agent,
            alerter=self.alerter,
            retry=settings.retry,
            checkpoint=checkpoint or _no_checkpoint,
            integrity=self.integrity,
            on_withheld=wiring.on_withheld,
            document_screen=wiring.document_screen,
            storage_available=wiring.storage_available,
            defer_delay=settings.defer_delay,
            crashes_to_fail=settings.crashes_to_fail,
        )
        self.scheduler = Scheduler(
            store=self.store,
            queue=self.queue,
            clock=self.clock,
            settings=settings,
            sources=wiring.sources,
            alerter=self.alerter,
            bots={b.name: b.cadence for b in wiring.bots},
            parity=wiring.parity is not None,
        )
        self.bots = {b.name: b for b in wiring.bots}
        self.handlers: dict[JobKind, Callable[[Job], JobResult]] = {
            JobKind.DISCOVER: self._discover,
            JobKind.FETCH_RELEASE: self._fetch_release,
            JobKind.HEALTH_PROBE: self._health_probe,
            JobKind.PRUNE: self._prune,
            JobKind.SCRUB_SLICE: self._scrub_slice,
            JobKind.DRILL: self._drill,
            JobKind.DISCOVERY_BOTS: self._discovery_bots,
            JobKind.PARITY: self._parity,
        }
        self.stopping = threading.Event()
        self.waker = Waker()
        self._lock = threading.Lock()
        self._running_kind: Counter[JobKind] = Counter()
        self._running_host: Counter[str] = Counter()
        # Job threads are daemon threads: a job that ignores cancellation can never keep the
        # process alive past shutdown (systemd's TimeoutStopSec); its work resumes on next start.
        self._threads: set[threading.Thread] = set()
        self._active: dict[int, tuple[Job, float]] = {}  # job id -> (job, monotonic start)
        self._daemon_lock: int | None = None
        # Jobs that wait for the owner, by alert key ("owner-action:<cause>"): member ("kind:key") ->
        # when it last failed that way. Job threads write it: always under _owner_lock (not _lock,
        # which the claim loop holds; the alert is written under this one).
        self._owner_lock = threading.Lock()
        self._owner_waiting: dict[str, dict[str, datetime]] = {}
        self._owner_standing: dict[str, str] = {}
        self._owner_dirty: set[str] = set()  # alert keys whose alert does not say the list yet
        self._owner_logged: dict[tuple[str, str], datetime] = {}
        self._metrics_at: float | None = None  # monotonic time of the last metrics write
        self._watchdog_at: float | None = None

    # --- lifecycle -----------------------------------------------------------------------------

    def start(self) -> list[Job]:
        """Crash recovery and catch-up. Returns jobs enqueued by the first scheduler tick.

        Takes the daemon lock first (:class:`DaemonLockedError` if another daemon runs): crash
        recovery may only look at step tokens no live process owns.
        """
        self._lock_daemon()
        now = self.clock.now()
        unclean = self.store.get_meta(_RUNNING_MARK) is not None
        self.store.set_meta(_RUNNING_MARK, ts(now))
        # A daemon that never stopped cleanly and ran in another boot of the machine was cut by the
        # restart (wsl --shutdown, a power loss): neither an unclean stop of its own nor a crash of
        # its steps. An unknown boot id on either side keeps the old counting.
        before, boot = self.store.get_meta(_BOOT_ID), _boot_id()
        restarted = unclean and before is not None and boot is not None and before != boot
        if boot is not None and boot != before:
            self.store.set_meta(_BOOT_ID, boot)
        self._owner_load(now)
        recovered = self.queue.recover(now, all_running=True)
        crashed = self.pipeline.recover_crashes(machine_restarted=restarted)
        cleared = self.pipeline.clear_stale_errors()
        swept = self.pipeline.sweep_workdir()
        flushed = self.pipeline.flush_ledger()
        unpaused = sum(
            drop_pause_reason(
                self.store,
                self.pipeline.ledger_outbox_writer,
                sid,
                PauseReason.STALE.value,
                alerter=self.alerter,
            )
            for sid in self.sources
        )
        resumed = 0
        for rec in self.store.releases():
            if rec.state not in (ReleaseState.PROMOTED, ReleaseState.QUARANTINED):
                self._enqueue_fetch(rec.source_id, rec.version, now)
                key = f"{rec.source_id}/{rec.version}"
                resumed += self.queue.active(JobKind.FETCH_RELEASE, key) is not None
        self._note_start(now, unclean=unclean and not restarted)
        log.info(
            "orchestrator started",
            extra={
                "fields": {
                    "recovered_jobs": recovered,
                    "crashed_steps": len(crashed),
                    "workdirs_swept": swept,
                    "ledger_flushed": flushed,
                    "resumed_releases": resumed,
                    "stale_pauses_cleared": unpaused,
                    "stale_errors_cleared": cleared,
                    "unclean_previous_stop": unclean,
                    "machine_restarted": restarted,
                }
            },
        )
        self.metrics.set("resumed_releases", "Releases resumed at the last start", resumed)
        return self.scheduler.tick()

    def _lock_daemon(self) -> None:
        if self._daemon_lock is not None:
            return
        path = self.settings.state_db.with_name(self.settings.state_db.name + ".daemon.lock")
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise DaemonLockedError(f"another orchestrator daemon uses {self.settings.state_db}") from None
        self._daemon_lock = fd

    def _note_start(self, now: datetime, *, unclean: bool) -> None:
        """Crash-loop alert: the daemon stopped uncleanly ``CRASH_LOOP_STARTS`` times within an hour."""
        raw = self.store.get_meta(_UNCLEAN_STARTS)
        starts = [t for t in (parse_ts(x) for x in json.loads(raw or "[]")) if t is not None]
        starts = [t for t in starts if now - t < CRASH_LOOP_WINDOW]
        if unclean:
            starts.append(now)
        self.store.set_meta(_UNCLEAN_STARTS, json.dumps([ts(t) for t in starts]))
        if len(starts) >= CRASH_LOOP_STARTS:
            self.alerter.raise_(
                Alert(
                    "crash-loop",
                    Severity.CRITICAL,
                    f"the orchestrator stopped uncleanly {len(starts)} times within an hour "
                    "(killed or crashed; the journal says which); see "
                    "journalctl --user -u whisipedia-orchestrator",
                    {"starts": [t.isoformat() for t in starts]},
                )
            )
        elif not unclean:
            self.alerter.resolve("crash-loop")

    def close(self) -> None:
        with contextlib.suppress(Exception):  # the store may be gone after an abandoned job
            if self._daemon_lock is not None:
                self.store.delete_meta(_RUNNING_MARK)  # a clean stop: not counted as a crash
        self.store.close()
        self.waker.close()
        if self._daemon_lock is not None:
            os.close(self._daemon_lock)
            self._daemon_lock = None

    # --- dispatch ------------------------------------------------------------------------------

    def _limit(self, kind: JobKind) -> int:
        return self.settings.job_limits.get(kind, 1)

    def _accept(self, job: Job) -> bool:
        if sum(self._running_kind.values()) >= self.settings.max_workers:
            return False
        if self._running_kind[job.kind] >= self._limit(job.kind):
            return False
        return job.host is None or self._running_host[job.host] < self.settings.max_jobs_per_host

    def claim_ready(self) -> list[Job]:
        """Claim due jobs that fit the global, per-type and per-host limits, reserving capacity."""
        claimed: list[Job] = []
        with self._lock:
            while True:
                jobs = self.queue.claim(self.clock.now(), lease=self.settings.lease, accept=self._accept)
                if not jobs:
                    return claimed
                job = jobs[0]
                self._active[job.id] = (job, time.monotonic())  # owned from the claim on (watchdog)
                self._running_kind[job.kind] += 1
                if job.host:
                    self._running_host[job.host] += 1
                claimed.append(job)

    def _release_capacity(self, job: Job) -> None:
        with self._lock:
            self._running_kind[job.kind] -= 1
            if job.host:
                self._running_host[job.host] -= 1

    def _resolve_stuck(self, key: str) -> None:
        if self.store.alert_is_open(key):  # a read for every job, a write only when one is open
            self.alerter.resolve(key)

    def run_pending(self, *, max_jobs: int = 10_000) -> int:
        """Synchronously run due jobs until none are left (tests, one-shot CLI). Returns jobs run."""
        done = 0
        while done < max_jobs and not self.stopping.is_set():
            self.scheduler.tick()
            jobs = self.claim_ready()
            if not jobs:
                break
            for job in jobs:
                self.execute(job)
                done += 1
        self.refresh_metrics()
        return done

    def dispatch(self) -> int:
        """Threaded mode: start claimed jobs on daemon worker threads. Returns how many started.

        Concurrency is bounded by :meth:`claim_ready` (``max_workers`` and per-type/host limits).
        """
        if self.stopping.is_set():
            return 0
        jobs = self.claim_ready()
        for job in jobs:
            t = threading.Thread(
                target=self._run_job, args=(job,), name=f"wsp-job-{job.kind.value}", daemon=True
            )
            with self._lock:
                self._threads.add(t)
            t.start()
        return len(jobs)

    def _run_job(self, job: Job) -> None:
        try:
            self.execute(job)
        except Exception:
            if not self.stopping.is_set():
                log.exception("job thread failed", extra={"fields": {"kind": job.kind.value, "key": job.key}})
            else:
                # A job abandoned at shutdown finished after the state DB was closed: its outcome is
                # not recorded and it runs again on the next start (it is still "running" there).
                log.info(
                    "job finished after shutdown",
                    extra={"fields": {"kind": job.kind.value, "key": job.key}},
                )
        finally:
            with self._lock:
                self._threads.discard(threading.current_thread())
            self.waker.notify()  # capacity is free: the main loop may claim the next job

    def running_jobs(self) -> int:
        with self._lock:
            return sum(1 for t in self._threads if t.is_alive())

    def _cancel_work(self) -> None:
        """Ask running work to stop now: wired hooks, then the fetcher's ``cancel()``."""
        hooks: list[Callable[[], None]] = list(self.wiring.on_shutdown)
        cancel = getattr(self.wiring.fetcher, "cancel", None)
        if callable(cancel):
            hooks.append(cast(Callable[[], None], cancel))
        for hook in hooks:
            try:
                hook()
            except Exception:
                log.exception("shutdown hook failed")

    def record_stop(self) -> None:
        """Write down that the daemon is being stopped: the steps running now are stopped on purpose
        and the stop is a clean one, whatever becomes of the process after this. Also called by the
        daemon's stop deadline, from another thread, when the main thread does not get here."""
        self._cancel_work()  # flags only: never behind a wait for the state DB
        try:
            self.pipeline.note_abandoned_steps()
            if self._daemon_lock is not None:
                self.store.delete_meta(_RUNNING_MARK)
        except Exception:  # the next start then counts as before
            log.exception("could not record the shutdown request")

    def shutdown(self, grace_seconds: float | None = None) -> bool:
        """Stop claiming, cancel running work, wait up to the grace period. True if all finished.

        Downloads, scrub and parity stop within about a second (cooperative cancellation); a job
        still running after the grace period is abandoned (its thread is a daemon) and resumes on
        the next start, so the process always exits promptly.
        """
        self.stopping.set()
        grace = self.settings.shutdown_grace_seconds if grace_seconds is None else grace_seconds
        deadline = time.monotonic() + grace  # the record below is part of the grace, not before it
        # Recorded now, while there is still time: on 2026-11-10 the VM was gone 5 s after SIGTERM,
        # inside the grace, so the next start saw an unclean stop and a crash for each running step.
        self.record_stop()
        while self.running_jobs() and time.monotonic() < deadline:
            time.sleep(0.05)
        finished = not self.running_jobs()
        if not finished:
            log.warning(
                "shutdown grace expired; unfinished jobs resume on next start",
                extra={"fields": {"running": self.running_jobs()}},
            )
            try:
                self.pipeline.note_abandoned_steps()
            except Exception:  # the next start then counts them as crashes, as before
                log.exception("could not record the steps left running")
        try:
            self.refresh_metrics()
        except Exception:  # a job abandoned mid-write must not turn a clean stop into a crash
            log.exception("final metrics refresh failed")
        return finished

    def execute(self, job: Job) -> None:
        started = time.monotonic()
        outcome = "error"
        left = False  # whether the job ended in a way that takes it off the waits-for-the-owner list
        with self._lock:
            self._active.setdefault(job.id, (job, started))
        try:
            result = self.handlers[job.kind](job)
            now = self.clock.now()
            match result.status:
                case Handled.DONE:
                    self.queue.complete(job, now)
                case Handled.DEFER:
                    self.queue.defer(job, now, result.run_after or now, note=result.note)
                case Handled.CANCEL:
                    self.queue.cancel(job, now, result.note or "cancelled")
            outcome = result.status.value
            left = result.status is not Handled.DEFER  # it ended, and not waiting for the owner
        except Exception as exc:
            now = self.clock.now()
            kind = classify(exc, storage_available=self.wiring.storage_available)
            if self.stopping.is_set() or kind in (FailureKind.BUSY, FailureKind.UNAVAILABLE):
                # Not the job's fault: interrupted by shutdown (a pool torn down, a cancelled
                # download) or a lock/NAS problem. Again later, no attempt counted (H1, H7).
                stopping = self.stopping.is_set()
                note = "shutdown" if stopping else f"deferred ({kind.value}): {type(exc).__name__}: {exc}"
                self.queue.defer(job, now, now if stopping else now + self.settings.defer_delay, note=note)
                log.warning(
                    "job deferred", extra={"fields": {"kind": job.kind.value, "key": job.key, "note": note}}
                )
                outcome = Handled.DEFER.value
                return
            retry = self.settings.retry
            # A permanent failure (robots refused, the owner's checksum missing) dies at once and
            # holds its kind and key for permanent_retry_gap. It used to make five attempts a job
            # and come back an hour after each death: upstream asked ~8 times a day for ever, for
            # an error only the owner could clear (2026-11-04 trawl, pattern 5).
            hold_until = now + self.settings.permanent_retry_gap if kind is FailureKind.PERMANENT else None
            retry_at = None
            if hold_until is None and job.attempts < retry.max_attempts:
                retry_at = now + retry.delay(job.attempts)
            self.queue.fail(
                job, now, f"{type(exc).__name__}: {exc}", retry_at=retry_at, hold_until=hold_until
            )
            if isinstance(exc, OwnerActionRequiredError) and retry_at is None:
                # A condition only the owner ends, known and the same for many sources: one standing
                # alert for the cause, one line a day for the source, and neither a traceback nor a
                # job-dead alert of its own. The dead row above stays: its hold is what keeps the
                # job from coming back before permanent_retry_gap.
                outcome = OUTCOME_WAITS
                self._owner_waits(job, exc, now)
                return
            log.exception("job failed", extra={"fields": {"kind": job.kind.value, "key": job.key}})
            if retry_at is None:
                if hold_until is not None:
                    # No date in the text: the alert is raised once and stays for weeks, so "not
                    # tried again before 2026-11-16" was read on 11-28 (126 such alerts).
                    gap = self.settings.permanent_retry_gap.total_seconds() / 3600
                    message = (
                        f"{job.kind.value} {job.key} failed permanently: {exc};"
                        f" it is tried again every {gap:g} h"
                    )
                else:
                    message = f"{job.kind.value} {job.key} gave up after {job.attempts} attempts: {exc}"
                dead = Alert(
                    key=f"job-dead:{job.kind.value}:{job.key}",
                    severity=Severity.WARNING,
                    message=message,
                    data={"kind": job.kind.value, "key": job.key},
                )
                # Open already: it says what the job died of this time, not the first time.
                if not self.alerter.raise_(dead):
                    self.alerter.refresh(dead)
                left = True  # it died of something else: no longer (only) the owner's to end
        finally:
            with self._lock:
                self._active.pop(job.id, None)
            self._release_capacity(job)
            # Whatever the outcome the job no longer runs: its stuck alert, if any, ends here. It was
            # never resolved, so it stayed open and hid the next stuck job of that kind and key
            # (2026-11-04 trawl). A failing alert write must not kill this thread.
            try:
                self._resolve_stuck(_stuck_key(job.kind, job.key))
            except Exception:
                log.exception("could not resolve the job-stuck alert", extra={"fields": {"key": job.key}})
            labels = {"kind": job.kind.value}
            self.metrics.inc(
                "jobs_total", "Jobs finished by type and outcome", {**labels, "outcome": outcome}
            )
            self.metrics.inc(
                "job_seconds_total", "Wall time spent in jobs", labels, time.monotonic() - started
            )
        if outcome == "done":
            self.alerter.resolve(f"job-dead:{job.kind.value}:{job.key}")
        if left:
            self._owner_left(job)

    # --- jobs that wait for the owner -------------------------------------------------------------

    def _owner_load(self, now: datetime) -> None:
        """At start: who waited for the owner when the daemon last ran (the open ``owner-action:``
        alerts list them). Each stays until its job ends another way or :meth:`_owner_prune`."""
        with self._owner_lock:
            self._owner_waiting.clear()
            self._owner_dirty.clear()
            for row in self.store.open_alerts():
                key = str(row["key"])
                if not key.startswith(OWNER_PREFIX):
                    continue
                try:
                    data = json.loads(str(row["data_json"]))
                except ValueError:
                    data = None
                fields = cast(dict[str, object], data) if isinstance(data, dict) else {}
                listed = fields.get("members")
                # Only what this code wrote: a list of "kind:key". Anything else is not a member
                # (a string would be read letter by letter, and stop every start).
                members = (
                    [m for m in cast(list[object], listed) if isinstance(m, str) and ":" in m]
                    if isinstance(listed, list)
                    else []
                )
                self._owner_waiting[key] = dict.fromkeys(members, now)
                self._owner_standing[key] = str(fields.get("standing") or "")
                if not members:  # an alert that names nobody is closed; it opens again with its first
                    self._owner_dirty.add(key)
            self._owner_flush()

    def _owner_waits(self, job: Job, exc: OwnerActionRequiredError, now: datetime) -> None:
        """A job died of a condition only the owner ends: it joins the alert of that cause."""
        key = OWNER_PREFIX + exc.cause
        member = f"{job.kind.value}:{job.key}"
        fields = {"kind": job.kind.value, "key": job.key, "cause": exc.cause}
        with self._owner_lock:
            # It waits for one thing at a time: what it died of now. Listed under another cause from
            # an earlier day, it would stay there for as long as its source is in the schedule.
            for other, listed in self._owner_waiting.items():
                if other != key and listed.pop(member, None) is not None:
                    self._owner_dirty.add(other)
            waiting = self._owner_waiting.setdefault(key, {})
            if member not in waiting or (exc.standing and self._owner_standing.get(key) != exc.standing):
                self._owner_dirty.add(key)
            waiting[member] = now
            if exc.standing:
                self._owner_standing[key] = exc.standing
            said = self._owner_logged.get((key, job.key))
            if said is None or now - said >= OWNER_LOG_EVERY:
                self._owner_logged[(key, job.key)] = now
                log.info("job waits for the owner", extra={"fields": {**fields, "error": str(exc)}})
            else:
                log.debug("job waits for the owner", extra={"fields": fields})
            # A store write only when the list changes (or someone closed the alert): 254 jobs a day
            # fail this way, and the row is not rewritten for each.
            if key not in self._owner_dirty and not self.store.alert_is_open(key):
                self._owner_dirty.add(key)
            self._owner_flush()
        # The alert this job had of its own, from before the cause had one (or from another failure
        # that is not what stops it now). Only once the alert of the cause says so: were that write
        # to fail, the source would be in no alert at all.
        self.alerter.resolve(f"job-dead:{job.kind.value}:{job.key}")

    def _owner_left(self, job: Job) -> None:
        """The job ended some other way (done, cancelled, dead of another failure): it waits for
        the owner no longer. Costs a dictionary lookup for every other job."""
        member = f"{job.kind.value}:{job.key}"
        with self._owner_lock:
            changed = False
            for key, waiting in self._owner_waiting.items():
                if waiting.pop(member, None) is not None:
                    self._owner_dirty.add(key)
                    changed = True
            if changed:  # what an earlier failed write left unsaid is the watchdog's, not this job's
                self._owner_flush()

    def _owner_prune(self, now: datetime) -> None:
        """Every watchdog pass: write what an earlier failed write left unsaid, and drop the members
        whose job is gone for good: not seen failing that way for three retry gaps, with no job
        queued or running and no place in the schedule (a source retired from the registry). Nothing
        else would ever take such a member off the list. Time alone is not enough: while the queue
        stands still for days (a full NAS outage, a paused daemon's backlog) everybody still waits."""
        limit = max(3 * self.settings.permanent_retry_gap, OWNER_STALE_MIN)
        with self._owner_lock:
            old = {m for w in self._owner_waiting.values() for m, seen in w.items() if now - seen > limit}
            if old:
                scheduled = {f"{e.kind.value}:{e.key}" for e in self.scheduler.entries()}
                gone = {m for m in old - scheduled if not self._owner_queued(m)}
                for key, waiting in self._owner_waiting.items():
                    stale = sorted(gone & waiting.keys())
                    for member in stale:
                        del waiting[member]
                    if stale:
                        self._owner_dirty.add(key)
                        log.info(
                            "jobs no longer wait for the owner",
                            extra={"fields": {"alert": key, "gone": stale}},
                        )
            for mark, said in list(self._owner_logged.items()):
                if now - said > limit:
                    del self._owner_logged[mark]
            if self._owner_dirty:
                self._owner_flush()

    def _owner_queued(self, member: str) -> bool:
        kind, _, key = member.partition(":")
        try:
            return self.queue.active(JobKind(kind), key) is not None
        except ValueError:  # not a kind of job this code knows
            return False

    def _owner_flush(self) -> None:
        """Make the alert of every cause whose list changed say who waits now (call with
        ``_owner_lock`` held). A cause stays marked until its write went through: a write that
        fails (the database busy) is made again at the next change or watchdog pass, so what the
        daemon knows and what the alert says cannot stay apart.

        The alert is opened with its first member (and delivered to the sinks then, once), rewritten
        in place while it is open (the day it was raised stays: its age is the age of the condition),
        resolved with its last. Every source is named in the text: the text is what an acknowledgement
        covers (``wsp alerts ack``), so a source that joins or leaves ends it."""
        for key in sorted(self._owner_dirty):
            members = sorted(self._owner_waiting.get(key, {}))
            if not members:
                self.alerter.resolve(key)
                self._owner_waiting.pop(key, None)
                self._owner_dirty.discard(key)
                continue
            cause = key.removeprefix(OWNER_PREFIX)
            sources = sorted({m.split(":", 1)[1] for m in members})
            standing = self._owner_standing.get(key) or "Only the owner can clear it."
            alert = Alert(
                key=key,
                severity=Severity.WARNING,
                message=(
                    f"{len(sources)} source(s) wait for the owner ({cause}). {standing}"
                    f" Waiting: {', '.join(sources)}."
                ),
                data={"cause": cause, "standing": standing, "sources": sources, "members": members},
            )
            if not self.alerter.raise_(alert):
                self.alerter.refresh(alert, data_too=True)  # the members are read back at the next start
            self._owner_dirty.discard(key)

    # --- owner actions -------------------------------------------------------------------------

    def approve_release(self, source_id: str, version: str, *, note: str = "", force: bool = False) -> None:
        self.pipeline.approve(source_id, version, note=note, force=force)
        self._enqueue_fetch(source_id, version, self.clock.now())

    def reject_release(self, source_id: str, version: str, *, reason: str) -> None:
        self.pipeline.reject(source_id, version, reason=reason)

    def retry_release(self, source_id: str, version: str, *, note: str = "") -> None:
        """``wsp retry``: un-quarantine (or end the backoff of) a release and queue it now."""
        self.pipeline.retry_release(source_id, version, note=note)
        self._enqueue_fetch(source_id, version, self.clock.now())

    def resume_source(self, source_id: str) -> None:
        resume_source(self.store, self.pipeline.ledger_outbox_writer, source_id, alerter=self.alerter)
        for row in self.store.open_alerts():  # the owner investigated the quarantined release(s)
            if str(row["key"]).startswith(f"integrity:{source_id}/"):
                self.alerter.resolve(str(row["key"]))
        self.pipeline.flush_ledger()
        now = self.clock.now()
        self.queue.enqueue(JobKind.DISCOVER, source_id, now=now, payload={"source_id": source_id})
        # Its releases still in flight, whose fetch jobs the pause cancelled, go on as at a start
        # (they sat without a job until the next restart: 2026-10-26 review #57).
        for rec in self.store.releases(source_id=source_id):
            if rec.state not in (ReleaseState.PROMOTED, ReleaseState.QUARANTINED):
                self._enqueue_fetch(source_id, rec.version, now)

    # --- handlers ------------------------------------------------------------------------------

    def _spec(self, job: Job) -> SourceSpec | None:
        return self.sources.get(str(job.payload.get("source_id", "")))

    def _enqueue_fetch(self, source_id: str, version: str, now: datetime) -> Job | None:
        rec = self.store.get_release(source_id, version)
        host = None
        if rec is not None:
            host = _host(release_from_json(rec.ref))
        return self.queue.enqueue(
            JobKind.FETCH_RELEASE,
            f"{source_id}/{version}",
            now=now,
            payload={"source_id": source_id, "version": version},
            host=host,
        )

    def _upstream(self, spec: SourceSpec) -> list[ReleaseRef]:
        adapter = self.pipeline.resolve_adapter(spec)
        refs = list(adapter.discover(self.pipeline.ctx(spec)))
        if not refs:
            raise NoReleasesError(f"{spec.id}: upstream offers no releases")
        offers: list[Mapping[str, object]] = []
        for r in refs:
            try:
                gid = generation_id_for(r)
            except StepError:
                continue
            published = r.published.isoformat() if r.published else None
            offers.append({"generation_id": gid, "version": r.version, "published": published})
        self.store.put_offers(spec.id, offers, self.clock.now())
        return refs

    def holds_last_copy(self, source_id: str, generation: Generation) -> bool:
        """True unless upstream was recently seen serving this generation's version (PLAN §6.4).

        A generation upstream no longer serves is the last copy of that version and is never
        pruned; without a recent observation nothing can be proven redundant, so it is kept too.
        """
        if self.wiring.last_copy is not None:
            return self.wiring.last_copy(source_id, generation)
        seen = self.store.offers(source_id)
        if seen is None:
            return True
        offers, observed = seen
        if self.clock.now() - ensure_utc(observed) > self.settings.offer_max_age:
            return True
        return generation.generation_id not in {str(o.get("generation_id")) for o in offers}

    def _observe(self, spec: SourceSpec, newest: ReleaseRef) -> bool:
        """Apply the auto-pause rules to what upstream shows. Returns True if the source is now paused."""
        now = self.clock.now()
        health = self.store.source_health(spec.id)
        obs = Observation(
            license=newest.license,
            format=newest.format,
            newest_published=newest.published,
        )
        findings = auto_pause_findings(
            spec,
            observation=obs,
            known_format=health.observed_format,
            checksum_failures=health.checksum_failures,
            last_new_release_at=health.last_new_release_at,
            cadence_period=self.scheduler.source_cadence(spec).approx_period(),
            now=now,
        )
        if not findings and (
            (obs.format and obs.format != health.observed_format)
            or (obs.license and obs.license != health.observed_license)
        ):
            self.store.modify_source_health(
                spec.id,
                lambda h: replace(
                    h,
                    observed_format=obs.format or h.observed_format,
                    observed_license=obs.license or h.observed_license,
                ),
            )
        dormant = next((f for f in findings if f.reason is PauseReason.STALE), None)
        findings = [f for f in findings if f.reason is not PauseReason.STALE]
        for f in findings:
            pause_source(
                self.store,
                self.pipeline.ledger_outbox_writer,
                spec.id,
                f"{f.reason.value}: {f.detail}",
                alerter=self.alerter,
            )
        self._note_dormant(spec.id, dormant.detail if dormant else None)
        self.pipeline.flush_ledger()
        return bool(findings) or self.store.source_health(spec.id).paused

    def _note_dormant(self, source_id: str, detail: str | None) -> None:
        """A dormant upstream (nothing new for 3x the cadence) is a warning, not a pause: the current
        generation keeps serving and discovery goes on at cadence, so a revived upstream clears it by
        itself. Pausing it (until 2026-10-14) stopped discovery for good and raised a critical alert
        for 36 Kiwix sites that are simply finished."""
        key = f"dormant:{source_id}"
        if detail is None:
            self.alerter.resolve(key)
            return
        self.alerter.raise_(
            Alert(
                key=key,
                severity=Severity.WARNING,
                message=f"source {source_id} upstream dormant: {detail}; the current generation keeps"
                " serving, discovery goes on at cadence",
                data={"source_id": source_id, "reason": f"stale: {detail}"},
            )
        )

    def _mark_cycle_ok(self, source_id: str) -> None:
        now = self.clock.now()
        self.store.modify_source_health(source_id, lambda h: replace(h, last_cycle_ok=now))
        self.alerter.resolve(f"retention-window:{source_id}")

    def _discover(self, job: Job) -> JobResult:
        spec = self._spec(job)
        if spec is None:
            return JobResult(Handled.CANCEL, note="unknown source")
        if self.store.source_health(spec.id).paused:
            return JobResult(Handled.CANCEL, note="source paused")
        newest = max(self._upstream(spec), key=lambda r: version_key(r.version))
        if self._observe(spec, newest):
            return JobResult(Handled.CANCEL, note="source paused by policy")
        now = self.clock.now()
        rec = self.store.get_release(spec.id, newest.version)
        current = self.wiring.vault.current(spec.id)
        if rec is None:
            gid = generation_id_for(newest)
            if current is not None and version_key(current.generation_id) >= version_key(gid):
                self._mark_cycle_ok(spec.id)
                return JobResult()
            self.pipeline.register(newest)
            self._enqueue_fetch(spec.id, newest.version, now)
        elif rec.state is ReleaseState.PROMOTED:
            self._mark_cycle_ok(spec.id)
        elif rec.state is not ReleaseState.QUARANTINED:
            self._enqueue_fetch(spec.id, newest.version, now)
        return JobResult()

    def _fetch_release(self, job: Job) -> JobResult:
        source_id, version = str(job.payload["source_id"]), str(job.payload["version"])
        result = self.pipeline.run(source_id, version, cancel=self.stopping.is_set)
        now = self.clock.now()
        match result.outcome:
            case Outcome.PROMOTED:
                self._mark_cycle_ok(source_id)
                self.queue.enqueue(JobKind.PRUNE, source_id, now=now, payload={"source_id": source_id})
                if self.wiring.parity is not None:  # protect the new generation soon (PLAN §8.1)
                    self.queue.enqueue(JobKind.PARITY, PARITY_KEY, now=now, payload={"backfill": True})
                return JobResult()
            case Outcome.BACKOFF:
                return JobResult(Handled.DEFER, run_after=result.record.next_attempt_at, note="backoff")
            case Outcome.DEFERRED:
                note = result.record.last_error or "deferred"
                return JobResult(Handled.DEFER, run_after=result.record.next_attempt_at, note=note[:500])
            case Outcome.CANCELLED:
                return JobResult(Handled.DEFER, run_after=now, note="shutdown")
            case Outcome.PAUSED:
                return JobResult(Handled.CANCEL, note="source paused")
            case Outcome.HELD | Outcome.QUARANTINED:
                return JobResult(note=result.outcome.value)

    def _health_probe(self, job: Job) -> JobResult:
        spec = self._spec(job)
        if spec is None:
            return JobResult(Handled.CANCEL, note="unknown source")
        newest = max(self._upstream(spec), key=lambda r: version_key(r.version))
        key = f"no-checksums:{spec.id}"
        if not newest.files or any(not f.checksums for f in newest.files):
            self.alerter.raise_(
                Alert(
                    key=key,
                    severity=Severity.WARNING,
                    message=f"{spec.id} {newest.version}: upstream publishes files without checksums",
                    data={"source_id": spec.id, "version": newest.version},
                )
            )
        else:
            self.alerter.resolve(key)
        self._observe(spec, newest)
        return JobResult()

    def _prune(self, job: Job) -> JobResult:
        spec = self._spec(job)
        if spec is None:
            return JobResult(Handled.CANCEL, note="unknown source")
        retention = spec.raw.get("retention")
        policy = GfsPolicy.from_registry(retention if isinstance(retention, Mapping) else None)  # pyright: ignore[reportUnknownArgumentType]
        if policy is None:
            return JobResult(note="non-GFS retention: nothing to prune")
        vault = self.wiring.vault
        current = vault.current(spec.id)
        current_set = list(vault.current_set(spec.id))
        needed = self._needed_generations(spec, current_set)
        promoted = {
            g.generation_id: g.promoted_at for g in self.store.generation_stats(spec.id, limit=10_000)
        }
        if not promoted and not spec.partitioned and current is not None:
            # A promoted source without promotion history: the state DB was lost or replaced, so the
            # known-good anchors are unknown. Prune nothing rather than guess (audit M7).
            return JobResult(note="no promotion history in the state DB: nothing pruned")
        in_flight = {
            r.generation_id
            for r in self.store.releases(source_id=spec.id)
            if r.state not in (ReleaseState.PROMOTED, ReleaseState.QUARANTINED)
        }
        infos = [
            GenerationInfo.from_generation(
                g,
                holds_last_copy=self.holds_last_copy(spec.id, g),
                known_good=g.generation_id in promoted,
                settled=self._settled(spec.id, g.generation_id, promoted.get(g.generation_id)),
                needed=g.generation_id in needed,
                in_flight=g.generation_id in in_flight,
            )
            for g in vault.generations(spec.id)
        ]
        if spec.partitioned:  # ADR-0010: a partition never supersedes another partition
            plan = plan_partitioned_retention(infos, policy, current=[g.generation_id for g in current_set])
        else:
            plan = plan_retention(infos, policy, current=current.generation_id if current else None)
        dry_run = self.wiring.pruner is None or self.settings.prune_dry_run
        last_copies = [i.generation_id for i in infos if i.holds_last_copy]
        self.pipeline.ledger_outbox_writer(
            "retention.plan",
            spec.id,
            {
                "keep": list(plan.keep),
                "prune": list(plan.prune),
                "dry_run": dry_run,
                "last_copy": last_copies,
            },
        )
        failed: list[str] = []
        if not dry_run and self.wiring.pruner is not None:
            for gid in plan.prune:
                try:
                    self.wiring.pruner(spec.id, gid)  # moves aside under pruned/; never deletes
                except Exception as exc:  # e.g. the vault refuses: keep going, report it
                    failed.append(f"{gid}: {exc}")
                    continue
                self.pipeline.ledger_outbox_writer(
                    "retention.pruned", f"{spec.id}/{gid}", {"generation_id": gid}
                )
        self.pipeline.flush_ledger()
        if failed:
            raise StepError(f"{spec.id}: could not prune {'; '.join(failed)}")
        return JobResult()

    def _needed_generations(self, spec: SourceSpec, current_set: Sequence[Generation]) -> set[str]:
        """Generations the current ones read files from (adapters with ``GenerationDependencies``).

        Raises :class:`StepError` if a dependency list cannot be read: nothing is pruned blind.
        """
        try:
            adapter = self.pipeline.resolve_adapter(spec)
        except StepError:
            return set()
        if not isinstance(adapter, GenerationDependencies):
            return set()
        needed: set[str] = set()
        ctx = self.pipeline.ctx(spec)
        for g in current_set:
            try:
                needed |= adapter.depends_on(ctx, self.wiring.vault.generation_path(spec.id, g.generation_id))
            except Exception as exc:
                raise StepError(
                    f"{spec.id}/{g.generation_id}: cannot list what it reads from: {exc}"
                ) from exc
        return needed

    def _settled(self, source_id: str, generation_id: str, promoted_at: datetime | None) -> bool:
        """A promoted generation is the known-good anchor once it survived ``settle_days`` and a scrub."""
        if self.integrity is not None:
            return self.integrity.settled(source_id, generation_id, promoted_at)
        return promoted_at is not None  # without the guard: any promoted generation (old behaviour)

    def _scrub_slice(self, job: Job) -> JobResult:
        index, count = int(job.payload["slice"]), int(job.payload["slices"])
        if self.wiring.scrub is not None:
            result = self.wiring.scrub(index, count) or {}
            critical = result.get("critical")
            if critical:
                self.alerter.raise_(
                    Alert(
                        "vault-integrity",
                        Severity.CRITICAL,
                        f"scrub stopped without repairing anything: {critical}",
                        {"slice": index},
                    )
                )
            else:
                self.alerter.resolve("vault-integrity")
        self.scheduler.scrub_slice_done(index)
        return JobResult()

    def _drill(self, job: Job) -> JobResult:
        if self.wiring.drill is None:
            return JobResult(note="no drill hook wired")
        result = dict(self.wiring.drill())
        self.pipeline.ledger_outbox_writer("drill.result", "warden", result)
        self.pipeline.flush_ledger()
        if result.get("ok") is False:
            self.alerter.raise_(
                Alert("drill-failed", Severity.CRITICAL, "monthly integrity drill failed", {"result": result})
            )
        else:
            self.alerter.resolve("drill-failed")
        return JobResult()

    def _discovery_bots(self, job: Job) -> JobResult:
        if job.key == GLOBAL_KEY:
            if self.wiring.discovery_bots is None:
                return JobResult(note="no discovery hook wired")
            self.handle_candidates(list(self.wiring.discovery_bots()))
            return JobResult()
        bot = self.bots.get(str(job.payload.get("bot", job.key)))
        if bot is None:
            return JobResult(Handled.CANCEL, note="unknown bot")
        meta_key = f"bot:{bot.name}"
        previous: object = json.loads(self.store.get_meta(meta_key) or "{}")
        workdir = self.settings.workdir / "bots" / bot.name
        workdir.mkdir(parents=True, exist_ok=True)
        ctx = BotContext(
            fetcher=self.wiring.fetcher,
            sources=self.wiring.sources,
            now=self.clock.now(),
            user_agent=self.settings.user_agent,
            workdir=workdir,
            gate=self._gate(),
            adapter_for=self.pipeline.resolve_adapter,
            ctx_for=self.pipeline.ctx,
            previous=_notes(previous),
        )
        try:
            result = bot.run(ctx)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            self._record_bot(meta_key, {"at": ctx.now.isoformat(), "ok": False, "error": error})
            raise
        self._apply_bot_result(bot, result, meta_key)
        return JobResult()

    def _apply_bot_result(self, bot: Bot, result: BotResult, meta_key: str) -> None:
        for alert in result.alerts:
            self.alerter.raise_(alert)
        raised = {a.key for a in result.alerts}
        for key in result.resolved:
            if key not in raised:
                self.alerter.resolve(key)
        decided = self.handle_candidates(list(result.candidates))
        summary: dict[str, object] = {
            "at": self.clock.now().isoformat(),
            "ok": True,
            "candidates": len(result.candidates),
            "proposals": decided,
            "alerts": sorted(raised),
            "notes": dict(result.notes),
        }
        self._record_bot(meta_key, summary)
        self.pipeline.ledger_outbox_writer(
            "curator.bot",
            bot.name,
            {"candidates": len(result.candidates), "proposals": decided, "alerts": sorted(raised)},
        )
        self.pipeline.flush_ledger()

    def _record_bot(self, meta_key: str, summary: Mapping[str, object]) -> None:
        self.store.set_meta(meta_key, json.dumps(summary, sort_keys=True, default=str))

    def bot_runs(self) -> dict[str, dict[str, object]]:
        """Last summary of every bot (System Monitor)."""
        out: dict[str, dict[str, object]] = {}
        for name in sorted(self.bots):
            raw = self.store.get_meta(f"bot:{name}")
            out[name] = json.loads(raw) if raw else {}
        return out

    def _gate(self) -> GateConfig:
        return self.wiring.gate_provider() if self.wiring.gate_provider is not None else self.wiring.gate

    def handle_candidates(self, candidates: Sequence[Candidate]) -> list[int]:
        """Run candidates through the policy gate (PLAN §5.4). Returns the new proposal ids.

        A candidate key is proposed once, whatever the owner decides later. AUTO_PROMOTE is applied
        through ``Wiring.promoter`` (the local registry overlay) when one is wired; REJECT is final.
        """
        known = self.store.proposal_keys()
        gate = self._gate()
        ids: list[int] = []
        for candidate in candidates:
            if candidate.key in known:
                continue
            known.add(candidate.key)
            now = self.clock.now()
            proposal = evaluate_candidate(candidate, gate, self.wiring.sources)
            # Recorded before it is applied: a promoter that fails leaves an open proposal, never an
            # applied change nobody can trace (audit LOW).
            pid = self.store.add_proposal(candidate.key, proposal.decision.value, proposal.to_json(), now)
            status = "open"
            if proposal.decision is Decision.REJECT:
                status = "rejected"
            elif proposal.decision is Decision.AUTO_PROMOTE and self.wiring.promoter is not None:
                self.wiring.promoter(proposal)
                status = "applied"
            if status != "open":
                self.store.set_proposal_status(pid, status)
            self.pipeline.ledger_outbox_writer(
                "policy.decision",
                candidate.key,
                {
                    "decision": proposal.decision.value,
                    "score": proposal.score,
                    "title": proposal.title,
                    "proposal_id": pid,
                    "status": status,
                },
            )
            if self.wiring.proposal_recorder is not None:
                self.wiring.proposal_recorder(ProposalRecord(pid, status, now, proposal))
            if self.wiring.proposal_sink is not None:
                self.wiring.proposal_sink(proposal)
            ids.append(pid)
        self.pipeline.flush_ledger()
        return ids

    def _parity(self, job: Job) -> JobResult:
        if self.wiring.parity is None:
            return JobResult(note="no parity hook wired")
        summary = dict(self.wiring.parity(self.holds_last_copy))
        now = self.clock.now()
        self.store.set_meta("parity:last", json.dumps({"at": now.isoformat(), **summary}, default=str))
        if summary.get("created") or summary.get("skipped") or summary.get("sets_done"):
            self.pipeline.ledger_outbox_writer("parity.run", "warden", summary)
            self.pipeline.flush_ledger()
        skipped = summary.get("skipped")
        if isinstance(skipped, list) and skipped:
            self.alerter.raise_(
                Alert(
                    "parity-skipped",
                    Severity.WARNING,
                    "parity could not be created for some generations; see the parity.run ledger event",
                    {"skipped": cast(list[object], skipped)},
                )
            )
        else:
            self.alerter.resolve("parity-skipped")
        pending = summary.get("pending")
        if isinstance(pending, int) and pending > 0 and summary.get("in_progress"):
            # Budget reached with work left: continue soon (the hook paces itself).
            return JobResult(Handled.DEFER, run_after=now + self.settings.parity_continue, note="more to do")
        return JobResult()

    # --- watchdog and health alerts -------------------------------------------------------------

    def maybe_watchdog(self) -> None:
        """:meth:`watchdog` at most every ``WATCHDOG_INTERVAL`` seconds (monotonic clock)."""
        mono = time.monotonic()
        if self._watchdog_at is None or mono - self._watchdog_at >= WATCHDOG_INTERVAL:
            self._watchdog_at = mono
            self.watchdog()

    def watchdog(self) -> None:
        """Requeue orphaned jobs, extend live leases, alert on stuck jobs and releases (M2, M9).

        A job is orphaned when the DB says it runs but no thread of this daemon owns it (its thread
        died while recording the outcome, e.g. the DB was briefly read-only). Only the daemon calls
        this: it holds the daemon lock, so no other process runs jobs.
        """
        now = self.clock.now()
        mono = time.monotonic()
        with self._lock:
            active = dict(self._active)
        orphans = sorted(self.queue.running_ids() - set(active))
        if orphans:
            n = self.queue.requeue(orphans, now, "requeued by the watchdog: no thread owned it")
            log.warning("orphaned jobs requeued", extra={"fields": {"jobs": orphans, "requeued": n}})
        # A stuck alert whose job this daemon no longer runs (it ended while an alert write failed, or
        # an earlier daemon raised it) is resolved: compared on the whole key, since job keys may
        # hold ':' and '/' (2026-11-04 trawl).
        running = {_stuck_key(job.kind, job.key) for job, _ in active.values()}
        for row in self.store.open_alerts():
            key = str(row["key"])
            if key.startswith(_STUCK_PREFIX) and key not in running:
                self.alerter.resolve(key)
        for job, started in active.values():
            self.queue.extend_lease(job, now + self.settings.lease)
            key = _stuck_key(job.kind, job.key)
            if mono - started > self.settings.job_stuck_after.total_seconds():
                self.alerter.raise_(
                    Alert(
                        key,
                        Severity.WARNING,
                        f"{job.kind.value} {job.key} has been running for {(mono - started) / 3600:.1f} h",
                        {"kind": job.kind.value, "key": job.key},
                    )
                )
        self.check_stuck_releases(now)
        self._check_rss()
        try:  # last, and never in the way of the checks above
            self._owner_prune(now)
        except Exception:
            log.exception("could not bring the owner-action alerts up to date")

    def check_stuck_releases(self, now: datetime | None = None) -> list[str]:
        """``stuck:<release>`` for a release that has not left its state for ``stuck_after``.

        An open alert follows its row: when the row says something else than the alert, the alert's
        text is rewritten (same alert, same date, no delivery). ``stuck:fr`` said "deferred (busy)
        ... pid 1087836" for ten days while its row said "crashed in refined" (2026-11-10). A row
        that did not change costs no write. Returns the keys newly raised.
        """
        now = now or self.clock.now()
        raised: list[str] = []
        open_now = {
            str(r["key"]): str(r["message"])
            for r in self.store.open_alerts()
            if str(r["key"]).startswith("stuck:")
        }
        for rec in self.store.releases():
            key = f"stuck:{rec.subject}"
            since = rec.state_since
            stuck = (
                rec.state not in (ReleaseState.PROMOTED, ReleaseState.QUARANTINED)
                and rec.hold_reason is None
                and since is not None
                and now - since > self.settings.stuck_after
                and not self.store.source_health(rec.source_id).paused
            )
            if stuck and since is not None:
                started = rec.step_started_at
                if rec.step_token is not None and started is not None and now - started < STEP_SETTLES:
                    # A step that has just started may only be asking for a lock: a release waiting
                    # for a busy one starts a step every `defer_delay` and is back to waiting within
                    # seconds. Its alert is left as it is until the step has lasted (or ended), so
                    # the text does not go back and forth with every try.
                    continue
                alert = Alert(
                    key,
                    Severity.WARNING,
                    self._stuck_message(rec, since),
                    {"source_id": rec.source_id, "version": rec.version, "state": rec.state.value},
                )
                if key not in open_now:
                    if self.alerter.raise_(alert):
                        raised.append(key)
                elif open_now[key] != alert.message:
                    self.alerter.refresh(alert)
            elif key in open_now:
                self.alerter.resolve(key)
        return raised

    def _stuck_message(self, rec: ReleaseRecord, since: datetime) -> str:
        """What a stuck release is doing, from its row alone: no "for N hours", no time of the next
        try, nothing that differs between two checks of an unchanged row."""
        if rec.step_token is not None:
            what = "its step is running"
            if rec.step_started_at is not None:
                what = f"its step has been running since {rec.step_started_at:%Y-%m-%d %H:%M} UTC"
        elif self.pipeline.held_for_owner(rec):
            what = f"waiting for `wsp retry {rec.source_id} {rec.version}`"
        elif rec.next_attempt_at is not None:
            what = "waiting to try again"
        else:
            what = "queued"
        if rec.crash_state is not None and rec.crash_count:
            times = "once" if rec.crash_count == 1 else f"{rec.crash_count} times"
            what += f" (crashed {times} in {rec.crash_state.value})"
        return (
            f"{rec.subject} has been {rec.state.value} since {since:%Y-%m-%d %H:%M} UTC; now: {what};"
            f" last error: {rec.last_error or 'none'}"
        )

    def _check_rss(self) -> None:
        rss = _rss_bytes()
        if rss is None:
            return
        self.metrics.set("rss_bytes", "Resident memory of the orchestrator process", rss)
        limit = self.settings.rss_alert_mb * 1024 * 1024
        if rss > limit:
            self.alerter.raise_(
                Alert(
                    "orchestrator-rss",
                    Severity.WARNING,
                    f"the orchestrator uses {rss / 2**20:.0f} MiB"
                    f" (alert above {self.settings.rss_alert_mb} MiB)",
                    {"rss_bytes": rss},
                )
            )
        elif rss < limit * 0.8:
            self.alerter.resolve("orchestrator-rss")

    # --- metrics -------------------------------------------------------------------------------

    def maybe_refresh_metrics(self) -> None:
        """:meth:`refresh_metrics` at most every ``metrics_interval_seconds`` (each write fsyncs)."""
        mono = time.monotonic()
        if self._metrics_at is None or mono - self._metrics_at >= self.settings.metrics_interval_seconds:
            self._metrics_at = mono
            self.refresh_metrics()

    def refresh_metrics(self) -> None:
        m = self.metrics
        m.reset_gauge("jobs")
        for (kind, status), n in self.queue.depth().items():
            if status in ("pending", "running"):
                m.set("jobs", "Active jobs by type and status", n, {"kind": kind, "status": status})
        m.reset_gauge("releases")
        counts = Counter(r.state.value for r in self.store.releases())
        for state, n in counts.items():
            m.set("releases", "Releases by state", n, {"state": state})
        m.set("alerts_open", "Open alerts", len(self.store.open_alerts()))
        paused = sum(self.store.source_health(s).paused for s in self.sources)
        m.set("sources_paused", "Paused sources", paused)
        m.set("last_refresh_timestamp_seconds", "Last metrics refresh", self.clock.now().timestamp())
        if self.settings.metrics_path is not None:
            m.write(self.settings.metrics_path)

    def sleep_seconds(self) -> float:
        """How long the main loop may sleep before something could become due.

        Only future times count: a due job that waits for capacity is started when a running job
        finishes (the :class:`Waker`), not by polling (audit H6).
        """
        now = self.clock.now()
        candidates = [self.settings.poll_interval_seconds]
        for when in (self.queue.next_run_after(after=now), self.scheduler.next_wakeup(now)):
            if when is not None:
                candidates.append((when - now).total_seconds())
        floor = min(0.5, self.settings.poll_interval_seconds)
        return max(floor, min(candidates))


_RUNNING_MARK = "daemon:running"  # set while a daemon runs; still set at start = unclean stop
_UNCLEAN_STARTS = "daemon:unclean_starts"
_BOOT_ID = "daemon:boot_id"  # the machine boot the last daemon started in
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")


def _boot_id() -> str | None:
    """The kernel's id of this boot (new at every start of the machine, WSL included), or None."""
    try:
        return BOOT_ID_PATH.read_text(encoding="ascii").strip() or None
    except (OSError, ValueError):
        return None


CRASH_LOOP_STARTS = 3
CRASH_LOOP_WINDOW = timedelta(hours=1)
WATCHDOG_INTERVAL = 60.0  # seconds between watchdog passes in the daemon loop


def _rss_bytes() -> int | None:
    try:
        text = open("/proc/self/status", encoding="ascii").read()  # noqa: SIM115 - tiny procfs read
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    return None


def _notes(summary: object) -> Mapping[str, object]:
    """The ``notes`` of a stored bot summary (handed to the bot's next run as ``previous``)."""
    if not isinstance(summary, dict):
        return {}
    notes = cast(dict[str, object], summary).get("notes")
    return cast(dict[str, object], notes) if isinstance(notes, dict) else {}
