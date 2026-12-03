"""The first read of an archive after a restart waits for it to open (2026-12-02).

The API was restarted at 13:04:54; the 119 GB Wikipedia archive took until about 13:06:42 to open over
SMB, and three requests for one of its pages answered 503 meanwhile, after 15.1 s, 15.1 s (the ZIM
reader's deadline) and 20.0 s (the route pool's). Smaller archives the warm-up had not reached did the
same for the next half hour (a 1 GB Wiktionary: 25 s to open). The archives here are real ZIMs that a
worker opens slowly (a sleep before the open: no NAS).
"""

import asyncio
import contextlib
import os
import signal
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any, cast

import pytest

from wsp_api import ApiSettings, create_app
from wsp_api.addresses import document_href
from wsp_api.errors import ApiError
from wsp_api.offload import Offload, wait_for, waiting_for_opens
from wsp_api.testing import local_async_client, local_client
from wsp_api.testing.fakes import SAMPLE_GEN_2, SAMPLE_SOURCES, InMemoryVault, sample_services
from wsp_api.testing.zims import write_zim
from wsp_api.zim import ZimAssetStore
from wsp_api.zimpool import ZimProcessPool
from wsp_api.zimread import EntryData, Want, ZimUnavailable
from wsp_core.model import Artifact, Generation, GenerationStatus
from wsp_core.ports import Vault

OPEN = 1.5  # seconds an archive takes to open here
READ = 0.3  # the reader's deadline for a read: far less
ROUTE = 0.6  # the route pool's deadline: less too

# A worker whose every open of an archive takes argv[1] seconds longer; the rest is the worker's own.
_SLOW_WORKER = (
    "import sys, time\n"
    "from wsp_api import zimworker\n"
    "real = zimworker.open_prewarmed\n"
    "def slow(file):\n"
    "    time.sleep(float(sys.argv[1]))\n"
    "    return real(file)\n"
    "zimworker.open_prewarmed = slow\n"
    "raise SystemExit(zimworker.main(sys.argv[2:]))\n"
)


class SlowOpenPool(ZimProcessPool):
    open_seconds = OPEN

    def _command(self, fd_in: int, fd_out: int) -> list[str]:
        python, _dash_m, _module, *args = super()._command(fd_in, fd_out)
        return [python, "-c", _SLOW_WORKER, str(self.open_seconds), *args]


def _write(path: Path) -> str:
    items = [("A/Home", "text/html", "<p>home</p>"), ("A/Other", "text/html", "<p>other</p>")]
    return str(write_zim(path, path.stem, items, []))


@pytest.fixture
def zim(tmp_path: Path) -> str:
    return _write(tmp_path / "w.zim")


@pytest.fixture
def pool() -> Iterator[ZimProcessPool]:
    p = SlowOpenPool(workers=1, max_open=4, timeout=READ)
    yield p
    p.close()


def _page(pool: ZimProcessPool, file: str, path: str = "A/Home") -> EntryData | None:
    """As the document route reads the document itself."""
    with waiting_for_opens():
        return pool.read(file, path, Want.HTML)


def _pid(pool: ZimProcessPool) -> int:
    pid = cast(Any, pool.stats())["workers"][0]["pid"]
    assert isinstance(pid, int)
    return pid


def test_a_request_for_an_archive_not_open_yet_waits_for_it_to_open(pool: ZimProcessPool, zim: str) -> None:
    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        try:
            t0 = time.monotonic()
            got = await nas.run(lambda: _page(pool, zim))
            took = time.monotonic() - t0
            assert isinstance(got, EntryData)
            assert got.content == b"<p>home</p>"
            assert took >= OPEN > ROUTE > READ, "the open outlasted both deadlines, and the page came"
            # Open now: a read of it is a read like any other, and asks for no more time.
            other = await nas.run(lambda: _page(pool, zim, "A/Other"))
            assert other is not None
            assert other.content == b"<p>other</p>"
            assert (nas.patience_granted, nas.patient) == (1, 0)
        finally:
            nas.close()

    asyncio.run(scenario())


class _VerySlowOpenPool(SlowOpenPool):
    open_seconds = 6.0  # three short deadlines and a worker's start fit in it many times over


