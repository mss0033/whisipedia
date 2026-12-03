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


# --- verification of D1b (2026-12-03): the longer patience must not starve the rest of the API ---

_MAPS = "usgs-historical-topo"
_MAPS_GEN = "2026-10-11.ct"
SONG = bytes(range(256)) * 13


def _library_app(tmp_path: Path, pool: ZimProcessPool, settings: ApiSettings, cold: int = 4) -> Any:
    """``cold`` Kiwix sources ``cold0``.. of one archive each (``A/Page``: PICTURES pictures; ``A/Long``:
    60), one more, ``open``, with a short page and a recording, and a one-page map sheet in a maps
    source: every kind of route that reads the share through the route pool."""
    from PIL import Image

    from wsp_api.testing.fakes import InMemoryDocumentStore
    from wsp_core.ids import content_hash, make_doc_id
    from wsp_core.model import DocRecord, SourceSpec, SourceStatus, Tier

    base = sample_services()
    vault = InMemoryVault(root=tmp_path)
    kiwix = next(s for s in SAMPLE_SOURCES if s.adapter == "kiwix-opds")
    specs: list[SourceSpec] = []
    for name in [*(f"cold{n}" for n in range(cold)), "open"]:
        rel = f"upstream/{name}_2026-09.zim"
        items: list[tuple[str, str, str | bytes]] = [
            ("A/Page", "text/html", _picture_page(PICTURES)),
            ("A/Long", "text/html", _picture_page(60, "q")),
            ("A/Quick", "text/html", "<title>Quick</title><p>hi</p>"),
            ("media/song.mp3", "audio/mpeg", SONG),
        ]
        items += [(f"I/p{i}.png", "image/png", b"\x89PNG") for i in range(PICTURES)]
        items += [(f"I/q{i}.png", "image/png", b"\x89PNG") for i in range(60)]
        write_zim(tmp_path / name / SAMPLE_GEN_2 / rel, name, items, [])
        art = Artifact(name, SAMPLE_GEN_2, PurePosixPath(rel), 1, "s" * 64, "b" * 64)
        vault.add(Generation(name, SAMPLE_GEN_2, GenerationStatus.SEALED, artifacts=(art,)), promote=True)
        specs.append(replace(kiwix, id=name, name=name))
    sheet_dir = tmp_path / _MAPS / _MAPS_GEN / "upstream"
    sheet_dir.mkdir(parents=True)
    Image.new("RGB", (1500, 1100), (200, 40, 40)).save(sheet_dir / "sheet.pdf", resolution=72.0)
    docs = base.documents
    assert isinstance(docs, InMemoryDocumentStore)
    text = "USGS 1:62,500 Sandisfield, CT 1907"
    docs.put(
        _MAPS_GEN,
        DocRecord(
            doc_id=make_doc_id(_MAPS, "sheet"),
            source_id=_MAPS,
            native_id="sheet",
            title="Sheet",
            lang="en",
            license="LicenseRef-US-Gov-PD",
            text=text,
            content_hash=content_hash(text),
            html_ref=f"file:{_MAPS_GEN}/upstream/sheet.pdf",
        ),
    )
    maps = SourceSpec(
        id=_MAPS,
        name="USGS Historical Topographic Map Collection",
        tier=Tier.T2,
        status=SourceStatus.ACTIVE,
        license="LicenseRef-US-Gov-PD",
        legal_basis="public-domain",
        domain=("geography", "maps"),
    )
    services = replace(base, vault=cast(Vault, vault), sources=(*base.sources, *specs, maps))
    services = replace(services, assets=ZimAssetStore(services.vault, pool))
    return create_app(services, settings)


def _zim_of(tmp_path: Path, name: str) -> str:
    return str(next((tmp_path / name).rglob("*.zim")))


