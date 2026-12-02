"""Making one tile of a map sheet (:mod:`wsp_api.tiles`): the only code that decodes for a tile.

Every function here makes at most one tile: a bitmap of at most ``TILE * TILE`` pixels, checked by
:func:`checked` before anything is decoded. None renders a whole sheet.

* :func:`cut_tile`: a tile of a level no larger than the sheet's cached preview, cut from that JPEG
  with Pillow. The preview is at most ``PREVIEW_SIZE`` pixels a side (refused otherwise before it is
  decoded), so a cut holds about 25 MB for a moment.
* :func:`pdf_tile`: a tile of a level above the preview, rendered by pdfium straight into a bitmap
  of the tile's own size (``FPDF_RenderPageBitmap`` with the page shifted so the tile's corner is the
  bitmap's): exact to the pixel, and only the scan's embedded images the tile touches are decoded.
  The page is closed after every tile: kept open, pdfium keeps each image it decoded (twelve tiles
  across a sheet: 743 MB; with the page closed each time: 42-67 MB, measured on real sheets).
* :func:`page_info`: how many pages a PDF has and the size of its first, in points. pdfium reads the
  whole file to open it (measured 2026-12-02: 13.6 MB read for a 10.9 MB sheet, nothing after), so the
  caller remembers the answer, and :class:`Documents` keeps the last few sheets open.

pdfium runs in one thread at a time: whatever calls it here takes :data:`wsp_api.pdfiumlock.PDFIUM`.
"""

from __future__ import annotations

import io
import os
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from wsp_api.pdfiumlock import PDFIUM
from wsp_api.tiles import MAX_SIDE, PREVIEW_SIZE, TILE

if TYPE_CHECKING:
    import pypdfium2 as pdfium
    from PIL import Image

JPEG_QUALITY = 85
MAX_SOURCE_BYTES = 256 * 1024 * 1024  # a PDF larger than this is not opened for tiles (sheets: 5-100 MB)
# pdfium holds an open document's whole file in memory, so the open sheets are bounded by their
# files' sizes as well as by their number.
MAX_OPEN_BYTES = 384 * 1024 * 1024


class RenderFailed(ValueError):  # noqa: N818 - reads as what it says at the raise
    """The file cannot give this tile (unreadable, not what it should be, a job out of bounds)."""


class SourceUnavailable(Exception):  # noqa: N818 - reads as what it says at the raise
    """The file could not be read just now (the share is away, the file is gone): try again. Not a
    fact about the file, so nothing remembers it."""


@dataclass(frozen=True, slots=True)
class TileJob:
    """One tile to make: the rectangle ``left, top, width, height`` of a level ``level_width`` by
    ``level_height`` pixels, from ``src`` (``cut``: the sheet's preview JPEG; ``pdf``: the sheet's
    PDF, whose identity ``ident`` tells a replaced file from the one that is open)."""

    kind: Literal["cut", "pdf"]
    src: str
    level_width: int
    level_height: int
    left: int
    top: int
    width: int
    height: int
    ident: str = ""


def checked(job: TileJob) -> TileJob:
    """``job``, or :class:`RenderFailed` when it is not one tile inside its level. Whatever built the
    job has checked already; this is the last look before memory is taken."""
    inside = (
        max(job.level_width, job.level_height) <= MAX_SIDE
        and 0 < job.width <= TILE
        and 0 < job.height <= TILE
        and 0 <= job.left <= job.level_width - job.width
        and 0 <= job.top <= job.level_height - job.height
    )
    if not inside:
        raise RenderFailed("not a tile of its level")
    return job


def render(job: TileJob, docs: Documents) -> bytes:
    """The tile as JPEG bytes. ``docs``: the caller's open sheets."""
    checked(job)
    if job.kind == "cut":
        return cut_tile(job)
    if job.kind == "pdf":
        return pdf_tile(job, docs)
    raise RenderFailed(f"unknown kind of tile: {job.kind}")


@dataclass(frozen=True, slots=True)
class PageInfo:
    pages: int
    width: float  # the first page, in points, as it is shown (its rotation applied)
    height: float


class Documents:
    """The last few sheets opened, so a pan across one does not read its file from the NAS for every
    tile, and the tile that follows a look at the page's size does not read it a second time. Only
    one-page files are kept. Used only with :data:`PDFIUM` held."""

    def __init__(self, max_open: int = 4, max_bytes: int = MAX_OPEN_BYTES) -> None:
        self._max_open = max(1, max_open)
        self._max_bytes = max_bytes
        self._open: OrderedDict[tuple[str, str], tuple[pdfium.PdfDocument, int]] = OrderedDict()

    def _opened(self, path: str, ident: str) -> tuple[pdfium.PdfDocument, int, bool]:
        """The document, its page count, and whether it is kept here (else the caller closes it)."""
        import pypdfium2 as pdfium

        key = (path, ident)
        held = self._open.get(key)
        if held is not None:
            self._open.move_to_end(key)
            return held[0], 1, True
        try:
            size = os.path.getsize(path)
            if size > MAX_SOURCE_BYTES:
                raise RenderFailed("the file is too large to be opened here")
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
        except BaseException:
            pdf.close()
            raise
        if pages != 1:
            return pdf, pages, False
        self._open[key] = (pdf, size)
        while len(self._open) > 1 and (
            len(self._open) > self._max_open or sum(n for _, n in self._open.values()) > self._max_bytes
        ):
            _, (old, _) = self._open.popitem(last=False)
            old.close()
        return pdf, 1, True

    def get(self, path: str, ident: str) -> pdfium.PdfDocument:
        """The one-page sheet at ``path``, open."""
        pdf, pages, kept = self._opened(path, ident)
        if not kept:
            pdf.close()
            raise RenderFailed(f"not a one-page sheet: {pages} pages")
        return pdf

    def info(self, path: str, ident: str) -> PageInfo:
        """How many pages the PDF has and the size of its first. Renders nothing; a one-page file
        stays open for the tiles that follow."""
        import pypdfium2 as pdfium

        pdf, pages, kept = self._opened(path, ident)
        try:
            page = pdf[0]
            try:
                width, height = page.get_size()
            finally:
                page.close()
            return PageInfo(pages, float(width), float(height))
        except pdfium.PdfiumError as exc:
            if kept:
                self.drop(path, ident)
            raise RenderFailed(f"unreadable PDF: {exc}") from exc
        finally:
            if not kept:
                pdf.close()

    def first_page(self, path: str, ident: str) -> tuple[pdfium.PdfDocument, bool]:
        """Any PDF, for its first page's preview: the document and whether it is kept here."""
        pdf, _pages, kept = self._opened(path, ident)
        return pdf, kept

    def drop(self, path: str, ident: str) -> None:
        held = self._open.pop((path, ident), None)
        if held is not None:
            held[0].close()

    def close(self) -> None:
        while self._open:
            _, (pdf, _) = self._open.popitem()
            pdf.close()

    def __len__(self) -> int:
        return len(self._open)