def test_a_reader_given_no_more_time_is_told_the_archive_is_opening_and_the_open_goes_on(zim: str) -> None:
    """Outside a route's pool (the link checks, a background thread) a read keeps its short deadline:
    those have their own, and a thread of theirs must not wait two minutes. So does a read in a route
    that did not ask (a page's link check, an asset), and any read in a pool that gives no time (the
    search pool: a query naming a page of an archive not open yet held a search thread for 150 s).
    The answer says what may be going on, and the open is not started again by the next call."""
    pool = _VerySlowOpenPool(workers=1, max_open=4, timeout=READ)
    try:
        _no_more_time(pool, zim)
    finally:
        pool.close()


def _no_more_time(pool: ZimProcessPool, zim: str) -> None:
    t0 = time.monotonic()
    with pytest.raises(ZimUnavailable, match="may still be opening"):
        pool.read(zim, "A/Home", Want.HTML)
    assert time.monotonic() - t0 < 3

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        searches = Offload(workers=4, queue=4, timeout=ROUTE, name="search")
        try:
            t1 = time.monotonic()
            with pytest.raises(ZimUnavailable, match="may still be opening"):
                await nas.run(lambda: pool.read(zim, "A/Home", Want.HTML))  # the route did not ask
            with pytest.raises(ZimUnavailable, match="may still be opening"):
                await searches.run(lambda: _page(pool, zim))  # the pool gives none
            assert time.monotonic() - t1 < 3
            assert (nas.patience_granted, searches.patience_granted) == (0, 0)
        finally:
            nas.close()
            searches.close()

    asyncio.run(scenario())
    first = _pid(pool)
    deadline = time.monotonic() + 20
    while True:
        try:
            got = pool.read(zim, "A/Home", Want.HTML)
            break
        except ZimUnavailable:
            assert time.monotonic() < deadline
            time.sleep(0.05)
    assert got is not None
    assert got.content == b"<p>home</p>"
    assert _pid(pool) == first, "the worker that began the open finished it"


def test_only_a_few_requests_at_a_time_wait_for_archives_to_open(
    pool: ZimProcessPool, tmp_path: Path
) -> None:
    """Half the route pool's threads at most: on 2026-10-19 every thread waited for a cold open and
    page views failed as busy. The request over that is answered at the usual deadline."""
    zims = [_write(tmp_path / f"w{i}.zim") for i in range(3)]

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        try:
            t0 = time.monotonic()
            got = await asyncio.gather(
                *(nas.run(lambda z=z: _page(pool, z)) for z in zims),
                return_exceptions=True,
            )
            pages = [g for g in got if isinstance(g, EntryData)]
            refused = [g for g in got if isinstance(g, ZimUnavailable)]
            assert (len(pages), len(refused)) == (2, 1), got
            assert all(p.content == b"<p>home</p>" for p in pages)
            assert time.monotonic() - t0 >= OPEN
            assert (nas.patience_granted, nas.patience_refused, nas.patient) == (2, 1, 0)
        finally:
            nas.close()

    asyncio.run(scenario())


def test_an_archive_is_not_open_any_more_once_its_worker_has_died(pool: ZimProcessPool, zim: str) -> None:
    assert pool.warm(zim) == 2  # open (the warm-up waits as long as that takes)
    first = _pid(pool)
    os.kill(first, signal.SIGKILL)  # what a SIGBUS from the NAS does to it
    deadline = time.monotonic() + 10
    while cast(Any, pool.stats())["opened"] != [0]:  # the pool has heard, and forgotten what was open
        assert time.monotonic() < deadline
        time.sleep(0.02)

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        try:
            got = await nas.run(lambda: _page(pool, zim))
            assert got is not None
            assert got.content == b"<p>home</p>"
        finally:
            nas.close()

    asyncio.run(scenario())
    assert _pid(pool) != first


