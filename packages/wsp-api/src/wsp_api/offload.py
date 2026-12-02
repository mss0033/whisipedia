"""A bounded executor for work that may block on the NAS or a ZIM worker (audit 2026-10-11 #5).

FastAPI runs plain ``def`` routes on one shared thread pool (40 threads). When the NAS stalls, routes
that read it pile up there until nothing else (not even ``/v1/health``) gets a thread. Routes that may
block therefore run here instead: a few dedicated threads, a bounded number of admitted calls, and a
deadline per call. Over capacity a call is refused at once with ``503``; past its deadline the caller
gets ``503`` (the thread finishes in the background and keeps its slot until then, so a stuck NAS
sheds load instead of queueing it).

A call may be given more time once, for a wait that is known to be long and worth it: the first read
of an archive that is still being opened after a restart (:func:`patience`). On 2026-12-02 the API
was restarted at 13:04:54 and the reader asked for a Wikipedia page 25 s later: the 119 GB archive
took until about 13:06:42 to open over SMB, and the three requests made meanwhile each answered 503,
after 15.1 s (the ZIM reader's deadline), 15.1 s and 20.0 s (this pool's). Nothing was lost (the
open went on in the worker, and the fourth request answered in under two seconds), but every caller
that does not retry by itself saw an error for a page the library holds. The time is given only
where a route asks for it (:func:`waiting_for_opens`, :func:`wait_for`: the document route, around
the read of the document itself; not a search, not a page's link checks), by a pool told to
(``patient``: the others give none), to a few calls at a time, once per call and only while it
waits: the other threads keep answering at the usual deadline, and a NAS that stalls after the
wait is answered 503 at it.

The threads are daemon threads, started on demand: a read stuck in the kernel on a dead SMB mount must
not keep the process from exiting (``concurrent.futures.ThreadPoolExecutor`` joins its threads at exit).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import queue
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Generator
from concurrent.futures import Future, wait
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

from wsp_api.errors import RETRY_AFTER, ApiError, is_storage_error, storage_unavailable

log = logging.getLogger(__name__)

# RETRY_AFTER: wsp_api.errors'
__all__ = ["RETRY_AFTER", "DaemonPool", "LinkChecks", "Offload", "wait_for", "waiting_for_opens"]


class _Deadline:
    """When one admitted call is given up on (``time.monotonic``), and whether it was given more time.
    Read and written under its pool's lock: the event loop reads it, the pool's thread moves it."""

    __slots__ = ("asked", "at", "base", "gone", "moved", "patient", "wakeup", "willing")

    def __init__(self, base: float, moved: Callable[[], None]) -> None:
        self.base = base  # the call's own deadline, in seconds: what it gets again after a long wait
        self.at = time.monotonic() + base
        self.patient = False  # holding more time now
        self.asked = False  # ... or has held it: a call is given it once
        self.willing = False  # inside :func:`waiting_for_opens`
        self.moved = moved  # tells the waiting event loop that ``at`` is earlier than it was
        self.gone = False  # nobody waits for the answer any more (given up on, or cancelled)
        self.wakeup = threading.Event()  # ends the call's thread's sleep in :func:`wait_for`


# The call the current thread runs for an Offload, if it does: how code deep inside a route (the ZIM
# reader) asks for more time without every layer between passing a deadline along.
_CALL: contextvars.ContextVar[tuple[Offload, _Deadline] | None] = contextvars.ContextVar(
    "wsp_api_offload_call", default=None
)


@contextlib.contextmanager
def waiting_for_opens() -> Generator[None]:
    """``with waiting_for_opens():`` around the part of a route whose reads are what the caller asked
    for (the document itself): only there is a long wait given (:func:`wait_for`). Without it the
    one long wait of a call went to whichever archive was read first, a link check of the page as
    well as its own (review 2026-12-02), and a search naming a page of an archive not open yet held
    a search thread for two minutes. Outside an :class:`Offload` call it does nothing."""
    current = _CALL.get()
    if current is None:
        yield
        return
    call = current[1]
    was, call.willing = call.willing, True  # only this call's own thread writes and reads it
    try:
        yield
    finally:
        call.willing = was


def wait_for[T](future: Future[T], usual: float | None, patient_for: float = 0.0) -> T:
    """``future``'s result, waited for in the current thread: ``usual`` seconds (``None``: until the
    current call's deadline; outside an :class:`Offload` call, as long as it takes), or up to
    ``patient_for`` seconds when that is more and the call is given the time. Raises
    :class:`concurrent.futures.TimeoutError` past that.

    The time is given inside :func:`waiting_for_opens` only, by a pool that gives any, while it has
    some left, once per call (one ``Offload.run``: a route cannot add long waits up), and not after
    the caller has its answer. While the wait lasts the call's deadline is ``patient_for`` away plus
    its own; when the wait ends, however it ends, the deadline is the call's own from that moment
    (the work after the wait gets its usual time, and no more) and the pool has the patience back.
    A caller that went away meanwhile (its request was cancelled) ends the long wait: the pool has
    the patience back at once, and the thread waits no longer than ``usual``."""
    current = _CALL.get()
    if current is None:
        return future.result(timeout=usual)
    pool, call = current
    started = time.monotonic()
    more = pool.grant(call, patient_for) if patient_for > (usual or 0.0) else 0.0
    if not more:
        return future.result(timeout=pool.remaining(call) if usual is None else usual)
    try:
        future.add_done_callback(lambda _: call.wakeup.set())
        while not future.done():
            # A caller that left: no longer than usual. Else the time given.
            left = started + ((usual or 0.0) if pool.abandoned(call) else more) - time.monotonic()
            if left <= 0:
                raise FutureTimeout
            call.wakeup.wait(left)
            call.wakeup.clear()  # what set it is seen by the checks above: they come after
        return future.result()
    finally:
        pool.settle(call)


_Job = tuple[Callable[[], Any], Future[Any]] | None


class DaemonPool:
    """Up to ``workers`` daemon threads running submitted calls in order."""

    def __init__(self, workers: int, name: str) -> None:
        self._max = max(1, workers)
        self._name = name
        self._jobs: queue.SimpleQueue[_Job] = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._threads = 0
        self._idle = 0
        self._closed = False

    def submit(self, fn: Callable[[], Any]) -> Future[Any]:
        future: Future[Any] = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("pool closed")
            spawn = self._idle == 0 and self._threads < self._max
            if spawn:
                self._threads += 1
            else:
                self._idle -= 1 if self._idle else 0
        self._jobs.put((fn, future))
        if spawn:
            threading.Thread(target=self._work, name=f"{self._name}-{self._threads}", daemon=True).start()
        return future

    def _work(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            fn, future = job
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(fn())
                except BaseException as exc:
                    future.set_exception(exc)
            with self._lock:
                self._idle += 1

    def close(self) -> None:
        with self._lock:
            self._closed = True
            n = self._threads
        for _ in range(n):
            self._jobs.put(None)


class Offload:
    def __init__(
        self,
        *,
        workers: int = 8,
        queue: int = 32,
        timeout: float = 20.0,
        name: str = "nas",
        share: bool = False,
        on_storage_error: Callable[[], None] | None = None,
        patient: int = 0,
    ) -> None:
        """``patient``: how many calls at a time may hold more time than ``timeout`` (:func:`wait_for`).
        None by default: a pool gives it only when told to, and then to fewer calls than it has
        threads (the library's gives half), so the rest are never held past the usual deadline by
        archives that are still opening (2026-10-19: every thread waited for a cold open and page
        views failed as busy).

        ``share``: this pool's calls read the library's share and nothing else, so "no such file"
        from one is the share not being mounted (503), not a bug (500). ``on_storage_error`` hears of
        every call the share refused (the storage watch: health says so at once); not of a "no such
        file", which one missing file also gives while the share answers: the watch's own look at the
        roots tells a share that is not mounted, and health must not say "unreachable" for a file."""
        self.share = share
        self.on_storage_error = on_storage_error
        self.name = name
        self.timeout = timeout
        self.capacity = workers + queue
        self._slots = threading.BoundedSemaphore(self.capacity)
        self._pool = DaemonPool(workers, name)
        self._lock = threading.Lock()
        self.admitted = 0  # calls in the pool now (running or queued)
        self.shed = 0
        self.timed_out = 0
        self.storage_errors = 0
        self.patient_capacity = max(0, patient)
        self.patient = 0  # calls holding more time now (each in its one long wait)
        self.patience_granted = 0
        self.patience_refused = 0

    def _release(self, _: Future[Any]) -> None:
        with self._lock:
            self.admitted -= 1
        self._slots.release()

    def grant(self, call: _Deadline, seconds: float) -> float:
        """:func:`wait_for`'s long wait for ``call``, one of this pool's: ``seconds``, or ``0.0``."""
        with self._lock:
            now = time.monotonic()
            # Only where the route asked; once a call; and not after the caller got its 503 or left.
            if not call.willing or call.asked or call.gone or call.at <= now:
                return 0.0
            if self.patient >= self.patient_capacity:
                self.patience_refused += 1
                return 0.0
            call.patient = call.asked = True
            self.patient += 1
            self.patience_granted += 1
            call.at = max(call.at, now + seconds + call.base)
            return seconds

    def settle(self, call: _Deadline) -> None:
        """The wait ``call`` was given time for is over: its own deadline from now. The event loop
        is told: it sleeps until the deadline it last read, and a route that stalled after its archive
        opened was given up on when the whole of the time given had passed, not ``base`` seconds
        after the open (review 2026-12-02: 5.5 s where 1.5 s was meant)."""
        with self._lock:
            if not call.patient:
                return
            call.patient = False
            self.patient -= 1
            call.at = min(call.at, time.monotonic() + call.base)
        call.moved()

    def remaining(self, call: _Deadline) -> float:
        """Seconds until ``call`` is given up on (``0.0``: it has been)."""
        with self._lock:
            return max(0.0, call.at - time.monotonic())

    def abandoned(self, call: _Deadline) -> bool:
        with self._lock:
            return call.gone

    def _abandon(self, call: _Deadline) -> None:
        """Nobody waits for ``call`` any more: its patience goes back to the pool now, not when its
        thread's wait ends. A reader clicking through four pages of archives not open yet left none
        for the page they stayed on, for up to two minutes (review 2026-12-02)."""
        with self._lock:
            call.gone = True
            if call.patient:
                call.patient = False
                self.patient -= 1
        call.wakeup.set()

    def _in_call[R](self, call: _Deadline, fn: Callable[[], R]) -> R:
        token = _CALL.set((self, call))
        try:
            return fn()
        finally:
            _CALL.reset(token)

    async def run[R](self, fn: Callable[[], R], *, timeout: float | None = None) -> R:
        if not self._slots.acquire(blocking=False):
            with self._lock:
                self.shed += 1
            raise ApiError(503, "busy", "the library is busy; try again shortly", retry_after=RETRY_AFTER)
        with self._lock:
            self.admitted += 1
        loop = asyncio.get_running_loop()
        moved = asyncio.Event()

        def wake() -> None:  # from the pool's thread
            with contextlib.suppress(RuntimeError):  # the loop is closed: nobody waits
                loop.call_soon_threadsafe(moved.set)

        call = _Deadline(self.timeout if timeout is None else timeout, wake)
        try:
            future: Future[R] = self._pool.submit(lambda: self._in_call(call, fn))
        except RuntimeError:  # closed
            self._release(Future())
            raise ApiError(
                503, "unavailable", "the server is shutting down", retry_after=RETRY_AFTER
            ) from None
        future.add_done_callback(self._release)
        waiter = asyncio.wrap_future(future)
        try:
            # Not ``asyncio.wait_for``: the deadline may move while the call runs (:func:`patience`).
            while not waiter.done():
                moved.clear()  # before the deadline is read: a move after that sets it again
                left = self.remaining(call)
                if left <= 0:
                    raise TimeoutError
                nudge = asyncio.ensure_future(moved.wait())
                try:
                    await asyncio.wait({waiter, nudge}, timeout=left, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    nudge.cancel()
            return waiter.result()
        except TimeoutError:
            with self._lock:
                self.timed_out += 1
            raise ApiError(
                503, "timeout", "the library storage did not answer in time", retry_after=RETRY_AFTER
            ) from None
        except OSError as exc:
            # The share is away (EHOSTDOWN, EIO...) or, for a pool that reads only it, not mounted: an
            # answer to try again, not a 500 (2026-11-18: the watchdog restarted the API for those).
            if not is_storage_error(exc, missing=self.share):
                raise
            with self._lock:
                self.storage_errors += 1
            if self.on_storage_error is not None and is_storage_error(exc):
                self.on_storage_error()
            log.warning("%s: storage did not answer: %s: %s", self.name, type(exc).__name__, exc)
            raise storage_unavailable() from None
        finally:
            # Given up on, or the request itself was cancelled: a call still queued never starts (as
            # ``asyncio.wait_for`` did); one that runs finishes in the background and keeps its slot.
            if not waiter.done():
                waiter.cancel()
                self._abandon(call)

    def close(self) -> None:
        self._pool.close()


class LinkChecks:
    """Which of a page's links lead nowhere, remembered: an answer is kept ``ttl`` seconds and a link
    being looked up is not looked up twice, so a page asked again (the reader does, for links left
    unchecked) gets the lookups that finished meanwhile. Under a long ingest a page of Wikipedia links
    took six rounds, each starting the slow lookups again (2026-10-22). ``check`` returns ``True``
    (missing), ``False`` (there) or ``None`` (unknown just now: busy, not remembered)."""

    def __init__(self, pool: DaemonPool, *, ttl: float = 600.0, size: int = 20_000) -> None:
        self._pool = pool
        self._ttl = ttl
        self._size = size
        self._clock = time.monotonic
        self._known: OrderedDict[str, tuple[float, bool]] = OrderedDict()
        self._running: dict[str, Future[bool | None]] = {}
        self._lock = threading.Lock()

    def _run(self, address: str, check: Callable[[str], bool | None]) -> bool | None:
        try:
            result = check(address)
        finally:
            with self._lock:
                self._running.pop(address, None)
        if result is not None:
            with self._lock:
                self._known[address] = (self._clock(), result)
                self._known.move_to_end(address)
                while len(self._known) > self._size:
                    self._known.popitem(last=False)
        return result

    def missing(
        self, addresses: list[str], check: Callable[[str], bool | None], timeout: float
    ) -> tuple[list[str], list[str]]:
        """``(missing, unchecked)`` of ``addresses`` within ``timeout`` seconds."""
        answers: dict[str, bool] = {}
        waiting: dict[str, Future[bool | None]] = {}
        now = self._clock()
        with self._lock:
            for a in addresses:
                hit = self._known.get(a)
                if hit is not None and now - hit[0] < self._ttl:
                    answers[a] = hit[1]
                    continue
                running = self._running.get(a)
                if running is None:
                    running = self._pool.submit(lambda a=a: self._run(a, check))
                    self._running[a] = running
                waiting[a] = running
        if waiting:
            done, _ = wait(list(waiting.values()), timeout=timeout)
            for a, f in waiting.items():
                if f in done and f.exception() is None and (r := f.result()) is not None:
                    answers[a] = r
        return [a for a in addresses if answers.get(a)], [a for a in addresses if a not in answers]
