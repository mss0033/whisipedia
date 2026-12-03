"""The page after the open: a first read that waited for its archive must also get its page (2026-12-03).

The API was restarted at 12:34:48. The request for Albert Einstein's page arrived 12 s later and
itself started the open of the 119 GB Wikipedia archive (its worker's process dates from that second;
the opener that runs ahead of readers had not begun: it followed the first snapshot build, ten
minutes later). The request was given the long wait, the archive opened after about 49 s, and the
request was answered 503 "the library storage did not answer in time" exactly 20 s after that
(69.27 s on the API's clock): when the one long wait ended the call had its usual 20 s left, and
the page needs 87 entry lookups in an archive nothing has read yet (every picture is looked up
twice), each a few page faults over SMB. Measured on the same archive the same day, in a process
that had just opened it: open 29.9 s, the page's lookups 12.4 s (slowest 1.07 s); once the pages are
cached, 0.2 s and 0.00 s. The build went on in its thread, and the retry answered in 1.5 s.

The archives here are real ZIMs in a worker that opens slowly and looks every entry up slowly (sleeps:
no NAS); a page with pictures makes the lookups, as the real one does.
"""

import asyncio
import contextlib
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
from wsp_api.app import library_of
from wsp_api.errors import ApiError
from wsp_api.offload import Offload, wait_for, waiting_for_opens
from wsp_api.testing import local_async_client, local_client
from wsp_api.testing.fakes import SAMPLE_GEN_2, SAMPLE_SOURCES, InMemoryVault, sample_services
from wsp_api.testing.zims import write_zim
from wsp_api.zim import ZimAssetStore
from wsp_api.zimpool import ZimProcessPool
from wsp_core.model import Artifact, Generation, GenerationStatus
from wsp_core.ports import Vault

OPEN = 1.5  # seconds an archive takes to open here
LOOKUP = 0.1  # seconds every read of an entry takes after that
READ = 0.6  # the reader's deadline for one read: more than a lookup, far less than an open
ROUTE = 1.0  # the route pool's deadline: less than the open, and less than a page's lookups together
PICTURES = 12  # two lookups each: with the page's own reads about 2.7 s, more than two ROUTEs

# A worker whose every open takes argv[1] seconds longer and whose every entry read argv[2] seconds
# longer (30 s for an entry named "...hang...": a read of the share that does not come back).
_SLOW_WORKER = (
    "import sys, time\n"
    "from wsp_api import zimworker\n"
    "open_s, read_s = float(sys.argv[1]), float(sys.argv[2])\n"
    "real_open = zimworker.open_prewarmed\n"
    "def slow_open(file):\n"
    "    time.sleep(open_s)\n"
    "    return real_open(file)\n"
    "zimworker.open_prewarmed = slow_open\n"
    "real_run = zimworker._Server.run\n"
    "def slow_run(self, op, args):\n"
    "    if op in ('read', 'stat'):\n"
    "        time.sleep(30.0 if 'hang' in str(args[1]) else read_s)\n"
    "    return real_run(self, op, args)\n"
    "zimworker._Server.run = slow_run\n"
    "raise SystemExit(zimworker.main(sys.argv[3:]))\n"
)


class SlowPool(ZimProcessPool):
    open_seconds = OPEN
    read_seconds = LOOKUP

    def _command(self, fd_in: int, fd_out: int) -> list[str]:
        python, _dash_m, _module, *args = super()._command(fd_in, fd_out)
        return [python, "-c", _SLOW_WORKER, str(self.open_seconds), str(self.read_seconds), *args]


def _picture_page(pictures: int, prefix: str = "p") -> str:
    imgs = "".join(f'<img src="../I/{prefix}{i}.png">' for i in range(pictures))
    return f"<title>Page</title><p>hi</p>{imgs}"