def test_the_wait_for_an_open_has_an_end_and_so_has_the_request(zim: str) -> None:
    """An archive that does not open (a stalled NAS) is answered 503 after the time allowed for an
    open, and a route that goes on after that is given up on its usual deadline later: a thread is
    never held without limit."""

    class Stuck(SlowOpenPool):
        open_seconds = 30.0

    pool = Stuck(workers=1, max_open=4, timeout=READ)
    pool.cold_timeout = 1.0  # as ``zim_cold_timeout_seconds`` sets it

    def page_then_more() -> None:
        try:
            _page(pool, zim)
        except ZimUnavailable:
            time.sleep(4)  # the rest of a slow route
            raise

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        try:
            t0 = time.monotonic()
            with pytest.raises(ZimUnavailable, match="may still be opening"):
                await nas.run(lambda: _page(pool, zim))
            took = time.monotonic() - t0
            assert 1.0 <= took < 3.0, took
            assert nas.patient == 0, "the time is given back with the call"

            t0 = time.monotonic()
            with pytest.raises(ApiError) as caught:
                await nas.run(page_then_more)
            took = time.monotonic() - t0
            assert (caught.value.status, caught.value.code) == (503, "timeout")
            assert caught.value.retry_after == "5"
            assert 1.0 + ROUTE - 0.1 <= took < 3.5, took  # the open's time, then the route's own
        finally:
            nas.close()

    try:
        asyncio.run(scenario())
    finally:
        pool.close()


def test_a_route_that_stalls_after_its_archive_opened_is_given_up_on_at_the_usual_deadline() -> None:
    """Review 2026-12-02: the event loop slept until the deadline it read when the time was given,
    so a route whose archive opened after 1 s and whose next read then hung was answered when all of
    the time given had passed (5.5 s here; 140 s in the server) instead of ROUTE seconds after the
    open."""

    def opened_then_stalled() -> None:
        opened: Future[None] = Future()
        threading.Timer(1.0, opened.set_result, [None]).start()  # the archive opens
        with waiting_for_opens():
            wait_for(opened, READ, 5.0)
        time.sleep(8)  # a read of the share that hangs

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        try:
            t0 = time.monotonic()
            with pytest.raises(ApiError) as caught:
                await nas.run(opened_then_stalled)
            took = time.monotonic() - t0
            assert (caught.value.status, caught.value.code) == (503, "timeout")
            assert 1.0 + ROUTE - 0.1 <= took < 1.0 + ROUTE + 1.5, took
            assert nas.patient == 0
        finally:
            nas.close()

    asyncio.run(scenario())


def test_a_pages_link_checks_do_not_spend_its_wait_for_its_own_archive(tmp_path: Path) -> None:
    """One long wait a call: it is the document's. A read made before it in the same call without
    asking (as ``lib.links`` checks links into other archives) is answered at the usual deadline and
    leaves the wait to the document."""
    other, own = _write(tmp_path / "other.zim"), _write(tmp_path / "own.zim")
    pool = SlowOpenPool(workers=1, max_open=4, timeout=READ)

    def route() -> EntryData | None:
        with pytest.raises(ZimUnavailable):
            pool.read(other, "A/Home", Want.NONE)  # an incidental check: not waited for
        return _page(pool, own)

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        try:
            got = await nas.run(route)
            assert got is not None
            assert got.content == b"<p>home</p>"
            assert nas.patience_granted == 1
        finally:
            nas.close()

    try:
        asyncio.run(scenario())
    finally:
        pool.close()


def test_a_reader_who_left_gives_the_wait_back_at_once() -> None:
    """Review 2026-12-02: a request the reader abandoned (a click on to another page) kept its place
    among the patient until its wait ended, up to two minutes; four clicks through archives not open
    yet left none for the page the reader stayed on. And its thread waits no longer than usual."""
    never: Future[None] = Future()
    ended: list[float] = []

    def page() -> None:
        t0 = time.monotonic()
        try:
            with waiting_for_opens():
                wait_for(never, READ, 30.0)
        finally:
            ended.append(time.monotonic() - t0)

    def stays() -> str:
        soon: Future[str] = Future()
        threading.Timer(OPEN, soon.set_result, ["page"]).start()
        with waiting_for_opens():
            return wait_for(soon, READ, 30.0)

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=1)
        try:
            left = asyncio.ensure_future(nas.run(page))
            await asyncio.sleep(0.1)
            assert nas.patient == 1
            left.cancel()
            with pytest.raises(asyncio.CancelledError):
                await left
            assert nas.patient == 0, "the one place among the patient is free again"
            assert await nas.run(stays) == "page", "and the page the reader stays on gets it"
            deadline = time.monotonic() + 5
            while not ended:
                assert time.monotonic() < deadline, "the thread of the request left behind is free"
                await asyncio.sleep(0.02)
            assert ended[0] < 5
        finally:
            nas.close()

    asyncio.run(scenario())


