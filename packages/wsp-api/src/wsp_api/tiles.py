"""The tile pyramid of a large map sheet: the arithmetic, and nothing that reads a file.

A USGS map sheet is one PDF page of 16-41 inches a side, scanned at 520-750 dpi. Shown as one
2000 pixel picture its small print cannot be read; rendered whole at full detail it would be a
bitmap of hundreds of megabytes. So the sheet is served as a pyramid of :data:`TILE` pixel squares:

* level ``levels - 1`` (the top) is the page at :attr:`Pyramid.scale` pixels a point, a power of two
  up to :data:`MAX_SCALE` (8: 576 dpi, the scan's own detail) that keeps the level within
  :data:`MAX_SIDE` pixels a side;
* each level below is half the one above, rounded up, down to the first level that fits one tile.

Levels no larger than the sheet's cached preview (``/v1/files/{id}/preview``, 2000 pixels on the long
side) are cut from that picture, and only the levels above it are rendered from the PDF, one tile at
a time (:mod:`wsp_api.tilerender`). Measured on real sheets (2026-11-14 review, 2026-12-02): a tile
from the PDF takes 3-60 ms and 70 MB at any level above the preview, while one render of a whole
sheet takes 0.6-1.6 GB. Nothing here ever asks for more than one tile.
"""

from __future__ import annotations

from dataclasses import dataclass

TILE = 512  # pixels a side; a tile is the largest bitmap a request can make (TILE * TILE pixels)
MAX_SCALE = 8  # pixels a point at the top level (576 dpi)
MAX_SIDE = 30_000  # pixels a side at the top level: a page that needs more at 1 px/pt has no tiles
# A page smaller than an inch a side is not a map sheet. (And from 72 points up the smallest level is
# never larger than the preview it is cut from, which is the page at 4 px/pt at most.)
MIN_POINTS = 72.0
# MAX_SIDE and TILE bound every pyramid: at most 7 levels (512 << 6 covers 30,000) and 59 columns or
# rows. The tile route's patterns for z, x and y (one digit; one or two) are cut to those.


class NoPyramid(ValueError):  # noqa: N818 - reads as what it says at the raise
    """The page cannot be tiled (its size is not a map sheet's)."""


@dataclass(frozen=True, slots=True)
class Box:
    """One tile's rectangle in its level, in pixels."""

    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class Pyramid:
    width: int  # the top level, pixels
    height: int
    scale: float  # pixels a point at the top level
    levels: int  # level numbers are 0 (one tile) to levels - 1 (the top)

    @classmethod
    def for_page(cls, width_pt: float, height_pt: float) -> Pyramid:
        """The pyramid of a page ``width_pt`` by ``height_pt`` points."""
        # NaN fails every comparison: test for "is a usable size", not for "is too small".
        if not (MIN_POINTS <= width_pt <= MAX_SIDE and MIN_POINTS <= height_pt <= MAX_SIDE):
            raise NoPyramid(f"a page of {width_pt:.0f} by {height_pt:.0f} points is not a map sheet")
        scale = MAX_SCALE
        # NaN and infinity never get here; the loop ends at 1.
        while scale > 1 and max(width_pt, height_pt) * scale > MAX_SIDE:
            scale //= 2
        return cls.of_size(round(width_pt * scale), round(height_pt * scale), scale)

    @classmethod
    def of_size(cls, width: int, height: int, scale: float = 1.0) -> Pyramid:
        if not (1 <= width <= MAX_SIDE and 1 <= height <= MAX_SIDE):
            raise NoPyramid(f"{width} by {height} pixels cannot be tiled")
        levels = 1
        while max(width, height) > TILE << (levels - 1):
            levels += 1
        return cls(width, height, scale, levels)

    def size(self, z: int) -> tuple[int, int]:
        """Pixels of level ``z`` (which must be one of this pyramid's)."""
        if not 0 <= z < self.levels:
            raise IndexError(z)
        shift = self.levels - 1 - z
        return -(-self.width >> shift), -(-self.height >> shift)  # halved `shift` times, rounded up

    def box(self, z: int, x: int, y: int) -> Box | None:
        """Tile ``x``, ``y`` of level ``z``, or ``None`` when the pyramid has no such tile. The last
        column and row are as narrow as the level leaves them."""
        if not 0 <= z < self.levels or x < 0 or y < 0:
            return None
        w, h = self.size(z)
        left, top = x * TILE, y * TILE
        if left >= w or top >= h:
            return None
        return Box(left, top, min(TILE, w - left), min(TILE, h - top))

    def cut_levels(self, long_side: int) -> int:
        """How many levels (from level 0 up) are no larger than a picture ``long_side`` pixels on its
        long side: those are cut from it. At least one: the smallest level is always cut."""
        n = 1
        while n < self.levels and max(self.size(n)) <= long_side:
            n += 1
        return n

    def truncated(self, levels: int) -> Pyramid:
        """This pyramid's lowest ``levels`` levels as a pyramid of their own."""
        levels = max(1, min(levels, self.levels))
        if levels == self.levels:
            return self
        w, h = self.size(levels - 1)
        return Pyramid(w, h, self.scale / (1 << (self.levels - levels)), levels)
