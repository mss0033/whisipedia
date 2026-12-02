"""Map-sheet tiles made in a worker process (:mod:`wsp_api.tileworker`), so that a PDF that makes
pdfium crash or take a gigabyte ends a worker, not the API.

The shape is :mod:`wsp_api.zimpool`'s, cut down to what tiles need:

* **One worker, one tile at a time.** A tile takes 3-60 ms; a second worker would double the memory
  that can be taken at once and gain nothing a reader sees.
* **A short queue, then 503.** At most ``queue`` requests are in the worker's hands (one being made,
  the rest waiting in its pipe). One more is refused at once with ``Retry-After``: nothing waits in a
  request thread, and nothing waits at all beyond the queue.
* **A deadline.** A caller waits at most its request's limit (``timeout`` for a tile, ``open_timeout``
  for what reads a whole file: a page's size, a preview) and is then answered 503. The worker is
  killed only when the request it is *working on* has had its own limit since the worker took it up
  (a read on a dead share, a file that sends pdfium round in circles): a tile that waited behind a
  slow open gives up without ending the worker that is doing nothing wrong.
* **Identical requests share one answer** while it is being made.
* **Strikes.** A file that was being worked on when the worker died, ran out of memory or was
  killed over a tile :data:`STRIKES` times within :data:`STRIKE_WINDOW` seconds is refused for the
  rest of that time instead of killing workers in a loop. Only the request the worker was working
  on is blamed: the others were only waiting. An open that took too long is not a strike: that is
  the share having a slow day, and the sheet must not stay refused after it is back.
* **Restart, and a fresh start now and then.** A dead worker is replaced on the next request (with a
  pause after several deaths in a row). After ``recycle_after`` requests an idle worker is replaced
  too: whatever a long-lived decoder has kept does not grow for ever.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import astuple, dataclass
from multiprocessing.connection import Connection
from pathlib import Path

from wsp_api.errors import RETRY_AFTER, ApiError
from wsp_api.tilerender import PageInfo, RenderFailed, SourceUnavailable, TileJob
from wsp_api.tileworker import ERROR, FAILED, HEADER, OK, UNAVAILABLE

log = logging.getLogger(__name__)

STRIKES = 3
STRIKE_WINDOW = 600.0
RESTART_BURST = 5  # starts within RESTART_WINDOW before pausing
RESTART_WINDOW = 60.0
RESTART_BACKOFF = 10.0
OPENS = frozenset({"info", "preview"})  # requests that read a whole file from the share
MAX_REPLY = 4 * 1024 * 1024  # bytes of one answer: a 512 px JPEG is under 300 kB

Key = tuple[str, tuple[object, ...]]


def busy(message: str, code: str = "busy") -> ApiError:
    return ApiError(503, code, message, retry_after=RETRY_AFTER)


@dataclass(slots=True)
class _Call:
    future: Future[bytes]
    file: str
    key: Key
    limit: float  # seconds the worker may work on it
    proc: subprocess.Popen[bytes]  # the worker it was sent to
    reads_file: bool  # one of OPENS, not a tile


class TileProcessPool:
    def __init__(
        self,
        *,
        queue: int = 16,
        timeout: float = 20.0,
        open_timeout: float = 60.0,  # what reads a whole file from the NAS: a page's size, a preview
        memory_bytes: int = 1536 * 1024 * 1024,
        recycle_after: int = 2000,
        max_open: int = 4,
        test_ops: bool = False,
    ) -> None:
        self.queue = max(1, queue)
        self.timeout = timeout
        self.open_timeout = max(timeout, open_timeout)
        self._memory_bytes = memory_bytes
        self._recycle_after = max(1, recycle_after)
        self._max_open = max_open
        self._test_ops = test_ops
        self._lock = threading.RLock()  # reentrant: a done future runs its callbacks at once
        self._proc: subprocess.Popen[bytes] | None = None
        self._out: Connection | None = None
        self._pending: dict[int, _Call] = {}  # in the order they were sent: the first is being made
        self._inflight: dict[Key, Future[bytes]] = {}
        self._next = 0
        self._served = 0  # requests this worker has been sent
        self._head_since = 0.0  # when the worker took up the request it is working on
        self._retiring = False  # the next start replaces a worker let go on purpose: no crash
        self._starts: deque[float] = deque(maxlen=RESTART_BURST)
        self._strikes: dict[str, deque[float]] = {}
        self._closed = False
        self._ending: subprocess.Popen[bytes] | None = None  # a worker that said it is about to end
        self.deaths = 0
        self.shed = 0
        self.timed_out = 0

    # --- what the routes call (wsp_api.tileroutes.Renderer) ---

    async def info(self, path: Path, ident: str) -> PageInfo:
        raw = await self.call("info", (str(path), ident), str(path), timeout=self.open_timeout)
        pages, width, height = json.loads(raw)
        return PageInfo(int(pages), float(width), float(height))

    async def preview(self, path: Path, ident: str) -> bytes:
        return await self.call("preview", (str(path), ident), str(path), timeout=self.open_timeout)

    async def tile(self, job: TileJob) -> bytes:
        kind, src, *numbers, ident = astuple(job)
        return await self.call("tile", (kind, src, ident, *numbers), src)

    async def call(
        self, op: str, args: tuple[object, ...], file: str, *, timeout: float | None = None
    ) -> bytes:
        limit = self.timeout if timeout is None else timeout
        future = self.submit(op, args, file, limit)
        answer = asyncio.wrap_future(future)
        # Looked at here: the awaiter below may be gone (its deadline, the reader leaving) by the
        # time the answer is an error.
        answer.add_done_callback(lambda f: f.cancelled() or f.exception())
        try:
            # Shielded: a reader who leaves, or this deadline, must not cancel the answer others share.
            return await asyncio.wait_for(asyncio.shield(answer), limit)
        except TimeoutError:
            with self._lock:
                self.timed_out += 1
            self._kill_if_stuck()
            raise busy("the map sheet did not render in time", "timeout") from None

    # --- plumbing ---

    def _command(self, fd_in: int, fd_out: int) -> list[str]:
        cmd = [
            sys.executable,
            "-B",  # never writes bytecode: it cannot (RLIMIT_FSIZE 0)
            "-m",
            "wsp_api.tileworker",
            f"--fd-in={fd_in}",
            f"--fd-out={fd_out}",
            f"--memory-bytes={self._memory_bytes}",
            f"--max-open={self._max_open}",
        ]
        return [*cmd, "--test-ops"] if self._test_ops else cmd

    def _start(self) -> None:
        """Start the worker (lock held)."""
        now = time.monotonic()
        burst = len(self._starts) == RESTART_BURST and now - self._starts[0] < RESTART_WINDOW
        if burst and now - self._starts[-1] < RESTART_BACKOFF:
            raise busy("the map renderer keeps failing; waiting before it is started again", "unavailable")
        to_child_r, to_child_w = os.pipe()
        to_parent_r, to_parent_w = os.pipe()
        try:
            proc = subprocess.Popen(  # noqa: S603 - our own interpreter and module
                self._command(to_child_r, to_parent_w),
                pass_fds=(to_child_r, to_parent_w),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError as exc:
            for fd in (to_child_r, to_child_w, to_parent_r, to_parent_w):
                os.close(fd)
            raise busy(f"the map renderer cannot be started: {exc}", "unavailable") from exc
        os.close(to_child_r)
        os.close(to_parent_w)
        self._proc = proc
        self._out = Connection(to_child_w, readable=False)
        self._served = 0
        if not self._retiring:  # a worker replaced on purpose is not a crash to pause after
            self._starts.append(now)
        self._retiring = False
        inbox = Connection(to_parent_r, writable=False)
        threading.Thread(target=self._receive, args=(proc, inbox), name="tile-worker", daemon=True).start()

    def submit(
        self, op: str, args: tuple[object, ...], file: str, limit: float | None = None
    ) -> Future[bytes]:
        key: Key = (op, args)
        with self._lock:
            if self._closed:
                raise busy("the server is shutting down", "unavailable")
            # Looked at on every request, not only when a caller's deadline passes: with the queue
            # full every caller is refused at once, and nobody would be left waiting to notice.
            self._kill_if_stuck()
            shared = self._inflight.get(key)
            if shared is not None:
                return shared
            self._check_strikes(file)
            if len(self._pending) >= self.queue:
                self.shed += 1
                raise busy("too many map tiles are waiting; try again shortly")
            if self._proc is not None and self._served >= self._recycle_after and not self._pending:
                self._retire()
            if self._proc is None:
                self._start()
            assert self._out is not None
            assert self._proc is not None
            rid = self._next
            self._next += 1
            future: Future[bytes] = Future()
            if not self._pending:
                self._head_since = time.monotonic()  # the worker takes it up at once
            self._pending[rid] = _Call(
                future, file, key, self.timeout if limit is None else limit, self._proc, op in OPENS
            )
            self._inflight[key] = future
            self._served += 1
            # If the worker is gone, its reader thread fails everything it held, this one included.
            with suppress(OSError, ValueError):
                self._out.send_bytes(json.dumps([rid, op, list(args)]).encode())
            return future

    def _receive(self, proc: subprocess.Popen[bytes], inbox: Connection) -> None:
        while True:
            try:
                raw = inbox.recv_bytes(MAX_REPLY)
                rid, status = HEADER.unpack_from(raw)
            except (EOFError, OSError, ValueError, struct.error):
                break  # the pipe closed, or an answer no worker of ours sends: that worker is done
            payload = raw[HEADER.size :]
            with self._lock:
                call = self._pending.get(rid)
                if call is not None and call.proc is not proc:
                    call = None  # another worker's request: this one cannot answer it
                if call is not None:
                    del self._pending[rid]
                    self._head_since = time.monotonic()  # the worker takes up the next one now
                    if self._inflight.get(call.key) is call.future:
                        del self._inflight[call.key]
                    if status == ERROR and payload == b"MemoryError":
                        # This file took the worker past its limit; the worker ends after saying so.
                        # That end is this file's doing, not the next request's.
                        self._strike(call.file)
                        self._ending = proc
            if call is None:
                continue
            if status == OK:
                call.future.set_result(payload)
            elif status == FAILED:
                call.future.set_exception(RenderFailed(payload.decode("utf-8", "replace")))
            elif status == UNAVAILABLE:
                call.future.set_exception(SourceUnavailable(payload.decode("utf-8", "replace")))
            else:
                name = payload.decode("utf-8", "replace")[:80]
                if status == ERROR and name == "MemoryError":
                    call.future.set_exception(busy("the map sheet needs more memory than a tile may take"))
                else:
                    call.future.set_exception(RuntimeError(f"tile worker: {name}"))
        inbox.close()
        self._died(proc)

    def _died(self, proc: subprocess.Popen[bytes]) -> None:
        try:
            code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = proc.wait()
        with self._lock:
            if self._proc is not proc:  # retired, killed or closed on purpose: already accounted for
                return
            lost = self._forget_worker()
            self.deaths += 1
            if lost and self._ending is not proc:  # it died over the request it was working on
                self._strike(lost[0].file)
            self._ending = None
        log.warning("tile worker (pid %d) ended with status %s and %d request(s)", proc.pid, code, len(lost))
        for call in lost:
            call.future.set_exception(busy("the map renderer stopped; try again", "unavailable"))

    def _forget_worker(self) -> list[_Call]:
        """Drop the worker and what it held (lock held); the caller answers those requests."""
        if self._out is not None:
            with suppress(OSError):
                self._out.close()
        self._proc = self._out = None
        lost = list(self._pending.values())
        self._pending.clear()
        for call in lost:
            if self._inflight.get(call.key) is call.future:
                del self._inflight[call.key]
        return lost

    def _retire(self) -> None:
        """Let an idle worker go (lock held): it ends when its pipe closes."""
        proc = self._proc
        self._forget_worker()
        self._retiring = True
        if proc is not None:
            threading.Thread(target=_reap, args=(proc,), name="tile-worker-reap", daemon=True).start()

    def _kill_if_stuck(self) -> None:
        """A caller's deadline passed. If the request the worker is working on has had its own limit
        since the worker took it up, the worker is stuck: kill it. Otherwise the caller only waited
        behind others, and the worker is left alone."""
        with self._lock:
            proc = self._proc
            head = next(iter(self._pending.values()), None)
            if proc is None or head is None or head.proc is not proc:
                return
            worked = time.monotonic() - self._head_since
            if worked < head.limit:
                return
            lost = self._forget_worker()
            self.deaths += 1
            if not head.reads_file:  # a tile of an open sheet that never came: the file's doing
                self._strike(head.file)
        log.warning(
            "tile worker (pid %d) killed: no answer in %.0f s; %d request(s) with it",
            proc.pid,
            worked,
            len(lost),
        )
        proc.kill()
        threading.Thread(target=_reap, args=(proc,), name="tile-worker-reap", daemon=True).start()
        for call in lost:
            call.future.set_exception(busy("the map renderer was restarted; try again", "unavailable"))

    def _check_strikes(self, file: str) -> None:
        """Lock held. Refuse a file that was being worked on at several recent deaths."""
        hits = self._strikes.get(file)
        if hits is None:
            return
        now = time.monotonic()
        while hits and now - hits[0] > STRIKE_WINDOW:
            hits.popleft()
        if not hits:
            del self._strikes[file]
        elif len(hits) >= STRIKES:
            raise busy(
                "this map sheet stopped the renderer repeatedly; it is refused for a while", "unavailable"
            )

    def _strike(self, file: str) -> None:
        """Lock held."""
        now = time.monotonic()
        for name in [n for n, hits in self._strikes.items() if not hits or now - hits[-1] > STRIKE_WINDOW]:
            del self._strikes[name]  # old news: the table holds only files that failed lately
        hits = self._strikes.setdefault(file, deque(maxlen=STRIKES))
        hits.append(now)
        if len(hits) >= STRIKES:
            log.error(
                "refusing tiles of %s for %.0f s: it stopped the renderer %d times",
                file,
                STRIKE_WINDOW,
                STRIKES,
            )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            proc = self._proc
            lost = self._forget_worker()
        if proc is not None:
            _reap(proc)
        for call in lost:
            call.future.set_exception(busy("the server is shutting down", "unavailable"))

    def stats(self) -> dict[str, object]:
        with self._lock:
            return {
                "pid": None if self._proc is None else self._proc.pid,
                "pending": len(self._pending),
                "deaths": self.deaths,
                "shed": self.shed,
                "timed_out": self.timed_out,
            }


def _reap(proc: subprocess.Popen[bytes]) -> None:
    """Wait for a worker whose pipe was closed; kill it if it does not go."""
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
