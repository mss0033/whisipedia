"""The API with its storage (the NAS share) away: up, 503 with Retry-After, a truthful /v1/health.

2026-11-18 17:48-18:02 EST: with the share answering "Host is down", /v1/portal and /v1/random were
500s, the health watchdog restarted the API for them, and six starts died one after the other."""

from __future__ import annotations

import asyncio
import errno
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from starlette.testclient import TestClient

from wsp_api import ApiSettings, create_app
from wsp_api.offload import Offload
from wsp_api.storage import STALE_AFTER, StorageWatch
from wsp_api.testing.fakes import sample_services

BASE = "http://127.0.0.1:8737"
DOC = "/v1/documents/wsp%3Arfc%2F9110"


class AwayDocs:
    """A document store on a share that refuses every read."""

    def __init__(self, inner: Any, code: int) -> None:
        self.inner = inner
        self.code = code
        self.away = True

    def __getattr__(self, name: str) -> Any:
        real = getattr(self.inner, name)
        if not callable(real):
            return real

        def call(*args: Any, **kwargs: Any) -> Any:
            if self.away:
                raise OSError(self.code, "share away", "/mnt/share/index/refinery/rfc/CURRENT.txt")
            return real(*args, **kwargs)

        return call


@pytest.mark.parametrize("code", [errno.EHOSTDOWN, errno.EIO, errno.ENOENT, errno.ESTALE])
def test_a_read_the_share_refuses_is_a_503_to_try_again_and_the_api_stays_up(code: int) -> None:
    services = sample_services()
    docs = AwayDocs(services.documents, code)
    app = create_app(replace(services, documents=cast(Any, docs)), ApiSettings())
    with TestClient(app, base_url=BASE) as c:
        first = c.get(DOC)  # the first use of the store: nothing is cached
        assert first.status_code == 503, first.text
        assert first.json()["error"]["code"] == "storage_unavailable"
        assert first.headers["retry-after"] == "5"
        assert first.headers["cache-control"] == "no-store"
        assert "/mnt/share" not in first.text, "no path of the machine in an answer"
        assert c.get("/v1/health").status_code == 200
        docs.away = False  # the share is back: the same process answers
        assert c.get(DOC).status_code == 200


def test_an_error_that_is_not_the_share_is_still_a_500() -> None:
    services = sample_services()
    docs = AwayDocs(services.documents, errno.EACCES)
    app = create_app(replace(services, documents=cast(Any, docs)), ApiSettings())
    with TestClient(app, base_url=BASE, raise_server_exceptions=False) as c:
        assert c.get(DOC).status_code == 500


def test_the_pool_counts_what_the_share_refused() -> None:
    from wsp_api.errors import ApiError

    def refused() -> None:
        raise OSError(errno.EHOSTDOWN, "Host is down")

    async def scenario() -> None:
        heard: list[int] = []
        pool = Offload(
            workers=1, queue=1, timeout=5.0, name="nas", share=True, on_storage_error=lambda: heard.append(1)
        )
        try:
            with pytest.raises(ApiError) as caught:
                await pool.run(refused)
            assert (caught.value.status, caught.value.code) == (503, "storage_unavailable")
            assert caught.value.retry_after == "5"
            assert pool.storage_errors == 1
            assert heard == [1], "the storage watch hears of it"
            assert await pool.run(lambda: 7) == 7

            # "No such file" in the share's pool: try again (the share may not be mounted), but one
            # missing file does not make the storage unreachable in /v1/health: the watch looks itself.
            def missing() -> None:
                raise FileNotFoundError(errno.ENOENT, "No such file", "/mnt/share/library/x/y.parquet")

            with pytest.raises(ApiError) as caught:
                await pool.run(missing)
            assert (caught.value.status, caught.value.code) == (503, "storage_unavailable")
            assert pool.storage_errors == 2
            assert heard == [1], "the watch is not told of a missing file"
        finally:
            pool.close()

    asyncio.run(scenario())


