"""Deep zoom for a stored map sheet: its tile pyramid as routes (:mod:`wsp_api.tiles`).

* ``GET /v1/files/{doc_id}/tiles.json``: the pyramid (size, tile size, levels).
* ``GET /v1/files/{doc_id}/tiles/{z}/{x}/{y}.jpg``: one tile.

Only a map sheet has tiles: a one-page PDF of a maps source that carries almost no text
(:func:`wsp_api.originals.is_map_sheet`); a 3,000-page Coast Pilot in the same source has none.

What a request costs, in order, each step refusing before the next is paid for:

1. ``z``, ``x`` and ``y`` are plain decimal numbers of one or two digits (a pattern: 422 otherwise).
2. The sheet is looked up by document id, never by a path a client sent: the document's own stored
   file inside its generation (``locate`` of :mod:`wsp_api.files`). What was found is remembered for
   :data:`SHEET_TTL` seconds, "this document has no tiles" included, so a pan across a sheet reads the
   NAS once and a wrong address is answered from memory.
3. The tile must exist in the sheet's pyramid (404 otherwise), which is known from the page's size:
   remembered per file, since opening a PDF reads all of it.
4. A browser that holds the tile gets 304 from its ``ETag`` (the file's identity and the tile's
   address) with nothing read. A tile made before is read from the local cache
   (:mod:`wsp_api.tilecache`: bounded, the least recently used sheet out first).
5. Only then is a tile made, one at a time with a short queue behind: in a worker process with a
   memory limit when the server runs (:class:`wsp_api.tilepool.TileProcessPool`), on a thread of
   this process otherwise (:class:`InProcessRenderer`: tests, the CLI). Beyond the queue a request is
   refused with 503, never made to wait in a request thread. A level no larger than the cached
   preview is cut from it; a level above is rendered from the PDF, the one tile and nothing more.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Protocol
from urllib.parse import quote, unquote

from fastapi import APIRouter, Request, Response
from fastapi import Path as PathParam

from wsp_api import sites
from wsp_api.errors import ApiError, errors, storage_unavailable
from wsp_api.offload import Offload
from wsp_api.originals import FILES_PREFIX, is_map_sheet
from wsp_api.schemas import DocKind, TilePyramid
from wsp_api.tilecache import DerivedCache
from wsp_api.tilepool import TileProcessPool
from wsp_api.tilerender import (
    MAX_SOURCE_BYTES,
    Documents,
    PageInfo,
    RenderFailed,
    SourceUnavailable,
    TileJob,
    page_info,
    pdf_preview,
    preview_size,
    render,
)
from wsp_api.tiles import TILE, NoPyramid, Pyramid
from wsp_api.views import Library, parse_doc
from wsp_core.ids import DocId
from wsp_core.model import DocRecord

SHEET_TTL = 60.0  # seconds a looked-up sheet is trusted before its file is looked at again
SHEETS_KEPT = 256
INFOS_KEPT = 1024  # page sizes remembered, by file identity
RENDER_QUEUE = 16  # tiles waiting for the one worker; a viewport is a dozen, a browser sends six at once
RENDER_TIMEOUT = 20.0
# Opening a sheet reads all of it from the NAS (0.5-1.2 s for 14-36 MB, measured); the largest file
# taken (MAX_SOURCE_BYTES) on a slow day needs longer than a tile may. A preview is an open and a
# second or two of drawing: the same limit.
INFO_TIMEOUT = 60.0
CACHE_QUEUE = 64  # cache reads and writes waiting for the two threads that do them
CACHE_TIMEOUT = 10.0
TILE_CACHE_CONTROL = "private, max-age=604800"
TILES_VERSION = 1  # part of every ETag: raise it when the same address would give other pixels

DocIdSegment = Annotated[
    str, PathParam(description="`wsp:<source_id>/<native_id>`, percent-encoded as one segment.")
]
Level = Annotated[str, PathParam(pattern=r"^[0-9]$", description="Level: 0 is the whole sheet in one tile.")]
Index = Annotated[str, PathParam(pattern=r"^(0|[1-9][0-9]?)$", description="Tile column or row.")]


_monotonic = time.monotonic  # the clock what is remembered goes by (a test moves it)


def file_key(path: Path, st: os.stat_result) -> str:
    """The identity of a stored file for what is derived from it (its preview, its tiles): another
    file at the same path, or the same file changed, has another key."""
    return hashlib.sha256(f"{path}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:32]


def preview_long_side(info: PageInfo) -> int:
    """The long side of the preview the files route makes of this page (``_pdf_first_page``)."""
    return max(preview_size(info.width, info.height))


@dataclass(frozen=True, slots=True)
class Sheet:
    src: Path
    key: str
    pyramid: Pyramid
    cut: int  # levels below this number are cut from the preview; the others rendered from the PDF


class Renderer(Protocol):
    async def info(self, path: Path, ident: str) -> PageInfo: ...
    async def preview(self, path: Path, ident: str) -> bytes: ...
    async def tile(self, job: TileJob) -> bytes: ...
    def close(self) -> None: ...


class InProcessRenderer:
    """Tiles made in this process, one at a time on a thread of their own, a short queue behind it."""

    def __init__(self) -> None:
        self._pool = Offload(workers=1, queue=RENDER_QUEUE, timeout=RENDER_TIMEOUT, name="tile")
        self._docs = Documents(max_open=2)

    async def info(self, path: Path, ident: str) -> PageInfo:
        return await self._pool.run(lambda: page_info(str(path), ident, self._docs), timeout=INFO_TIMEOUT)

    async def preview(self, path: Path, ident: str) -> bytes:
        return await self._pool.run(lambda: pdf_preview(str(path), ident, self._docs), timeout=INFO_TIMEOUT)

    async def tile(self, job: TileJob) -> bytes:
        return await self._pool.run(lambda: render(job, self._docs))

    def close(self) -> None:
        self._pool.close()  # the open sheets go with the process: a render may still hold one


def make_renderer(lib: Library) -> Renderer:
    """What decodes a stored PDF for its preview and tiles: a worker process with a memory limit
    when the server runs, this process otherwise. It stops with the application."""
    renderer: Renderer
    if lib.settings.tile_workers > 0:
        renderer = TileProcessPool(
            queue=RENDER_QUEUE,
            timeout=RENDER_TIMEOUT,
            open_timeout=INFO_TIMEOUT,
            memory_bytes=lib.settings.tile_memory_bytes,
        )
    else:
        renderer = InProcessRenderer()
    lib.closers.append(renderer.close)
    return renderer


def no_tiles(why: str) -> ApiError:
    return ApiError(404, "no_tiles", why)


class Sheets:
    """Which documents are map sheets, and their pyramids, remembered (see the module docstring)."""

    def __init__(
        self,
        lib: Library,
        locate: Callable[[str], tuple[DocRecord, Path]],
        renderer: Renderer,
    ) -> None:
        self._lib = lib
        self._locate = locate
        self._renderer = renderer
        self._clock = lambda: _monotonic()
        # "No tiles" is remembered as its words, and raised as a new error each time: an exception
        # kept and raised again grows a traceback that holds every request it was raised in.
        self._recent: OrderedDict[DocId, tuple[float, Sheet | str]] = OrderedDict()
        self._infos: OrderedDict[str, PageInfo] = OrderedDict()  # what was read, never a failure
        self._loading: dict[DocId, asyncio.Task[Sheet]] = {}

    async def get(self, segment: str) -> Sheet:
        did = parse_doc(unquote(segment))
        hit = self._recent.get(did)
        if hit is not None and self._clock() < hit[0]:
            self._recent.move_to_end(did)
            if isinstance(hit[1], str):
                raise no_tiles(hit[1])
            return hit[1]
        task = self._loading.get(did)
        if task is None:  # six tiles of a sheet nobody has opened yet arrive together: one look
            task = asyncio.ensure_future(self._load(did, segment))
            self._loading[did] = task
            task.add_done_callback(lambda t: self._loaded(did, t))
        return await asyncio.shield(task)  # a reader who left does not cancel the others' look

    def _loaded(self, did: DocId, task: asyncio.Task[Sheet]) -> None:
        self._loading.pop(did, None)
        if not task.cancelled():
            task.exception()  # looked at here: every reader who asked may have left

    def _find(self, segment: str) -> tuple[Path, str]:
        doc, path = self._locate(segment)
        spec = self._lib.s.source(doc.source_id)
        kind = DocKind.OTHER if spec is None else sites.kind_of(spec)
        if not is_map_sheet(doc, kind):
            raise no_tiles("only a map sheet has tiles")
        st = path.stat()
        if st.st_size > MAX_SOURCE_BYTES:
            raise no_tiles("the file is too large to be tiled")
        return path, file_key(path, st)

    async def _info(self, path: Path, key: str) -> PageInfo:
        known = self._infos.get(key)
        if known is not None:
            self._infos.move_to_end(key)
            return known
        try:
            known = await self._renderer.info(path, key)
        except RenderFailed as exc:
            # Remembered for SHEET_TTL by the caller, not here for good: a read that failed on the
            # share and a file that is no PDF come back from pdfium looking alike.
            raise no_tiles(f"the file cannot be tiled: {exc}") from None
        except SourceUnavailable:
            raise storage_unavailable() from None
        self._infos[key] = known
        while len(self._infos) > INFOS_KEPT:
            self._infos.popitem(last=False)
        return known

    async def _load(self, did: DocId, segment: str) -> Sheet:
        try:
            path, key = await self._lib.nas.run(lambda: self._find(segment))
            info = await self._info(path, key)
            if info.pages != 1:
                raise no_tiles("only a one-page map sheet has tiles")
            try:
                full = Pyramid.for_page(info.width, info.height)
            except NoPyramid as exc:
                raise no_tiles(str(exc)) from None
            cut = full.cut_levels(preview_long_side(info))
            found: Sheet | str = Sheet(path, key, full, cut)
        except ApiError as exc:
            # Only "this file has no tiles" is worth remembering (for a minute). Busy is not, and
            # neither is "no such file": while the share is away that is answered 503 (wsp_api.errors).
            if exc.code != "no_tiles":
                raise
            found = exc.message
        self._recent[did] = (self._clock() + SHEET_TTL, found)
        self._recent.move_to_end(did)
        while len(self._recent) > SHEETS_KEPT:
            self._recent.popitem(last=False)
        if isinstance(found, str):
            raise no_tiles(found)
        return found


def _matches(request: Request, etag: str) -> bool:
    asked = request.headers.get("if-none-match")
    if asked is None:
        return False
    tags = [t.strip().removeprefix("W/") for t in asked.split(",")]
    return "*" in tags or etag in tags


def add_tile_routes(
    r: APIRouter,
    lib: Library,
    locate: Callable[[str], tuple[DocRecord, Path]],
    preview_of: Callable[[Path, str], Awaitable[Path]],
    renderer: Renderer,
    cache: DerivedCache,
) -> None:
    sheets = Sheets(lib, locate, renderer)
    # Reading and writing the cache is local disk, a tile at a time, on two threads of its own:
    # never a request thread, never the event loop.
    cache_io = Offload(workers=2, queue=CACHE_QUEUE, timeout=CACHE_TIMEOUT, name="tile-cache")

    async def kept(key: str, z: int, x: int, y: int) -> bytes | None:
        try:
            return await cache_io.run(lambda: cache.read_tile(key, z, x, y))
        except ApiError:  # the cache is busy: the tile is made instead, behind the renderer's own queue
            return None

    async def keep(key: str, z: int, x: int, y: int, body: bytes) -> None:
        # A tile that is not kept is made again next time: nobody's error.
        with contextlib.suppress(ApiError):
            await cache_io.run(lambda: cache.write_tile(key, z, x, y, body))

    @r.get(
        "/files/{doc_id}/tiles.json",
        tags=["documents"],
        response_model=TilePyramid,
        responses=errors(400, 404, 503),
    )
    async def tile_pyramid(doc_id: DocIdSegment, response: Response) -> TilePyramid:
        """The tile pyramid of a stored map sheet (a one-page PDF of a maps source): level
        ``levels - 1`` is ``width`` by ``height`` pixels, each level below half of it, level 0 one
        tile. 404 ``no_tiles`` for any other file."""
        sheet = await sheets.get(doc_id)
        p = sheet.pyramid
        response.headers["Cache-Control"] = "private, max-age=86400"
        base = f"{FILES_PREFIX}{quote(parse_doc(unquote(doc_id)), safe='')}/tiles"
        return TilePyramid(
            width=p.width,
            height=p.height,
            tile_size=TILE,
            levels=p.levels,
            dpi=round(p.scale * 72.0, 2),
            # The file's identity rides along (the route does not read it): were the stored file
            # ever replaced, its tiles have other addresses, and a browser's week-old copies of the
            # old ones are not mixed into the new sheet.
            url_template=base + "/{z}/{x}/{y}.jpg?v=" + sheet.key[:12],
        )

    @r.get(
        "/files/{doc_id}/tiles/{z}/{x}/{y}.jpg",
        tags=["documents"],
        response_class=Response,
        responses={
            200: {"content": {"image/jpeg": {}}, "description": "The tile."},
            304: {"description": "The browser's copy (`If-None-Match`) is current."},
            **errors(400, 404, 422, 503),
        },
    )
    async def tile(doc_id: DocIdSegment, z: Level, x: Index, y: Index, request: Request) -> Response:
        """One tile of a map sheet's pyramid: a JPEG of at most 512 by 512 pixels (the last column and
        row are narrower). 404 ``no_tile`` outside the pyramid; 503 with ``Retry-After`` when too
        many tiles are waiting to be made."""
        sheet = await sheets.get(doc_id)
        level = int(z)
        box = sheet.pyramid.box(level, int(x), int(y))
        if box is None:
            raise ApiError(404, "no_tile", "the sheet has no such tile")
        etag = f'"{sheet.key}-{TILES_VERSION}-{z}-{x}-{y}"'
        headers = {"Cache-Control": TILE_CACHE_CONTROL, "ETag": etag}
        if _matches(request, etag):
            return Response(status_code=304, headers=headers)
        column, row = int(x), int(y)
        held = await kept(sheet.key, level, column, row)
        if held is not None:
            return Response(held, media_type="image/jpeg", headers=headers)
        width, height = sheet.pyramid.size(level)
        place = (width, height, box.left, box.top, box.width, box.height)
        if level < sheet.cut:
            job = TileJob("cut", str(await preview_of(sheet.src, sheet.key)), *place)
        else:
            job = TileJob("pdf", str(sheet.src), *place, ident=sheet.key)
        try:
            body = await renderer.tile(job)
        except RenderFailed as exc:
            raise ApiError(404, "no_tile", f"the tile could not be made: {exc}") from exc
        except SourceUnavailable:
            raise storage_unavailable() from None
        await keep(sheet.key, level, column, row, body)
        return Response(body, media_type="image/jpeg", headers=headers)
