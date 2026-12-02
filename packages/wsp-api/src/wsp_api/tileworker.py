"""The tile worker process: ``python -B -m wsp_api.tileworker --fd-in R --fd-out W ...``.

Started by :class:`wsp_api.tilepool.TileProcessPool`. Everything that decodes for a map sheet's tile
happens here, outside the API process: pdfium opening a PDF from an upstream publisher and rendering
one tile of it, Pillow cutting a tile from the sheet's preview. One request at a time, in the order
they arrive: pdfium must not run in two threads, and one tile takes 3-60 ms.

What a hostile or merely huge file can do is bounded by the process, not by trust in the decoder:

* **Memory.** ``RLIMIT_AS`` (``--memory-bytes``): past it an allocation fails, the worker dies, and
  the pool starts another for the next request. The API process is not involved. (Measured on real
  sheets: 42-67 MB while rendering tiles; one whole sheet at once would be 0.6-1.6 GB, which nothing
  here asks for.)
* **Disk.** ``RLIMIT_FSIZE`` 0: the worker cannot write a byte to any file. Tiles go back over the
  pipe; the API writes its cache.
* **No core dump** (on this machine a crash dump is gigabytes on C:).

Wire format (no pickle: what comes back from a process that parsed a hostile file is data, never an
object to rebuild). A request is one JSON message ``[id, op, args]``; an answer is the bytes
``<id: 8 bytes little-endian><status: 1 byte><payload>`` with status :data:`OK` (payload: the tile's
JPEG, or JSON for ``info``), :data:`FAILED` (the file cannot give this; payload: why),
:data:`UNAVAILABLE` (the file could not be read just now) or :data:`ERROR` (anything else; payload:
the exception's name).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import resource
import signal
import struct
import sys
import threading
import time
from collections.abc import Sequence
from contextlib import suppress
from multiprocessing.connection import Connection

from wsp_api.tilerender import (
    Documents,
    RenderFailed,
    SourceUnavailable,
    TileJob,
    page_info,
    pdf_preview,
    render,
)

OK, FAILED, ERROR, UNAVAILABLE = 0, 1, 2, 3
HEADER = struct.Struct("<QB")
MAX_REQUEST = 64 * 1024  # bytes of one request: a path and a few numbers
_PR_SET_DUMPABLE = 4


def harden(memory_bytes: int) -> None:
    """The limits of the module docstring (Linux; elsewhere what the platform has)."""
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.platform.startswith("linux"):
        with suppress(OSError, AttributeError):  # no libc prctl
            ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0)
    # A write past the file size limit raises SIGXFSZ, which ends the process, unless it is ignored:
    # then the write fails with EFBIG, which is what a worker that must not write wants.
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    if memory_bytes > 0:
        resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))


def job_of(args: Sequence[object]) -> TileJob:
    """The request's arguments as a job; anything else than the eight fields is refused."""
    if len(args) != 9:
        raise RenderFailed("not a tile request")
    kind, src, ident, *numbers = args
    if kind not in ("cut", "pdf") or not isinstance(src, str) or not isinstance(ident, str):
        raise RenderFailed("not a tile request")
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in numbers):
        raise RenderFailed("not a tile request")
    level_width, level_height, left, top, width, height = (int(str(n)) for n in numbers)
    return TileJob(kind, src, level_width, level_height, left, top, width, height, ident)


def _two_strings(args: Sequence[object]) -> tuple[str, str]:
    if len(args) != 2 or not isinstance(args[0], str) or not isinstance(args[1], str):
        raise RenderFailed("not a request for a file")
    return args[0], args[1]


def end_with_parent(parent: int) -> None:
    """End this process when the API is gone. The loop below notices a closed pipe only between
    two requests; a render that never returns would otherwise outlive the API that asked for it
    (the worker is one thread, unlike the ZIM worker, whose main thread only reads its pipe)."""

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1.0)
        os._exit(0)

    threading.Thread(target=watch, name="parent-watch", daemon=True).start()


class Server:
    def __init__(self, max_open: int, test_ops: bool) -> None:
        self.docs = Documents(max_open)
        self.test_ops = test_ops
        self._ballast: list[bytearray] = []

    def run(self, op: str, args: Sequence[object]) -> bytes:
        if op == "tile":
            return render(job_of(args), self.docs)
        if op == "info":
            path, ident = _two_strings(args)
            info = page_info(path, ident, self.docs)
            return json.dumps([info.pages, info.width, info.height]).encode()
        if op == "preview":
            path, ident = _two_strings(args)
            return pdf_preview(path, ident, self.docs)
        if op == "ping":
            return str(os.getpid()).encode()
        if self.test_ops and op == "_sleep":
            time.sleep(float(str(args[0])))
            return b""
        if self.test_ops and op == "_alloc":  # hold this many bytes: the memory limit's test
            self._ballast.append(bytearray(int(str(args[0]))))
            return str(sum(len(b) for b in self._ballast)).encode()
        if self.test_ops and op == "_write":  # try to write a file: the disk limit's test
            with open(str(args[0]), "wb") as fh:
                fh.write(b"x" * 4096)
            return b"written"
        raise ValueError(f"unknown op {op!r}")

    def answer(self, raw: bytes) -> tuple[bytes, bool]:
        """The answer to one request, and whether the worker may go on after it."""
        rid = 0
        try:
            rid, op, args = json.loads(raw)
            if not isinstance(rid, int) or not isinstance(op, str) or not isinstance(args, list):
                raise ValueError("malformed request")
            return HEADER.pack(rid, OK) + self.run(op, args), True  # pyright: ignore[reportUnknownArgumentType]
        except RenderFailed as exc:
            return HEADER.pack(rid, FAILED) + str(exc)[:500].encode(), True
        except SourceUnavailable as exc:
            return HEADER.pack(rid, UNAVAILABLE) + str(exc)[:500].encode(), True
        except MemoryError:
            # Past the limit. What pdfium or Pillow left half-made is unknown: answer, then end.
            return HEADER.pack(rid, ERROR) + b"MemoryError", False
        except Exception as exc:
            return HEADER.pack(rid, ERROR) + type(exc).__name__.encode(), True


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="wsp_api.tileworker")
    p.add_argument("--fd-in", type=int, required=True)
    p.add_argument("--fd-out", type=int, required=True)
    p.add_argument("--memory-bytes", type=int, default=0)
    p.add_argument("--max-open", type=int, default=4)
    p.add_argument("--test-ops", action="store_true")
    args = p.parse_args(argv)
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C goes to the API; the pool closes us
    inbox = Connection(args.fd_in, writable=False)
    out = Connection(args.fd_out, readable=False)
    end_with_parent(os.getppid())
    harden(args.memory_bytes)
    server = Server(args.max_open, args.test_ops)
    while True:
        try:
            raw = inbox.recv_bytes(MAX_REQUEST)
        except (EOFError, OSError):
            break  # the pool closed the pipe, or the API is gone
        if not raw:
            break
        reply, go_on = server.answer(raw)
        try:
            out.send_bytes(reply)
        except (OSError, ValueError):
            break
        if not go_on:
            os._exit(3)
    os._exit(0)  # no interpreter shutdown: nothing here needs it, and pdfium's handles are the OS's


if __name__ == "__main__":
    raise SystemExit(main())