def test_a_hung_read_of_an_open_archive_keeps_the_short_deadline(pool: ZimProcessPool, zim: str) -> None:
    """The long wait is for an open, not for a read that hangs: an archive the worker has answered
    from is read at the usual deadline, in the document route too. (A guard: so it was before.)"""
    assert pool.warm(zim) == 2
    pid = _pid(pool)

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=5.0, name="nas", patient=2)
        try:
            os.kill(pid, signal.SIGSTOP)  # every read of it hangs
            t0 = time.monotonic()
            with pytest.raises(ZimUnavailable, match="timed out"):
                await nas.run(lambda: _page(pool, zim))
            assert time.monotonic() - t0 < 3
            assert nas.patience_granted == 0
        finally:
            os.kill(pid, signal.SIGCONT)
            nas.close()

    asyncio.run(scenario())


def _wiki_app(tmp_path: Path, pool: ZimProcessPool, settings: ApiSettings) -> Any:
    rel = "upstream/wiki_2026-09.zim"
    write_zim(
        tmp_path / "wiki" / SAMPLE_GEN_2 / rel,
        "wiki",
        [("A/Page", "text/html", "<title>Page</title><p>hi</p>")],
        [],
    )
    vault = InMemoryVault(root=tmp_path)
    art = Artifact("wiki", SAMPLE_GEN_2, PurePosixPath(rel), 1, "s" * 64, "b" * 64)
    vault.add(Generation("wiki", SAMPLE_GEN_2, GenerationStatus.SEALED, artifacts=(art,)), promote=True)
    spec = replace(next(s for s in SAMPLE_SOURCES if s.adapter == "kiwix-opds"), id="wiki", name="wiki")
    services = replace(sample_services(), vault=cast(Vault, vault))
    services = replace(services, sources=(*services.sources, spec))
    services = replace(services, assets=ZimAssetStore(services.vault, pool))
    return create_app(services, settings)


def test_the_same_page_asked_again_while_its_archive_opens_does_not_starve_other_routes(
    tmp_path: Path,
) -> None:
    """Review 2026-12-02: a second request for a page being built waited for the first's build with
    no limit and uncounted. A reload and the Navigator's own retries (every 8 s) held half the route
    pool's threads for the whole open, two tabs all of them, and every other route answered 503."""

    class Pool(SlowOpenPool):
        open_seconds = 4.0

    pool = Pool(workers=1, max_open=4, timeout=READ)
    app = _wiki_app(tmp_path, pool, ApiSettings(nas_timeout_seconds=ROUTE, nas_workers=4, nas_queue=4))
    page = document_href("wsp:wiki/A/Page")
    other = "/v1/documents/wsp%3Arfc%2F9110"  # a document of another source: the same route pool

    async def scenario() -> None:
        async with local_async_client(app) as c:

            async def get(url: str, delay: float) -> tuple[int, float]:
                await asyncio.sleep(delay)
                t0 = time.monotonic()
                r = await c.get(url)
                return r.status_code, time.monotonic() - t0

            pages = [get(page, d) for d in (0, 0.1, 0.2, 0.3)]
            others = [get(other, d) for d in (1.5, 2.5)]  # while the archive is still opening
            got = await asyncio.gather(*pages, *others)
            assert sorted(status for status, _ in got[:4]) == [200, 200, 503, 503], got
            assert all(took < 2 for status, took in got[:4] if status == 503), got
            assert [status for status, _ in got[4:]] == [200, 200], got
            assert all(took < 0.5 for _, took in got[4:]), got

    try:
        asyncio.run(scenario())
    finally:
        pool.close()


def test_a_page_of_an_archive_still_opening_is_answered_not_503(tmp_path: Path) -> None:
    """Through the API: the document route runs in the route pool, and the ZIM read deep inside it is
    given the time."""
    pool = SlowOpenPool(workers=1, max_open=4, timeout=READ)
    app = _wiki_app(tmp_path, pool, ApiSettings(nas_timeout_seconds=ROUTE))
    try:
        with local_client(app) as c:
            t0 = time.monotonic()
            r = c.get(document_href("wsp:wiki/A/Page"))
            assert r.status_code == 200, r.text
            assert "hi" in r.json()["html"]
            assert time.monotonic() - t0 >= OPEN
    finally:
        pool.close()


# --- verification of D1 (2026-12-02): through the API, and what the first tests did not ask ---