def _app(
    tmp_path: Path, pool: ZimProcessPool, settings: ApiSettings, pages: dict[str, str] | None = None
) -> Any:
    """One Kiwix source ``wiki`` of one archive: ``A/Page`` with ``PICTURES`` pictures, and ``pages``."""
    rel = "upstream/wiki_2026-09.zim"
    items: list[tuple[str, str, str | bytes]] = [("A/Page", "text/html", _picture_page(PICTURES))]
    items += [(path, "text/html", body) for path, body in (pages or {}).items()]
    items += [(f"I/p{i}.png", "image/png", b"\x89PNG") for i in range(PICTURES)]
    items += [(f"I/q{i}.png", "image/png", b"\x89PNG") for i in range(200)]
    write_zim(tmp_path / "wiki" / SAMPLE_GEN_2 / rel, "wiki", items, [])
    vault = InMemoryVault(root=tmp_path)
    art = Artifact("wiki", SAMPLE_GEN_2, PurePosixPath(rel), 1, "s" * 64, "b" * 64)
    vault.add(Generation("wiki", SAMPLE_GEN_2, GenerationStatus.SEALED, artifacts=(art,)), promote=True)
    spec = replace(next(s for s in SAMPLE_SOURCES if s.adapter == "kiwix-opds"), id="wiki", name="wiki")
    services = replace(sample_services(), vault=cast(Vault, vault))
    services = replace(services, sources=(*services.sources, spec))
    services = replace(services, assets=ZimAssetStore(services.vault, pool))
    return create_app(services, settings)


def _settings(**more: Any) -> ApiSettings:
    return ApiSettings(nas_timeout_seconds=ROUTE, nas_workers=4, nas_queue=4, **more)


@pytest.fixture
def pool() -> Iterator[ZimProcessPool]:
    p = SlowPool(workers=1, max_open=4, timeout=READ)
    yield p
    p.close()


PAGE = document_href("wsp:wiki/A/Page")


def test_the_first_page_of_an_archive_is_answered_though_its_lookups_outlast_the_usual_deadline(
    tmp_path: Path, pool: ZimProcessPool
) -> None:
    """The live failure of 2026-12-03, as it was: the archive opens (1.5 s), then the page's lookups
    take longer together than the route's deadline (2.7 s against 1 s) though each is answered
    well inside the reader's. It answered 503 ``timeout`` at open + ROUTE."""
    app = _app(tmp_path, pool, _settings())
    with local_client(app) as c:
        t0 = time.monotonic()
        r = c.get(PAGE)
        took = time.monotonic() - t0
        assert r.status_code == 200, (r.status_code, r.text[:200], took)
        assert r.json()["html"].count("<img") == PICTURES
        assert took >= OPEN + 2 * ROUTE, "the open, then more than the usual deadline of lookups"
        nas = library_of(app).nas
        assert (nas.patience_granted, nas.patient, nas.timed_out) == (1, 0, 0)
        # Kept: the page comes at once now, and asks for nothing.
        t0 = time.monotonic()
        assert c.get(PAGE).status_code == 200
        assert time.monotonic() - t0 < ROUTE
        assert nas.patience_granted == 1


def test_a_page_of_an_open_archive_nothing_has_read_is_answered_too(
    tmp_path: Path, pool: ZimProcessPool
) -> None:
    """The archive is open already (the opener ahead of readers got to it), but no entry of it has
    been read: the page's lookups are as slow as after a first open, and the request waited for
    nothing. It answered 503 ``timeout`` at ROUTE."""
    app = _app(tmp_path, pool, _settings())
    zim = str(next((tmp_path / "wiki").rglob("*.zim")))
    assert pool.warm(zim) is not None
    with local_client(app) as c:
        t0 = time.monotonic()
        r = c.get(PAGE)
        took = time.monotonic() - t0
        assert r.status_code == 200, (r.status_code, r.text[:200], took)
        assert took >= 2 * ROUTE
        nas = library_of(app).nas
        assert (nas.patience_granted, nas.patient, nas.timed_out) == (1, 0, 0)