def test_cold_pages_of_many_archives_leave_every_other_route_its_threads(tmp_path: Path) -> None:
    """Four pages of four archives that are not open, asked for at once, a route pool of four
    threads: two are given the time (half the pool) and keep it through the page; the other two
    are told to come back after one read's time. While the two build their pages (open 1.5 s,
    lookups 2.7 s), health, a search, a page and a recording (a range) of an archive that is open,
    a map sheet's pyramid and a tile are each answered in their usual time, and a third slow page
    (an archive open by now, unread) is refused more time: the cap holds for the whole page.

    (A page given up on is still built in its thread, as before the time was kept: the threads a
    slow page holds are the same with and without it. What the time given changes is who is
    answered, so the one late page here comes after the other routes, not with them.)"""
    from urllib.parse import quote

    pool = SlowPool(workers=1, max_open=8, timeout=READ)
    app = _library_app(tmp_path, pool, _settings(cache_dir=tmp_path / "cache"))
    assert pool.warm(_zim_of(tmp_path, "open")) is not None
    nas = library_of(app).nas
    sheet = f"/v1/files/{quote('wsp:' + _MAPS + '/sheet', safe='')}"
    asset = f"/v1/assets/open/{SAMPLE_GEN_2}/media/song.mp3"

    async def scenario() -> None:
        async with local_async_client(app) as c:
            r = await c.get(sheet + "/tiles.json")  # the tile worker is up, as in a server that served one
            assert r.status_code == 200, r.text
            template = r.json()["url_template"]
            tile = template.replace("{z}", "0").replace("{x}", "0").replace("{y}", "0")

            async def get(url: str, delay: float = 0.0, **kw: Any) -> tuple[int, float, str]:
                await asyncio.sleep(delay)
                t0 = time.monotonic()
                r = await c.get(url, **kw)
                code = r.json()["error"]["code"] if r.status_code == 503 else ""
                return r.status_code, time.monotonic() - t0, code

            patient_at_lookups: list[int] = []

            async def look() -> None:
                await asyncio.sleep(OPEN + 1.0)  # both pages are at their lookups
                patient_at_lookups.append(nas.patient)

            cold = [get(document_href(f"wsp:cold{n}/A/Page")) for n in range(4)]
            others = [
                get(url, delay, **kw)
                for delay in (1.0, OPEN + 0.8)  # while the archives open, and while the pages are built
                for url, kw in [
                    ("/v1/health", {}),
                    ("/v1/search?q=http&limit=3", {}),
                    (document_href("wsp:open/A/Quick"), {}),
                    (asset, {"headers": {"Range": "bytes=100-199"}}),
                    (sheet + "/tiles.json", {}),
                    (tile, {}),
                ]
            ]
            # cold2 is open by now (its refused request started the open), and unread.
            third = [get(document_href("wsp:cold2/A/Long"), OPEN + 1.4)]
            watch = asyncio.ensure_future(look())
            got = await asyncio.gather(*cold, *others, *third)
            await watch
            first, rest, late = got[:4], got[4:16], got[16:17]
            assert sorted(s for s, _, _ in first) == [200, 200, 503, 503], first
            assert all(took < READ + 0.6 for s, took, _ in first if s == 503), first
            assert all(took >= OPEN + 2 * ROUTE for s, took, _ in first if s == 200), first
            assert patient_at_lookups == [2], "half the pool, through the page"
            assert [s for s, _, _ in rest] == [200, 200, 200, 206, 200, 200] * 2, rest
            assert all(took < ROUTE for _, took, _ in rest), rest
            assert [(s, code) for s, _, code in late] == [(503, "timeout")], late
            assert all(took < ROUTE + 0.6 for _, took, _ in late), late
            deadline = time.monotonic() + 20  # the late page is built to its end in its thread
            while nas.admitted and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert (nas.patience_granted, nas.patience_refused) == (2, 3)
            assert (nas.patient, nas.admitted) == (0, 0)

    try:
        asyncio.run(scenario())
    finally:
        library_of(app).close()
        pool.close()


@pytest.mark.parametrize("phase", ["opening", "lookups"])
def test_a_storage_that_goes_away_ends_a_first_read_at_once_whatever_it_was_given(
    tmp_path: Path, phase: str
) -> None:
    """729306f's rule over the whole of the time given: the share goes away (the watch says so)
    while the request waits for its archive to open, or while its page is at its lookups. Either
    way it is answered 503 within the usual deadline of that moment: never at the end of the time
    given (120 s + 20 s in the server; 6 s of open or 6 s of lookups here)."""

    class Pool(SlowPool):
        open_seconds = 6.0 if phase == "opening" else OPEN

    pool = Pool(workers=1, max_open=8, timeout=READ)
    app = _library_app(tmp_path, pool, _settings(), cold=1)
    lib = library_of(app)
    lib.storage.roots = (tmp_path,)
    away_at = 0.5 if phase == "opening" else OPEN + 1.0

    async def scenario() -> None:
        async with local_async_client(app) as c:
            assert lib.storage.look() is True
            t0 = time.monotonic()
            request = asyncio.ensure_future(c.get(document_href("wsp:cold0/A/Long")))
            await asyncio.sleep(away_at)
            assert (lib.nas.patient, request.done()) == (1, False), "given the time, and using it"
            lib.storage.roots = (tmp_path / "gone",)
            assert lib.storage.look() is False  # as the storage watch does, every 15 s
            r = await request
            took = time.monotonic() - t0
            assert r.status_code == 503, r.text[:200]
            assert r.headers["Retry-After"] == "5"
            # One look a second at the storage (GONE_EVERY), then what is left of the usual deadline.
            assert took < away_at + 1.0 + ROUTE + 0.5, took
            assert lib.nas.patient == 0
            r = await c.get("/v1/health")
            assert (r.status_code, r.json()["storage"]) == (200, "unreachable")

    try:
        asyncio.run(scenario())
    finally:
        lib.close()
        pool.close()


