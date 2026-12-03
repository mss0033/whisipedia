"""Whether the library's storage (the NAS share) answers, known without asking it in a request.

2026-11-18, 17:48-18:02 EST: the share was away ("Host is down"). ``/v1/portal`` answered 500, the
health watchdog restarted the API for it, and six starts in a row died in ``Path.mkdir`` on the share.
The API now starts and stays up without the share (``wsp_cli.bootstrap.build_services`` touches it at
no point that must succeed), a read the share refuses is a 503 with ``Retry-After``
(:func:`wsp_api.errors.storage_unavailable`), and ``/v1/health`` says ``storage: "unreachable"``.

:class:`StorageWatch` stats the roots from its own thread: a ``stat`` on a CIFS mount whose server is
away can block for minutes, and ``/v1/health`` must answer at once. A look that has not come back
within :data:`STALE_AFTER` seconds counts as unreachable.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

log = logging.getLogger(__name__)

STALE_AFTER = 10.0  # seconds a stat may take before the storage counts as unreachable
State = Literal["ok", "unreachable"]


class StorageWatch:
    """``state()``: ``"ok"`` while every root answered the last look, else ``"unreachable"``.

    No roots (the sample library, tests): always ``"ok"``, and no thread. :meth:`mark_away` is for the
    readers: a read the share refused makes the state ``"unreachable"`` at once, until a look succeeds."""

    def __init__(
        self,
        roots: Sequence[Path] = (),
        *,
        every: float = 15.0,
        stat: Callable[[Path], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.roots = tuple(roots)
        self.every = every
        self._stat = stat  # None: os.stat, looked up at each call
        self._clock = clock
        self._lock = threading.Lock()
        self._ok = True
        self._looks: dict[int, float] = {}  # looks under way: token -> started at
        self._next = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def look(self) -> bool:
        """Stat every root once, in the calling thread (the watch's own, the snapshot refresher's;
        never a request's: it can block for minutes)."""
        if not self.roots:
            return True
        with self._lock:
            token = self._next = self._next + 1
            self._looks[token] = self._clock()
        ok, why = True, ""
        try:
            for root in self.roots:
                try:
                    (self._stat or os.stat)(root)
                except OSError as exc:
                    ok, why = False, f"{root}: {exc}"
                    break
        finally:
            with self._lock:
                took = self._clock() - self._looks.pop(token, self._clock())
                was, self._ok = self._ok, ok
        if ok and took > STALE_AFTER:
            # Said nowhere else: the state was "unreachable" meanwhile without a line in the log.
            log.warning(
                "storage: a look took %.0f s: unreachable for the part over %.0f s", took, STALE_AFTER
            )
        if was and not ok:
            log.warning("storage: does not answer: %s", why)
        elif ok and not was:
            log.warning("storage: the library storage answers again")
        return ok

    def mark_away(self) -> None:
        """A reader was refused by the share: unreachable until the next look says otherwise."""
        if not self.roots:
            return
        with self._lock:
            was, self._ok = self._ok, False
        if was:
            log.warning("storage: a read was refused; unreachable until it answers a look")

    def state(self) -> State:
        with self._lock:
            now = self._clock()
            stuck = any(now - since > STALE_AFTER for since in self._looks.values())
            return "ok" if self._ok and not stuck else "unreachable"

    def start(self) -> None:
        if not self.roots:
            return
        # A thread told to stop may still be alive for a moment (it ends at its next wait): it does
        # not count, or a start right after a stop left no watch at all.
        if self._thread is not None and self._thread.is_alive() and not self._stop.is_set():
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, args=(self._stop,), name="storage-watch", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.look()
            stop.wait(self.every)
