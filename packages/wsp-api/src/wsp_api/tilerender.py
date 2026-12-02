"""Making one tile of a map sheet (:mod:`wsp_api.tiles`): the only code that decodes for a tile.

Every function here makes at most one tile: a bitmap of at most ``TILE * TILE`` pixels, checked by
:func:`checked` before anything is decoded. None renders a whole sheet.

* :func:`cut_tile`: a tile of a level no larger than the sheet's cached preview, cut from that JPEG
  with Pillow. The preview is at most ``PREVIEW_SIZE`` pixels a side (refused otherwise before it is
  decoded), so a cut holds about 25 MB for a moment.
* :func:`page_info`: how many pages a PDF has and the size of its first, in points. pdfium reads the
  whole file to open it (measured 2026-12-02: 13.6 MB read for a 10.9 MB sheet, nothing after), so the
  caller remembers the answer.

pdfium runs in one thread at a time: whatever calls it here takes :data:`wsp_api.pdfiumlock.PDFIUM`.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Literal

from wsp_api.originals import PREVIEW_SIZE
from wsp_api.pdfiumlock import PDFIUM
from wsp_api.tiles import TILE

JPEG_QUALITY = 85


class RenderFailed(ValueError):  # noqa: N818 - reads as what it says at the raise
    """The file cannot give this tile (unreadable, not what it should be, a job out of bounds)."""


class SourceUnavailable(Exception):  # noqa: N818 - reads as what it says at the raise
    """The file could not be read just now (the share is away, the file is gone): try again. Not a
    fact about the file, so nothing remembers it."""


@dataclass(frozen=True, slots=True)
class TileJob:
    """One tile to make: the rectangle ``left, top, width, height`` of a level ``level_width`` by
    ``level_height`` pixels, from ``src`` (``cut``: the sheet's preview JPEG)."""

    kind: Literal["cut"]
    src: str
    level_width: int
    level_height: int
    left: int
    top: int
    width: int
    height: int


def checked(job: TileJob) -> TileJob:
    """``job``, or :class:`RenderFailed` when it is not one tile inside its level. Whatever built the
    job has checked already; this is the last look before memory is taken."""
    inside = (
        0 < job.width <= TILE
        and 0 < job.height <= TILE
        and 0 <= job.left <= job.level_width - job.width
        and 0 <= job.top <= job.level_height - job.height
    )
    if not inside:
        raise RenderFailed("not a tile of its level")
    return job


def render(job: TileJob) -> bytes:
    """The tile as JPEG bytes."""
    checked(job)
    if job.kind == "cut":
        return cut_tile(job)
    raise RenderFailed(f"unknown kind of tile: {job.kind}")


def cut_tile(job: TileJob) -> bytes:
    from PIL import Image  # imported on use, as the preview route does

    checked(job)
    level = (job.level_width, job.level_height)
    if max(level) > PREVIEW_SIZE:
        raise RenderFailed("a level larger than the preview is not cut from it")
    try:
        with Image.open(job.src, formats=("JPEG",)) as img:
            if max(img.size) > PREVIEW_SIZE:  # the header only: nothing is decoded yet
                raise RenderFailed("not a preview: too large")
            img.draft("RGB", level)  # decode at the smallest scale that is still at least the level
            whole = img.convert("RGB")
        if whole.size != level:
            # The whole level, then the tile: tiles resized one by one would not meet at their edges.
            whole = whole.resize(level, Image.Resampling.LANCZOS)
        tile = whole.crop((job.left, job.top, job.left + job.width, job.top + job.height))
        out = io.BytesIO()
        tile.save(out, "JPEG", quality=JPEG_QUALITY)
        return out.getvalue()
    except FileNotFoundError as exc:  # the cached preview was cleared away meanwhile: ask again
        raise SourceUnavailable("the preview is gone") from exc
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        if isinstance(exc, RenderFailed):
            raise
        raise RenderFailed(f"the preview could not be read: {type(exc).__name__}") from exc


@dataclass(frozen=True, slots=True)
class PageInfo:
    pages: int
    width: float  # the first page, in points, as it is shown (its rotation applied)
    height: float


def page_info(path: str) -> PageInfo:
    """Opens the PDF (pdfium reads all of it) and its first page; renders nothing."""
    import pypdfium2 as pdfium

    with PDFIUM:
        try:
            pdf = pdfium.PdfDocument(path)
        except OSError as exc:  # no such file, the share away
            raise SourceUnavailable(type(exc).__name__) from exc
        except pdfium.PdfiumError as exc:
            # pdfium says "file access error" for a read that failed and "data format error" for a
            # file that is not a PDF; its wording is not a contract, so neither is taken as final:
            # the caller remembers this answer for a minute, not for good.
            raise RenderFailed(f"unreadable PDF: {exc}") from exc
        try:
            pages = len(pdf)
            if pages < 1:
                raise RenderFailed("the PDF has no pages")
            page = pdf[0]
            try:
                width, height = page.get_size()
            finally:
                page.close()
            return PageInfo(pages, float(width), float(height))
        except pdfium.PdfiumError as exc:
            raise RenderFailed(f"unreadable PDF: {exc}") from exc
        finally:
            pdf.close()
