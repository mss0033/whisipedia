"""One error envelope for every failure: ``{"error": {"code": ..., "message": ...}}``."""

from __future__ import annotations

import errno
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from wsp_api.schemas import ErrorBody, ErrorResponse
from wsp_core import nasretry

log = logging.getLogger(__name__)

RETRY_AFTER = "5"  # seconds: a 503's Retry-After

_STATUS_CODES = {
    400: "bad_request",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    406: "not_acceptable",
    415: "unsupported_media_type",
    416: "range_not_satisfiable",
    422: "invalid_request",
    500: "internal_error",
    501: "not_implemented",
    503: "unavailable",
}


class ApiError(Exception):
    """Raise from a route to answer with the error envelope."""

    def __init__(self, status: int, code: str, message: str, *, retry_after: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after  # seconds, for 503: when to try again


def error_response(status: int, code: str, message: str, *, retry_after: str | None = None) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message))
    headers = {"Retry-After": retry_after, "Cache-Control": "no-store"} if retry_after else None
    return JSONResponse(body.model_dump(), status_code=status, headers=headers)


# A share that is not mounted shows as paths that are not there: its mount point is an empty folder.
_AWAY = frozenset({errno.ENOENT, errno.ENOTDIR})


def is_storage_error(exc: BaseException, *, missing: bool = False) -> bool:
    """An ``OSError`` that says the library's share is away or having a moment
    (``wsp_core.nasretry.is_transient``: EHOSTDOWN, EIO, ESTALE, EAGAIN...). ``missing``: also one that
    says what was read is not there, for calls that read the share and nothing else."""
    return nasretry.is_transient(exc) or (missing and isinstance(exc, OSError) and exc.errno in _AWAY)


def storage_unavailable() -> ApiError:
    """The answer for content the storage did not give: try again, it is not gone. 2026-11-18: with
    the NAS away these were 500s, and the health watchdog restarted the API for them."""
    return ApiError(
        503,
        "storage_unavailable",
        "the library storage is not reachable; try again shortly",
        retry_after=RETRY_AFTER,
    )


# "Not found" answers about what the share holds. While it is away (not mounted: its folders read as
# empty) they are not true: try again. Others (an unknown source, a malformed id) stay 404.
SHARE_BACKED_404 = frozenset({"document_not_found", "generation_not_found", "no_original", "empty"})


def _storage_away(request: Request) -> bool:
    watch = getattr(request.app.state, "storage", None)
    return watch is not None and watch.state() != "ok"


async def _api_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    if exc.status == 404 and exc.code in SHARE_BACKED_404 and _storage_away(request):
        exc = storage_unavailable()
    return error_response(exc.status, exc.code, exc.message, retry_after=exc.retry_after)


async def _http_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    return error_response(exc.status_code, _STATUS_CODES.get(exc.status_code, "error"), str(exc.detail))


async def _validation_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    parts = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
    return error_response(422, "invalid_request", "; ".join(parts) or "invalid request")


async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
    # Never echo internals (paths, hostnames) to the client; the log has the traceback.
    if is_storage_error(exc):  # a route that read the share outside wsp_api.offload
        unavailable = storage_unavailable()
        return error_response(503, unavailable.code, unavailable.message, retry_after=RETRY_AFTER)
    return error_response(500, "internal_error", type(exc).__name__)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unhandled)


def errors(*statuses: int) -> dict[int | str, dict[str, object]]:
    """OpenAPI ``responses=`` entry documenting the envelope for the given statuses."""
    return {s: {"model": ErrorResponse, "description": _STATUS_CODES.get(s, "error")} for s in statuses}


def streamed(model: type[BaseModel], media_type: str, description: str) -> dict[int | str, dict[str, object]]:
    """OpenAPI ``responses=`` entry for a 200 stream whose items are ``model`` (see ``WspApp.openapi``)."""
    return {200: {"model": model, "content": {media_type: {}}, "description": description}}