def _wikis_app(tmp_path: Path, pool: ZimProcessPool, settings: ApiSettings, names: list[str]) -> Any:
    """Like :func:`_wiki_app`, with one Kiwix source (one archive, one page) per name."""
    vault = InMemoryVault(root=tmp_path)
    kiwix = next(s for s in SAMPLE_SOURCES if s.adapter == "kiwix-opds")
    services = replace(sample_services(), vault=cast(Vault, vault))
    for name in names:
        rel = f"upstream/{name}_2026-09.zim"
        page = f"<title>{name}</title><p>hi from {name}</p>"
        write_zim(tmp_path / name / SAMPLE_GEN_2 / rel, name, [("A/Page", "text/html", page)], [])
        art = Artifact(name, SAMPLE_GEN_2, PurePosixPath(rel), 1, "s" * 64, "b" * 64)
        vault.add(Generation(name, SAMPLE_GEN_2, GenerationStatus.SEALED, artifacts=(art,)), promote=True)
        services = replace(services, sources=(*services.sources, replace(kiwix, id=name, name=name)))
    services = replace(services, assets=ZimAssetStore(services.vault, pool))
    return create_app(services, settings)


def test_archives_opening_at_once_leave_the_rest_of_the_library_answering(tmp_path: Path) -> None:
    """Three documents of three archives that are not open, a route pool of four threads (two may
    wait): two wait for their archives and are answered, the third is told to come back (503 with
    Retry-After, at the reader's deadline, not after the open), and meanwhile health, a search and a
    document of another source answer at once."""

    class Pool(SlowOpenPool):
        open_seconds = 3.0

    names = ["wiki0", "wiki1", "wiki2"]
    pool = Pool(workers=1, max_open=8, timeout=READ)
    app = _wikis_app(
        tmp_path, pool, ApiSettings(nas_timeout_seconds=ROUTE, nas_workers=4, nas_queue=4), names
    )
    nas = app.state.library.nas

    async def scenario() -> None:
        async with local_async_client(app) as c:

            async def get(url: str, delay: float) -> tuple[int, float, str | None, str]:
                await asyncio.sleep(delay)
                t0 = time.monotonic()
                r = await c.get(url)
                return r.status_code, time.monotonic() - t0, r.headers.get("Retry-After"), r.text

            cold = [get(document_href(f"wsp:{n}/A/Page"), 0.05 * i) for i, n in enumerate(names)]
            # While the archives open (the worker starts, then 3 s): 1 s to 2 s in.
            warm = [
                get("/v1/health", 1.0),
                get("/v1/documents/wsp%3Arfc%2F9110", 1.2),
                get("/v1/search?q=http", 1.4),
                get("/v1/documents/wsp%3Arfc%2F9110", 2.0),
            ]
            got = await asyncio.gather(*cold, *warm)
            answered = [g for g in got[:3] if g[0] == 200]
            refused = [g for g in got[:3] if g[0] == 503]
            assert (len(answered), len(refused)) == (2, 1), got
            assert all(took >= 3.0 and "hi from wiki" in text for _, took, _, text in answered), got
            _, took, retry_after, text = refused[0]
            assert took < 2.0, "refused at the reader's deadline, long before the open ended"
            assert retry_after == "5"
            assert '"zim_unavailable"' in text
            assert "may still be opening" in text
            assert [status for status, *_ in got[3:]] == [200, 200, 200, 200], got
            assert all(took < 0.5 for _, took, *_ in got[3:]), got
            assert (nas.patient_capacity, nas.patience_granted, nas.patience_refused) == (2, 2, 1)
            assert (nas.patient, nas.admitted) == (0, 0)
            # The one refused comes back (as the Navigator does, by itself): its open went on.
            deadline = time.monotonic() + 20
            while (r := await c.get(document_href(f"wsp:{names[2]}/A/Page"))).status_code == 503:
                assert time.monotonic() < deadline
                await asyncio.sleep(0.2)
            again = [await c.get(document_href(f"wsp:{n}/A/Page")) for n in names]
            assert [r.status_code, *(a.status_code for a in again)] == [200, 200, 200, 200]
            assert (nas.patient, nas.admitted) == (0, 0)

    try:
        asyncio.run(scenario())
    finally:
        pool.close()