def page_info(path: str, ident: str, docs: Documents) -> PageInfo:
    with PDFIUM:
        return docs.info(path, ident)


def _draw(
    page: pdfium.PdfPage, size: tuple[int, int], shift: tuple[int, int], whole: tuple[int, int]
) -> Image.Image:
    """The rectangle ``size`` at ``shift`` of the page drawn ``whole`` pixels large, as a picture.
    The bitmap is the rectangle's, never the page's: this is the one place a bitmap is made, and it
    refuses one larger than a tile."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    width, height = size
    if not (width > 0 and height > 0 and width * height <= TILE * TILE and max(whole) <= MAX_SIDE):
        raise RenderFailed("a bitmap larger than a tile")
    bitmap = pdfium.PdfBitmap.new_native(width, height, pdfium_c.FPDFBitmap_BGRx)  # pyright: ignore[reportUnknownMemberType]
    try:
        bitmap.fill_rect((255, 255, 255, 255), 0, 0, width, height)  # pyright: ignore[reportUnknownMemberType]
        pdfium_c.FPDF_RenderPageBitmap(
            bitmap, page, -shift[0], -shift[1], whole[0], whole[1], 0, pdfium_c.FPDF_ANNOT
        )
        drawn = cast("Image.Image", bitmap.to_pil())  # pyright: ignore[reportUnknownMemberType]
        return drawn.convert("RGB")
    finally:
        bitmap.close()  # pyright: ignore[reportUnknownMemberType]


def preview_size(width_pt: float, height_pt: float) -> tuple[int, int]:
    """Pixels of the preview of a page: :data:`PREVIEW_SIZE` on its long side, 4 px/pt at most."""
    scale = min(PREVIEW_SIZE / max(width_pt, height_pt, 1.0), 4.0)
    return max(1, min(PREVIEW_SIZE, round(width_pt * scale))), max(
        1, min(PREVIEW_SIZE, round(height_pt * scale))
    )


def pdf_preview(path: str, ident: str, docs: Documents) -> bytes:
    """The preview JPEG of a PDF's first page, drawn in bands of at most a tile's pixels with the
    page closed between bands. One render of the whole page is 0.5-1.6 GB on a real sheet (pdfium
    keeps every embedded image it decoded while the page is open); in bands the same picture is
    120-180 MB, measured 2026-12-02, in about the same time."""
    import pypdfium2 as pdfium
    from PIL import Image

    with PDFIUM:
        pdf, kept = docs.first_page(path, ident)
        try:
            page = pdf[0]
            try:
                width_pt, height_pt = page.get_size()
            finally:
                page.close()
            if not (0 < width_pt <= MAX_SIDE and 0 < height_pt <= MAX_SIDE):  # NaN fails this too
                raise RenderFailed("the page has no usable size")
            whole = preview_size(width_pt, height_pt)
            picture = Image.new("RGB", whole, (255, 255, 255))
            band = max(1, (TILE * TILE) // whole[0])
            for top in range(0, whole[1], band):
                page = pdf[0]
                try:
                    height = min(band, whole[1] - top)
                    picture.paste(_draw(page, (whole[0], height), (0, top), whole), (0, top))
                finally:
                    page.close()  # with it go the images pdfium decoded for this band
        except pdfium.PdfiumError as exc:
            if kept:
                docs.drop(path, ident)
            raise RenderFailed(f"unreadable PDF: {exc}") from exc
        finally:
            if not kept:
                pdf.close()
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue()


def pdf_tile(job: TileJob, docs: Documents) -> bytes:
    import pypdfium2 as pdfium

    checked(job)
    with PDFIUM:
        pdf = docs.get(job.src, job.ident)
        try:
            page = pdf[0]
            try:
                tile = _draw(
                    page, (job.width, job.height), (job.left, job.top), (job.level_width, job.level_height)
                )
            finally:
                page.close()  # with it go the images pdfium decoded for this tile
        except pdfium.PdfiumError as exc:
            docs.drop(job.src, job.ident)
            raise RenderFailed(f"unreadable PDF: {exc}") from exc
    out = io.BytesIO()
    tile.save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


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
