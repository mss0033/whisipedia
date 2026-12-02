"""One thread in pdfium at a time.

pdfium must never run in two threads of one process at once, not even on two documents (its own
documentation; pypdfium2 repeats it). Three things in the API process call it: the preview of a
stored PDF (:mod:`wsp_api.files`), the text of a PDF inside an archive (:mod:`wsp_api.pdftext`, on
the NAS pool's eight threads) and, when map-sheet tiles are made in-process, a page's size and its
tiles (:mod:`wsp_api.tilerender`). Each takes :data:`PDFIUM` around every stretch of pdfium calls.
Before 2026-12-02 nothing did: the preview's one thread and the archive reader's threads could meet.
"""

from __future__ import annotations

import threading

PDFIUM = threading.Lock()