def test_a_page_is_answered_after_its_archives_worker_died_and_opens_it_again(tmp_path: Path) -> None:
    """Through the API: what a SIGBUS from the share does to a worker makes every archive it held a
    first read again, and the document asked next waits for the new worker's open (longer than both
    deadlines here), answered 200 where it was 503."""
    pool = SlowOpenPool(workers=1, max_open=4, timeout=READ)
    app = _wiki_app(tmp_path, pool, ApiSettings(nas_timeout_seconds=ROUTE))
    file = str(tmp_path / "wiki" / SAMPLE_GEN_2 / "upstream/wiki_2026-09.zim")
    try:
        assert pool.warm(file) == 1  # open, as the warm-up leaves it
        with local_client(app) as c:
            first = _pid(pool)
            os.kill(first, signal.SIGKILL)
            deadline = time.monotonic() + 10
            while cast(Any, pool.stats())["workers"][0]["pid"] is not None:  # the pool has heard
                assert time.monotonic() < deadline
                time.sleep(0.02)
            t0 = time.monotonic()
            r = c.get(document_href("wsp:wiki/A/Page"))
            assert r.status_code == 200, r.text
            assert "hi" in r.json()["html"]
            assert time.monotonic() - t0 >= OPEN > ROUTE
            assert _pid(pool) != first
    finally:
        pool.close()


def test_no_long_wait_for_an_archive_while_the_storage_does_not_answer(tmp_path: Path) -> None:
    """A share that is away opens nothing, and its workers have died of it (every archive is a first
    read): the document is answered 503 at the usual deadline, as before, not after the whole of
    the time an open may take (120 s in the server). When the share answers again, so does the wait."""

    class Pool(SlowOpenPool):
        open_seconds = 2.5

    root = tmp_path / "share"
    pool = Pool(workers=1, max_open=4, timeout=READ)
    app = _wiki_app(tmp_path, pool, ApiSettings(nas_timeout_seconds=ROUTE))
    lib = app.state.library
    lib.storage.roots = (root,)
    try:
        with local_client(app) as c:
            assert lib.storage.look() is False  # as the storage watch does, every 15 s
            assert c.get("/v1/health").json()["storage"] == "unreachable"
            t0 = time.monotonic()
            r = c.get(document_href("wsp:wiki/A/Page"))
            took = time.monotonic() - t0
            assert (r.status_code, r.headers.get("Retry-After")) == (503, "5"), r.text
            assert took < 1.5, took
            assert (lib.nas.patience_granted, lib.nas.patience_refused, lib.nas.patient) == (0, 1, 0)

            root.mkdir()
            assert lib.storage.look() is True
            r = c.get(document_href("wsp:wiki/A/Page"))
            assert r.status_code == 200, r.text
            assert lib.nas.patience_granted == 1
    finally:
        pool.close()


def test_the_first_request_after_a_start_waits_before_the_storage_was_looked_at(tmp_path: Path) -> None:
    """Right after a start the watch has not looked at the share yet (and its first look may take a
    while): the storage counts as answering until a look says otherwise, so the first document asked
    for, the one the long wait exists for, is given it."""
    root = tmp_path / "share"
    root.mkdir()
    pool = SlowOpenPool(workers=1, max_open=4, timeout=READ)
    app = _wiki_app(tmp_path, pool, ApiSettings(nas_timeout_seconds=ROUTE))
    lib = app.state.library
    lib.storage.roots = (root,)  # a watch with a share to look at, and no look yet
    try:
        with local_client(app) as c:
            assert c.get("/v1/health").json()["storage"] == "ok"
            t0 = time.monotonic()
            r = c.get(document_href("wsp:wiki/A/Page"))
            assert r.status_code == 200, r.text
            assert time.monotonic() - t0 >= OPEN > ROUTE
            assert (lib.nas.patience_granted, lib.nas.patience_refused, lib.nas.patient) == (1, 0, 0)
    finally:
        pool.close()