def test_a_reader_who_leaves_while_the_page_is_built_gives_the_place_back(tmp_path: Path) -> None:
    """The archive is open and the page is at its lookups, on the time it was given: the reader
    closes the connection. The place among the patient is free within a look (a second), not
    when the page is done, and the thread when its build is."""
    pool = SlowPool(workers=1, max_open=8, timeout=READ)
    app = _library_app(tmp_path, pool, _settings(), cold=1)
    nas = library_of(app).nas
    href = document_href("wsp:cold0/A/Long")  # 60 pictures: 12 s of lookups

    async def scenario() -> None:
        left = asyncio.Event()
        asked = 0

        async def receive() -> dict[str, Any]:
            nonlocal asked
            asked += 1
            if asked == 1:
                return {"type": "http.request", "body": b"", "more_body": False}
            await left.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            pass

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
        request = asyncio.ensure_future(app(scope, receive, send))
        await asyncio.sleep(OPEN + 2 * ROUTE)  # past the open and the usual deadline: at its lookups
        assert (nas.patient, nas.left, request.done()) == (1, 0, False)
        left.set()
        t0 = time.monotonic()
        while nas.patient:
            assert time.monotonic() - t0 < 2.0, "the place among the patient is given back"
            await asyncio.sleep(0.02)
        await request
        assert time.monotonic() - t0 < 2.0
        assert nas.left == 1
        async with local_async_client(app) as c:  # and another reader is given the time meanwhile
            r = await c.get(document_href("wsp:cold0/A/Page"))
            assert r.status_code == 200, r.text[:200]

    try:
        asyncio.run(scenario())
    finally:
        library_of(app).close()
        pool.close()


def test_the_opener_at_the_start_and_a_reader_wait_on_one_open_in_the_archives_own_worker(
    tmp_path: Path,
) -> None:
    """The archives opened at the start are opened through the reader's pool: in the worker that
    owns the file, never in the server's process, and a reader who asks for a page of one meanwhile
    waits for what is left of that open, not for an open of their own."""
    pool = SlowPool(workers=2, max_open=8, timeout=READ)
    app = _library_app(tmp_path, pool, _settings(), cold=1)
    zim = library_of(app).zim
    assert zim is not None
    file = _zim_of(tmp_path, "cold0")
    opened: list[bool | None] = []
    opener = threading.Thread(target=lambda: opened.append(zim.open_landing("cold0", SAMPLE_GEN_2)))
    try:
        with local_client(app) as c:
            opener.start()
            time.sleep(1.0)
            t0 = time.monotonic()
            r = c.get(document_href("wsp:cold0/A/Quick"))
            took = time.monotonic() - t0
            assert r.status_code == 200, r.text[:200]
            assert took < OPEN - 0.1, "what was left of the opener's open (0.5 s) and the page's reads"
            opener.join(5)
            assert opened == [True]
            stats = pool.stats()
            owner = pool.worker_for(file)
            assert cast(list[int], stats["opened"])[owner] == 1
            workers = cast(list[dict[str, Any]], stats["workers"])
            assert workers[owner]["deaths"] == 0
            assert workers[1 - owner]["pid"] is None, "no other worker was started for it"
    finally:
        library_of(app).close()
        pool.close()


def test_an_open_under_way_at_the_start_ends_at_once_when_the_server_stops(tmp_path: Path) -> None:
    """A restart while the first archives are being opened: the reader is closed under the opener,
    whose open ends there and then (it waits up to 15 minutes for one otherwise)."""

    class Pool(SlowPool):
        open_seconds = 20.0

    pool = Pool(workers=1, max_open=8, timeout=READ)
    app = _library_app(tmp_path, pool, _settings(), cold=1)
    zim = library_of(app).zim
    assert zim is not None
    opened: list[bool | None] = []
    opener = threading.Thread(
        target=lambda: opened.append(zim.open_landing("cold0", SAMPLE_GEN_2)), daemon=True
    )
    opener.start()
    time.sleep(0.5)
    t0 = time.monotonic()
    library_of(app).close()
    opener.join(5)
    assert not opener.is_alive()
    assert time.monotonic() - t0 < 4.0, "the worker is given two seconds, then killed"
    assert opened == [False]
