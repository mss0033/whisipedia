"""Routes for a document's stored original (see :mod:`wsp_api.originals`)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import os
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict
from collections.abc import AsyncIterator
from pathlib import Path
from typing import IO, TYPE_CHECKING, Annotated, Any
from urllib.parse import quote, unquote

import anyio
from fastapi import APIRouter, Query, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, StreamingResponse
from starlette.types import Receive, Scope, Send

from wsp_api import archive
from wsp_api.errors import ApiError, error_response, errors, storage_unavailable
from wsp_api.offload import RETRY_AFTER, Offload
from wsp_api.originals import (
    ARCHIVES,
    INLINE,
    MEDIA_TYPES,
    PREVIEWABLE,
    display_name,
    stored_file,
)
from wsp_api.schemas import ArchiveListing, ArchiveView
from wsp_api.tilecache import DerivedCache
from wsp_api.tilerender import RenderFailed, SourceUnavailable
from wsp_api.tileroutes import TILES_VERSION, add_tile_routes, file_key, make_renderer
from wsp_api.tiles import PREVIEW_SIZE
from wsp_api.views import Library, parse_doc
from wsp_core.model import DocRecord

if TYPE_CHECKING:
    pass

DocIdSegment = Annotated[
    str, PathParam(description="`wsp:<source_id>/<native_id>`, percent-encoded as one segment.")
]


MAX_TRANSFERS = 8  # concurrent originals: a stalled NAS read holds a thread of Starlette's shared pool
# How long a transfer waits for a slot before the 503. Waiting holds no thread (an asyncio semaphore).
# A browser's PDF viewer asks for several ranges of one file at once: refused at once, the reader's
# own Download or the viewer's next range got "busy" (2026-10-18 audit, 7 of the first 46 pages). A
# browser waits minutes for a download to start; 30 s was too short while big ingests held the NAS
# (an OpenStax page's Download, 2026-10-21 audit).
TRANSFER_WAIT = 120.0
MEMBER_CHUNK = 1024 * 1024  # an archive member is inflated and sent this much at a time
PREVIEW_FAILED_TTL = 60.0  # seconds a preview that could not be made is not tried again
PREVIEW_FAILED_KEPT = 256
LISTING_TIMEOUT = 60.0  # a 200,000-member directory is ~20 MB read from the NAS

MemberPath = Annotated[str, Query(min_length=1, max_length=4096, description="The member's `path`.")]

log = logging.getLogger(__name__)


async def _take_slot(slots: asyncio.Semaphore, scope: Scope, receive: Receive, send: Send) -> bool:
    """Wait up to :data:`TRANSFER_WAIT` for a transfer slot; without one, answer 503 and say so."""
    try:
        await asyncio.wait_for(slots.acquire(), TRANSFER_WAIT)
    except TimeoutError:
        busy = error_response(
            503, "busy", "too many files are being sent; try again shortly", retry_after=RETRY_AFTER
        )
        await busy(scope, receive, send)
        return False
    return True


class _BoundedFile(FileResponse):
    """A :class:`FileResponse` that takes a transfer slot for as long as it streams, or answers 503."""

    def __init__(self, slots: asyncio.Semaphore, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._slots = slots

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not await _take_slot(self._slots, scope, receive, send):
            return
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._slots.release()


def _close_member(zf: zipfile.ZipFile, fh: IO[bytes]) -> None:
    try:
        fh.close()
    finally:
        zf.close()


class _BoundedMember(StreamingResponse):
    """One archive member, inflated as it is sent, holding a transfer slot like :class:`_BoundedFile`.
    The member and its archive are closed when the response ends, however it ends (sent, refused
    busy, the reader cancelling the download, a CRC mismatch breaking it off)."""

    def __init__(
        self, slots: asyncio.Semaphore, zf: zipfile.ZipFile, fh: IO[bytes], name: str, **kwargs: Any
    ) -> None:
        self._slots = slots
        self._zf = zf
        self._fh = fh
        self._name = name
        super().__init__(self._chunks(), **kwargs)

    async def _chunks(self) -> AsyncIterator[bytes]:
        while True:
            try:
                block = await anyio.to_thread.run_sync(self._fh.read, MEMBER_CHUNK)
            except zipfile.BadZipFile as exc:  # its CRC did not match: break the download off
                log.warning("archive member %s is damaged: %s", self._name, exc)
                raise
            if not block:
                return
            yield block

    def _close(self) -> None:
        _close_member(self._zf, self._fh)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            if not await _take_slot(self._slots, scope, receive, send):
                return
            try:
                await super().__call__(scope, receive, send)
            finally:
                self._slots.release()
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self._close)


def files_router(lib: Library) -> APIRouter:
    r = APIRouter(prefix="/v1")
    transfers = asyncio.Semaphore(MAX_TRANSFERS)
    private_cache: list[Path] = []  # without a cache dir: one private temporary directory per router

    def cache_root() -> Path:
        if lib.settings.cache_dir is not None:
            return lib.settings.cache_dir
        if not private_cache:
            private_cache.append(Path(tempfile.mkdtemp(prefix="wsp-previews-")))
        return private_cache[0]

    # Previews and map tiles under one bound; previews were kept without any before 2026-12-02.
    cache = DerivedCache(cache_root, lib.settings.tile_cache_bytes, version=TILES_VERSION)

    # One decode at a time, in its own pool: a 100-megapixel map scan takes seconds and must not hold
    # a `nas` slot that document reads need. Requests beyond the small queue are shed with a 503.
    previews = Offload(workers=1, queue=4, timeout=120.0, name="preview")
    renderer = make_renderer(lib)

    def locate(doc_id: str) -> tuple[DocRecord, Path]:
        did = parse_doc(unquote(doc_id))
        doc = lib.s.documents.get(did)
        if doc is None:
            raise ApiError(404, "document_not_found", f"no such document: {did}")
        where = stored_file(doc)
        if where is None:
            raise ApiError(404, "no_original", "this document has no stored original file")
        generation, rel = where
        root = Path(lib.vault.generation_path(doc.source_id, generation))
        path = root / rel
        try:
            path.resolve().relative_to(root.resolve())
        except ValueError:
            raise ApiError(404, "no_original", "the stored file is outside its generation") from None
        if not path.is_file():
            raise ApiError(404, "no_original", "the stored file is not in the vault")
        return doc, path

    @r.head("/files/{doc_id}", include_in_schema=False)
    @r.get(
        "/files/{doc_id}", tags=["documents"], response_class=FileResponse, responses=errors(400, 404, 503)
    )
    async def original(doc_id: DocIdSegment) -> FileResponse:
        """The document's stored original file (PDF, map scan, archive). Supports ``Range``, and ``HEAD``
        (headers only: a download manager asks for the size first; it was a 404, 2026-10-19 audit)."""
        _doc, path = await lib.nas.run(lambda: locate(doc_id))
        suffix = path.suffix.lower()
        return _BoundedFile(
            transfers,
            path,
            media_type=MEDIA_TYPES.get(suffix, "application/octet-stream"),
            filename=display_name(path.name),
            content_disposition_type="inline" if suffix in INLINE else "attachment",
            headers={"Cache-Control": "private, max-age=86400"},
        )

    @r.get(
        "/files/{doc_id}/preview", tags=["documents"], response_class=FileResponse, responses=errors(404, 503)
    )
    async def preview(doc_id: DocIdSegment) -> FileResponse:
        """A JPEG of a scanned map or image, at most 2000 pixels on its long side (cached)."""

        def find() -> tuple[Path, str]:
            _doc, path = locate(doc_id)
            if path.suffix.lower() not in PREVIEWABLE:
                raise ApiError(404, "no_preview", "only images and map scans have a preview")
            return path, file_key(path, path.stat())

        out = await preview_of(*await lib.nas.run(find))
        return FileResponse(
            out, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"}
        )

    # A preview being made, by file key: the six tiles a browser asks for at once when a sheet is
    # opened cold are one render, not six (five of which the short queue would refuse). And one that
    # could not be made is not tried again for a minute: each try is a whole-sheet render.
    making: dict[str, asyncio.Task[Path]] = {}
    failed: OrderedDict[str, tuple[float, str]] = OrderedDict()

    async def make_preview(src: Path, out: Path, key: str) -> Path:
        try:
            if src.suffix.lower() != ".pdf":

                def decode() -> Path:
                    if not out.is_file():
                        _render_preview(src, out)
                        cache.preview_made(key)  # counted, and room made for it, on this thread
                    return out

                return await previews.run(decode)
            # A PDF is drawn where its tiles are (wsp_api.tileroutes.make_renderer): in the worker
            # process when the server runs, so a file that makes pdfium crash or take a gigabyte
            # ends the worker, not the API. Before 2026-12-02 pdfium rendered the whole page in
            # this process, and the first tile asked of a sheet would have started that.
            try:
                data = await renderer.preview(src, key)
            except RenderFailed as exc:
                raise ApiError(404, "no_preview", f"the file could not be previewed: {exc}") from None
            except SourceUnavailable:
                raise storage_unavailable() from None

            def keep() -> Path:
                _keep(data, out)
                cache.preview_made(key)
                return out

            return await previews.run(keep)
        except CacheUnwritable:
            # A full disk, a cache folder that cannot be written: the library's trouble for now, not
            # a fact about the file. Try again; nothing is remembered.
            raise ApiError(
                503, "busy", "the preview could not be kept; try again shortly", retry_after=RETRY_AFTER
            ) from None
        except ApiError as exc:
            if exc.code == "no_preview":
                failed[key] = (time.monotonic() + PREVIEW_FAILED_TTL, exc.message)
                while len(failed) > PREVIEW_FAILED_KEPT:
                    failed.popitem(last=False)
            raise

    def made(key: str, task: asyncio.Task[Path]) -> None:
        making.pop(key, None)
        if not task.cancelled():
            task.exception()  # looked at here: every reader who asked may have left

    async def preview_of(src: Path, key: str) -> Path:
        """The cached preview of the stored file ``src`` (whose :func:`file_key` is ``key``), made
        now if it is not there yet."""
        out = cache.preview_path(key)
        if out.is_file():  # a cached preview never waits behind a render
            cache.preview_used(key)
            return out
        bad = failed.get(key)
        if bad is not None:
            if time.monotonic() < bad[0]:
                raise ApiError(404, "no_preview", bad[1])
            del failed[key]
        task = making.get(key)
        if task is None:
            task = asyncio.ensure_future(make_preview(src, out, key))
            making[key] = task
            task.add_done_callback(lambda t: made(key, t))
        return await asyncio.shield(task)

    add_tile_routes(r, lib, locate, preview_of, renderer, cache)

    listings = archive.Listings()
    # A metadata XML file is parsed whole (gNATSGO's is 7 MB): one at a time, like previews.
    views = Offload(workers=1, queue=4, timeout=120.0, name="archive-view")

    def locate_archive(doc_id: str) -> tuple[DocRecord, Path]:
        doc, path = locate(doc_id)
        if path.suffix.lower() not in ARCHIVES:
            raise ApiError(404, "not_an_archive", "only zip archives can be listed")
        return doc, path

    @r.get(
        "/files/{doc_id}/archive",
        tags=["documents"],
        response_model=ArchiveListing,
        responses=errors(400, 404, 413, 422, 503),
    )
    async def archive_listing(
        doc_id: DocIdSegment,
        response: Response,
        folder: Annotated[
            str, Query(max_length=4096, description='List only this folder and those under it ("a/b/").')
        ] = "",
        after: Annotated[
            str | None,
            Query(
                min_length=1,
                max_length=4096,
                description="The `next` of the page before: list from where it stopped.",
            ),
        ] = None,
    ) -> ArchiveListing:
        """What a stored zip archive holds, grouped by folder with sizes, read from its central
        directory: nothing is unpacked. At most 2,000 files a page (``truncated``, ``next`` for the
        page after with ``after=``); ``folder=`` lists one folder and those under it."""

        def run() -> ArchiveListing:
            doc, path = locate_archive(doc_id)
            base = f"/v1/files/{quote(doc.doc_id, safe='')}/archive"
            return archive.listing(
                display_name(path.name),
                listings.index(path, folder),  # kept for the next page (2026-11-06 review)
                folder,
                member_url=f"{base}/member",
                view_url=f"{base}/view",
                after=after,
            )

        out = await lib.nas.run(run, timeout=LISTING_TIMEOUT)
        response.headers["Cache-Control"] = "private, max-age=86400"
        return out

    @r.get(
        "/files/{doc_id}/archive/view",
        tags=["documents"],
        response_model=ArchiveView,
        responses=errors(404, 409, 413, 415, 422, 503),
    )
    async def archive_view(doc_id: DocIdSegment, path: MemberPath, response: Response) -> ArchiveView:
        """A text file in a stored archive (its first 512 KB), or an ISO 19115 / ISO 19139 / ISO 19110
        / FGDC metadata XML file in it read into sections and a data dictionary."""

        def run() -> ArchiveView:
            with archive.open_archive(locate_archive(doc_id)[1]) as zf:
                return archive.read_view(zf, path)

        out = await views.run(run)
        response.headers["Cache-Control"] = "private, max-age=86400"
        return out

    @r.get(
        "/files/{doc_id}/archive/member",
        tags=["documents"],
        response_class=StreamingResponse,
        responses=errors(404, 409, 413, 415, 422, 503),
    )
    async def archive_member(doc_id: DocIdSegment, path: MemberPath) -> StreamingResponse:
        """One file of a stored archive, unpacked as it is sent, always as a download. A damaged file
        (its CRC does not match) breaks off before its end, so the browser says the download failed."""

        # The archive is opened on a NAS thread and handed over here. Past the deadline (or with the
        # reader gone) nobody would close it: whichever side comes second closes it.
        handoff = threading.Lock()
        state: dict[str, Any] = {}

        def run() -> tuple[zipfile.ZipFile, zipfile.ZipInfo, IO[bytes]]:
            zf = archive.open_archive(locate_archive(doc_id)[1])
            try:
                info = archive.member_info(zf, path)
                opened = (zf, info, archive.open_member(zf, info))
            except BaseException:
                zf.close()
                raise
            with handoff:
                if not state.get("abandoned"):
                    state["opened"] = opened
                    return opened
            _close_member(opened[0], opened[2])
            raise ApiError(
                503, "timeout", "the library storage did not answer in time", retry_after=RETRY_AFTER
            )

        try:
            zf, info, fh = await lib.nas.run(run)
        except BaseException:
            with handoff:
                state["abandoned"] = True
                late = state.pop("opened", None)
            if late is not None:
                _close_member(late[0], late[2])
            raise
        name = info.filename.rsplit("/", 1)[-1] or "file"
        return _BoundedMember(
            transfers,
            zf,
            fh,
            info.filename,
            # Never typed by its name: a member's HTML or SVG must not render at our origin, and a
            # 2 GB CSV must not go through gzip in the API process (2026-10-26 review #117).
            media_type="application/octet-stream",
            headers={
                "Content-Length": str(info.file_size),
                "Content-Disposition": attachment(name),
                "Cache-Control": "private, max-age=86400",
            },
        )

    return r


def attachment(name: str) -> str:
    """``Content-Disposition`` of a download named ``name``: an ASCII fallback, then the UTF-8 name."""
    plain = "".join(c if " " <= c <= "~" and c not in '"\\' else "_" for c in name)
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"


class CacheUnwritable(Exception):  # noqa: N818 - reads as what it says at the raise
    """The preview was made and could not be written to the cache."""


def _keep(data: bytes, out: Path) -> Path:
    """Write a preview to its place in the cache, whole or not at all."""
    tmp = out.with_name(f"{out.name}.{os.getpid()}.tmp")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        tmp.replace(out)
    except OSError as exc:
        log.warning("preview cache: not written: %s: %s", type(exc).__name__, exc)
        raise CacheUnwritable(str(exc)) from exc
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
    return out


def _render_preview(src: Path, out: Path) -> Path:
    """The preview of an image (a TIFF scan, a JPEG, a PNG), decoded with Pillow in this process."""
    from PIL import Image  # imported on use: only previews need it

    Image.MAX_IMAGE_PIXELS = 400_000_000  # USGS map scans run to ~100 megapixels; still a bomb guard
    data = io.BytesIO()
    try:
        with Image.open(src) as img:
            img.draft("RGB", (PREVIEW_SIZE, PREVIEW_SIZE))  # JPEG: decode at a reduced scale
            img.thumbnail((PREVIEW_SIZE, PREVIEW_SIZE))
            img.convert("RGB").save(data, "JPEG", quality=85, optimize=True)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ApiError(404, "no_preview", f"the file could not be previewed: {exc}") from exc
    return _keep(data.getvalue(), out)  # a cache that cannot be written is not the file's fault