def test_a_read_that_hangs_after_the_open_is_answered_503_at_the_usual_deadline(
    tmp_path: Path, pool: ZimProcessPool
) -> None:
    """More time is for a page that makes its way, not for a share that stopped: lookups are
    answered, then one never is. 503 within the usual deadline of the last answer, and the place
    among the patient is free again."""
    hang = _picture_page(3) + '<img src="../I/hang.png">' + _picture_page(8, "q")
    app = _app(tmp_path, pool, _settings(), {"A/Stuck": hang})
    with local_client(app) as c:
        t0 = time.monotonic()
        r = c.get(document_href("wsp:wiki/A/Stuck"))
        took = time.monotonic() - t0
        assert r.status_code == 503, r.text[:200]
        assert r.headers["Retry-After"] == "5"
        # The open, the lookups before the hang (nine at most), then no longer than ROUTE (+ slack).
        assert OPEN <= took < OPEN + 9 * LOOKUP + ROUTE + 1.0, took
        nas = library_of(app).nas
        deadline = time.monotonic() + 5
        while nas.patient and time.monotonic() < deadline:
            time.sleep(0.05)
        assert nas.patient == 0
        assert c.get("/v1/health").status_code == 200


def test_a_page_whose_lookups_never_end_is_given_up_on(tmp_path: Path) -> None:
    """Bounded: the time given has an end however steadily the page goes on (200 pictures here,
    40 s of lookups; ``zim_cold_timeout_seconds`` 2)."""

    class Pool(SlowPool):
        open_seconds = 0.2

    pool = Pool(workers=1, max_open=4, timeout=READ, cold_timeout=2.0)
    app = _app(tmp_path, pool, _settings(zim_cold_timeout_seconds=2.0), {"A/Long": _picture_page(200, "q")})
    try:
        with local_client(app) as c:
            t0 = time.monotonic()
            r = c.get(document_href("wsp:wiki/A/Long"))
            took = time.monotonic() - t0
            assert r.status_code == 503, r.text[:200]
            assert r.json()["error"]["code"] == "timeout"
            assert took < 2.0 + ROUTE + 1.5, took  # the time given and the call's own, no more
            nas = library_of(app).nas
            assert nas.patient == 0, "given up on: the place is free though the thread still works"
    finally:
        pool.close()


def test_only_a_few_slow_pages_at_a_time_and_the_rest_of_the_library_answers(tmp_path: Path) -> None:
    """Three slow pages at once, a route pool of four threads of which two may be given more time:
    two pages are answered, the third is told to come back at the usual deadline, and health and
    another source's document answer at once meanwhile."""
    pool = SlowPool(workers=1, max_open=4, timeout=READ)
    pages = {f"A/P{n}": _picture_page(8, f"q{n}") for n in range(3)}
    app = _app(tmp_path, pool, _settings(), pages)

    async def scenario() -> None:
        async with local_async_client(app) as c:

            async def get(url: str, delay: float = 0.0) -> tuple[int, float]:
                await asyncio.sleep(delay)
                t0 = time.monotonic()
                r = await c.get(url)
                return r.status_code, time.monotonic() - t0

            slow = [get(document_href(f"wsp:wiki/A/P{n}")) for n in range(3)]
            quick = [get("/v1/health", 2.0), get("/v1/documents/wsp%3Arfc%2F9110", 2.0)]
            got = await asyncio.gather(*slow, *quick)
            assert sorted(status for status, _ in got[:3]) == [200, 200, 503], got
            assert all(took < OPEN + ROUTE + 1.0 for status, took in got[:3] if status == 503), got
            assert [status for status, _ in got[3:]] == [200, 200], got
            assert all(took < 1.0 for _, took in got[3:]), got
            nas = library_of(app).nas
            assert nas.patient == 0

    try:
        asyncio.run(scenario())
    finally:
        pool.close()