def test_a_reader_who_closed_the_connection_gives_the_wait_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server does not cancel the request of a reader who went away (seen over a real socket:
    the place among the patient was held until the archive opened), so the document route asks
    whether the reader is still there. The ASGI app is called as a server calls it."""
    from wsp_api import offload

    monkeypatch.setattr(offload, "GONE_EVERY", 0.05)

    class Pool(SlowOpenPool):
        open_seconds = 5.0

    pool = Pool(workers=1, max_open=4, timeout=READ)
    app = _wiki_app(tmp_path, pool, ApiSettings(nas_timeout_seconds=ROUTE))
    nas = app.state.library.nas
    href = document_href("wsp:wiki/A/Page")

    async def scenario() -> None:
        left = asyncio.Event()
        asked = 0
        sent: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            nonlocal asked
            asked += 1
            if asked == 1:
                return {"type": "http.request", "body": b"", "more_body": False}
            await left.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": href.replace("%3A", ":").replace("%2F", "/"),
            "raw_path": href.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"127.0.0.1")],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 80),
        }
        t0 = time.monotonic()
        request = asyncio.ensure_future(app(scope, receive, send))
        await asyncio.sleep(0.8)
        assert (nas.patient, nas.left) == (1, 0), "still there: the wait is held"
        left.set()
        deadline = time.monotonic() + 2
        while nas.patient:
            assert time.monotonic() < deadline, "the place among the patient is given back"
            await asyncio.sleep(0.02)
        await request
        assert time.monotonic() - t0 < 4.0, "long before the archive opened"
        assert nas.left == 1
        deadline = time.monotonic() + 2
        while nas.admitted:  # and the thread: it waits no longer than a read may
            assert time.monotonic() < deadline
            await asyncio.sleep(0.02)

    try:
        asyncio.run(scenario())
    finally:
        pool.close()


def test_the_patient_are_counted_right_whatever_ends_their_wait() -> None:
    """Answers, errors, deadlines, cancelled requests and callers who left, many at once: never
    more than the pool allows wait, and none is counted after its wait (a place lost for good would
    shrink the cap, down to no long wait at all)."""
    import random

    rnd = random.Random(7)
    peak = 0

    async def scenario() -> None:
        nonlocal peak
        nas = Offload(workers=6, queue=24, timeout=0.2, name="nas", patient=3)

        def work(kind: str, after: float) -> int:
            nonlocal peak
            future: Future[int] = Future()
            if kind == "answer":
                threading.Timer(after, future.set_result, [1]).start()
            elif kind == "error":
                threading.Timer(after, future.set_exception, [ValueError("x")]).start()
            with waiting_for_opens():
                try:
                    return wait_for(future, 0.05, 0.5)
                finally:
                    peak = max(peak, nas.patient)

        async def one() -> None:
            kind, after = rnd.choice(["answer", "error", "never"]), rnd.random() * 0.4
            end, at = rnd.choice(["stay", "cancel", "leave"]), time.monotonic() + rnd.random() * 0.3

            async def gone() -> bool:
                return time.monotonic() >= at

            task = asyncio.ensure_future(
                nas.run(lambda: work(kind, after), gone=gone if end == "leave" else None)
            )
            if end == "cancel":
                await asyncio.sleep(max(0.0, at - time.monotonic()))
                task.cancel()
            with contextlib.suppress(ApiError, ValueError, asyncio.CancelledError):
                await task

        try:
            for _ in range(8):
                await asyncio.gather(*(one() for _ in range(24)))
                assert 0 <= nas.patient <= 3
            deadline = time.monotonic() + 5
            while nas.admitted:
                assert time.monotonic() < deadline
                await asyncio.sleep(0.02)
            assert (nas.patient, peak) == (0, 3)
            assert min(nas.patience_granted, nas.patience_refused) > 20
            assert nas.left > 0
        finally:
            nas.close()

    asyncio.run(scenario())


def test_a_wait_already_given_ends_when_the_storage_stops_answering() -> None:
    """The share goes away while a request waits for its archive (the worker died of it, the watch
    hears up to 25 s later): the wait given before that ends within a second of the watch saying
    so, not after all of it (120 s in the server), and the place among the patient is free."""
    never: Future[None] = Future()
    ok = True

    def page() -> None:
        with waiting_for_opens():
            wait_for(never, READ, 30.0)

    async def scenario() -> None:
        nonlocal ok
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2, patient_if=lambda: ok)
        try:
            t0 = time.monotonic()
            waiting = asyncio.ensure_future(nas.run(page))
            await asyncio.sleep(0.5)
            assert (nas.patient, waiting.done()) == (1, False), "past the reader's deadline, still waiting"
            ok = False
            with pytest.raises(ApiError) as caught:  # the reader's own timeout, as the route sees it
                await waiting
            assert (caught.value.status, caught.value.retry_after) == (503, "5")
            assert time.monotonic() - t0 < 0.5 + 1.0 + 1.0
            assert (nas.patient, nas.patience_granted) == (0, 1)
        finally:
            nas.close()

    asyncio.run(scenario())