def test_health_says_the_storage_is_unreachable_and_not_found_becomes_try_again(tmp_path: Path) -> None:
    share = tmp_path / "share"  # not there: a share that is not mounted
    app = create_app(replace(sample_services(), storage_roots=(share,)), ApiSettings())
    watch: StorageWatch = app.state.storage
    with TestClient(app, base_url=BASE) as c:
        assert watch.look() is False
        health = c.get("/v1/health")
        assert health.status_code == 200, "the process is up: monitors must not restart it for the share"
        assert health.json()["storage"] == "unreachable"
        # What the share holds reads as "no such document" while it is away: not gone, try again.
        missing = c.get("/v1/documents/wsp%3Arfc%2Fno-such-document")
        assert missing.status_code == 503
        assert missing.json()["error"]["code"] == "storage_unavailable"
        assert missing.headers["retry-after"] == "5"
        # ... but an address that is wrong whatever the share holds stays a 404.
        assert c.get("/v1/documents/a/b").status_code == 404
        assert c.get("/v1/sources").status_code == 503, "no list of an empty library from a share away"
        share.mkdir()
        assert watch.look() is True
        assert c.get("/v1/health").json()["storage"] == "ok"
        assert c.get("/v1/documents/wsp%3Arfc%2Fno-such-document").status_code == 404


def test_health_without_storage_to_lose_is_ok() -> None:
    app = create_app(sample_services(), ApiSettings())
    with TestClient(app, base_url=BASE) as c:
        assert c.get("/v1/health").json()["storage"] == "ok"


@pytest.mark.parametrize("code", [errno.EHOSTDOWN, errno.EIO, errno.ENOENT])
def test_the_watch_reads_any_refusal_as_unreachable_and_a_stat_that_hangs_too(code: int) -> None:
    now = [100.0]
    hang = threading.Event()
    mode = ["refuse"]

    def stat(path: Path) -> object:
        if mode[0] == "refuse":
            raise OSError(code, "share away", str(path))
        if mode[0] == "hang":
            hang.wait(10)
        return None

    watch = StorageWatch([Path("/share")], stat=stat, clock=lambda: now[0])
    assert watch.state() == "ok"  # nothing known yet
    assert watch.look() is False
    assert watch.state() == "unreachable"
    mode[0] = "answer"
    assert watch.look() is True
    assert watch.state() == "ok"
    # A reader the share refused says so at once; the next look that answers clears it.
    watch.mark_away()
    assert watch.state() == "unreachable"
    assert watch.look() is True
    assert watch.state() == "ok"
    # A stat on a CIFS mount whose server is away blocks for minutes: health does not wait for it,
    # and a second look that answers does not hide the one that hangs.
    mode[0] = "hang"
    looking = threading.Thread(target=watch.look)
    looking.start()
    try:
        deadline = 200
        while not watch._looks and deadline:  # pyright: ignore[reportPrivateUsage]
            deadline -= 1
            threading.Event().wait(0.01)
        assert watch.state() == "ok"
        now[0] += STALE_AFTER + 1
        assert watch.state() == "unreachable"
        mode[0] = "answer"
        assert watch.look() is True
        assert watch.state() == "unreachable", "one look is still out"
    finally:
        hang.set()
        looking.join(10)
    assert watch.state() == "ok"


def test_the_watch_starts_again_after_a_stop_and_a_local_pool_keeps_its_500() -> None:
    seen = threading.Event()

    def stat(path: Path) -> object:
        seen.set()
        return None

    watch = StorageWatch([Path("/share")], every=0.01, stat=stat)
    for _ in range(2):  # a second lifespan of the same app
        seen.clear()
        watch.start()
        assert seen.wait(5)
        watch.stop()

    def missing() -> None:
        raise FileNotFoundError(errno.ENOENT, "No such file", "/home/x/index/weather.sqlite")

    async def scenario() -> None:
        local = Offload(workers=1, queue=1, timeout=5.0, name="weather")  # reads the local disk
        try:
            with pytest.raises(FileNotFoundError):
                await local.run(missing)
        finally:
            local.close()

    asyncio.run(scenario())