def test_no_more_time_for_a_slow_page_while_the_storage_does_not_answer(
    tmp_path: Path, pool: ZimProcessPool
) -> None:
    """729306f's rule holds for the page after the open as for the open: with the storage away
    nothing is waited for past the usual deadline."""
    app = _app(tmp_path, pool, _settings())
    zim = str(next((tmp_path / "wiki").rglob("*.zim")))
    assert pool.warm(zim) is not None
    lib = library_of(app)
    lib.storage.roots = (tmp_path / "share",)  # not there
    with local_client(app) as c:
        assert lib.storage.look() is False  # as the storage watch does, every 15 s
        t0 = time.monotonic()
        r = c.get(PAGE)
        took = time.monotonic() - t0
        assert r.status_code == 503, r.text[:200]
        assert ROUTE - 0.1 <= took < ROUTE + 0.6, took
        assert (lib.nas.patience_granted, lib.nas.patience_refused, lib.nas.patient) == (0, 1, 0)


# --- the pool's own rules, without archives ---


def _answered(after: float) -> Future[None]:
    future: Future[None] = Future()
    threading.Timer(after, future.set_result, [None]).start()
    return future


def test_time_is_kept_while_reads_are_answered_and_no_longer() -> None:
    """After the long wait the call's deadline is its own again, counted from the last read that was
    answered: a route that then stalls where no read is (a look at the share itself) is given up
    on ROUTE seconds after its last answer, inside the part that may wait as outside it."""

    def page(stall_inside: bool) -> None:
        with waiting_for_opens():
            wait_for(_answered(1.0), READ, 6.0)  # the archive opens
            for _ in range(10):  # a second of lookups: more than ROUTE, each answered
                wait_for(_answered(0.1), READ, 0.0, slow_for=6.0)
            if stall_inside:
                time.sleep(8)
        time.sleep(8)

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        try:
            for inside in (True, False):
                t0 = time.monotonic()
                with pytest.raises(ApiError) as caught:
                    await nas.run(lambda inside=inside: page(inside))
                took = time.monotonic() - t0
                assert (caught.value.status, caught.value.code) == (503, "timeout")
                assert 2.0 + ROUTE - 0.2 <= took < 2.0 + ROUTE + 1.5, (inside, took)
                assert nas.patient == 0
        finally:
            nas.close()

    asyncio.run(scenario())


def test_the_place_among_the_patient_is_held_for_the_page_and_given_back_after_it() -> None:
    """The cap counts the calls on more time, whichever part of it they are in: a second page is
    refused while the first is at its lookups, and given the time once the first has its page."""
    at_lookups = threading.Event()
    go_on = threading.Event()

    def first() -> None:
        with waiting_for_opens():
            wait_for(_answered(0.2), READ, 6.0)
            wait_for(_answered(0.05), READ, 0.0, slow_for=6.0)
            at_lookups.set()
            go_on.wait(5)
        # past the page: the place is free

    def second() -> None:
        with waiting_for_opens():
            wait_for(_answered(1.0), 0.2, 6.0)

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=3.0, name="nas", patient=1)
        try:
            one = asyncio.ensure_future(nas.run(first))
            await asyncio.to_thread(at_lookups.wait, 5)
            assert nas.patient == 1
            with pytest.raises(ApiError) as caught:
                await nas.run(second)
            assert (caught.value.status, caught.value.code) == (503, "timeout")
            assert nas.patience_refused == 1
            go_on.set()
            await one
            assert nas.patient == 0
            await nas.run(second)
            assert (nas.patience_granted, nas.patient) == (2, 0)
        finally:
            go_on.set()
            nas.close()

    asyncio.run(scenario())


def test_a_page_at_its_lookups_is_not_given_time_before_it_needs_it() -> None:
    """A page of an open archive asks for nothing while it is quick: the time is given when half
    the call's own is gone and reads are still being answered, so an ordinary page never holds a
    place among the patient."""

    def quick() -> None:
        with waiting_for_opens():
            for _ in range(3):
                wait_for(_answered(0.02), READ, 0.0, slow_for=6.0)

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=3.0, name="nas", patient=2)
        try:
            await nas.run(quick)
            assert (nas.patience_granted, nas.patience_refused, nas.patient) == (0, 0, 0)
        finally:
            nas.close()

    asyncio.run(scenario())


def test_a_share_that_answers_one_read_in_two_is_given_up_on_at_the_usual_deadline() -> None:
    """Review 2026-12-03: a picture's lookup that is not answered keeps the picture and the page goes
    on, so with every other read answered each answer bought the next hang, to the end of the time
    given (140 s in the server). One read not answered ends the time, for a page that waited for
    its archive and for a page of an open one; the place is free at once."""

    def page(cold: bool) -> None:
        with waiting_for_opens():
            if cold:
                wait_for(_answered(0.3), READ, 8.0)  # the archive opens
            for _ in range(12):
                wait_for(_answered(0.05), READ, 0.0, slow_for=8.0)
                never: Future[None] = Future()
                with contextlib.suppress(TimeoutError):  # as a picture's lookup that failed
                    wait_for(never, READ, 0.0, slow_for=8.0)

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        try:
            for cold in (True, False):
                t0 = time.monotonic()
                with pytest.raises(ApiError) as caught:
                    await nas.run(lambda cold=cold: page(cold))
                took = time.monotonic() - t0
                assert (caught.value.status, caught.value.code) == (503, "timeout")
                # Reads of 0.05 s and hangs of READ (0.6 s) in turn: without the rule, 8 s.
                assert took < (0.3 if cold else 0.0) + 2 * (READ + 0.05) + ROUTE + 1.0, (cold, took)
                assert nas.patient == 0
        finally:
            nas.close()

    asyncio.run(scenario())


def test_time_held_for_a_page_ends_when_the_storage_stops_answering() -> None:
    """729306f's rule for the page after the open: the watch says unreachable while a page is at its
    lookups (some still answered from memory), and the page is given up on at its usual deadline
    from then, not at the end of the time given."""
    ok = True

    def page() -> None:
        with waiting_for_opens():
            wait_for(_answered(0.3), READ, 8.0)
            for _ in range(60):
                wait_for(_answered(0.1), READ, 0.0, slow_for=8.0)

    async def scenario() -> None:
        nonlocal ok
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2, patient_if=lambda: ok)
        try:
            t0 = time.monotonic()
            waiting = asyncio.ensure_future(nas.run(page))
            await asyncio.sleep(2.0)
            assert (nas.patient, waiting.done()) == (1, False), "past the usual deadline, at its lookups"
            ok = False
            with pytest.raises(ApiError) as caught:
                await waiting
            assert (caught.value.status, caught.value.code) == (503, "timeout")
            assert time.monotonic() - t0 < 2.0 + ROUTE + 1.0
            assert nas.patient == 0
        finally:
            nas.close()

    asyncio.run(scenario())


def test_a_read_that_hung_before_the_page_does_not_pass_for_a_slow_page() -> None:
    """Review 2026-12-03: a lookup outside the part that may wait (another source's archive, asked
    whether it has the page) hung and was passed over; the page's first answered read then found
    half the call's time gone and was given more. Time lost to a hang is not a page making its way."""

    def page() -> None:
        never: Future[None] = Future()
        with contextlib.suppress(TimeoutError):
            wait_for(never, READ, 0.0, slow_for=8.0)
        with waiting_for_opens():
            for _ in range(60):
                wait_for(_answered(0.1), READ, 0.0, slow_for=8.0)

    async def scenario() -> None:
        nas = Offload(workers=4, queue=4, timeout=ROUTE, name="nas", patient=2)
        try:
            t0 = time.monotonic()
            with pytest.raises(ApiError) as caught:
                await nas.run(page)
            assert (caught.value.status, caught.value.code) == (503, "timeout")
            assert time.monotonic() - t0 < ROUTE + 0.5
            assert (nas.patience_granted, nas.patient) == (0, 0)
        finally:
            nas.close()

    asyncio.run(scenario())
