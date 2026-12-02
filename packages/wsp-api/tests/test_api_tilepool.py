"""Map-sheet tiles in a worker process: the queue, the deadline, the memory and disk limits."""

from __future__ import annotations

import asyncio
import io
import os
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import cast

import pytest
from PIL import Image, ImageDraw

from wsp_api import tilepool
from wsp_api.errors import ApiError
from wsp_api.tilepool import TileProcessPool
from wsp_api.tilerender import RenderFailed, TileJob

MIB = 1024 * 1024
RED, BLUE, GREEN = (200, 40, 40), (40, 60, 200), (40, 160, 40)


def run[T](make: Callable[[], Awaitable[T]]) -> T:
    async def go() -> T:
        return await make()

    return asyncio.run(go())


def number(pool: TileProcessPool, op: str, *args: object, file: str = "test") -> int:
    # Its own generous limit: starting a worker on a loaded machine is not what any test times.
    return int(run(lambda: pool.call(op, args, file, timeout=30.0)))


@pytest.fixture
def sheet(tmp_path: Path) -> Path:
    """A real one-page PDF, 1000 by 800 points: red on the left half, blue on the right, green
    across the bottom quarter."""
    img = Image.new("RGB", (1000, 800), RED)
    ImageDraw.Draw(img).rectangle((500, 0, 1000, 800), fill=BLUE)
    ImageDraw.Draw(img).rectangle((0, 600, 1000, 800), fill=GREEN)  # the bottom quarter
    out = tmp_path / "sheet.pdf"
    img.save(out, resolution=72.0)
    return out


@pytest.fixture
def pool() -> Iterator[TileProcessPool]:
    p = TileProcessPool(queue=3, timeout=10.0, memory_bytes=1024 * MIB, test_ops=True)
    yield p
    p.close()


def near(got: object, want: tuple[int, int, int]) -> bool:
    pixel = cast(tuple[int, int, int], got)
    return all(abs(a - b) <= 24 for a, b in zip(pixel, want, strict=True))


def test_a_tile_is_made_in_another_process_exactly_where_the_job_says(
    pool: TileProcessPool, sheet: Path
) -> None:
    assert number(pool, "ping") != os.getpid()
    info = run(lambda: pool.info(sheet, "k1"))
    assert (info.pages, info.width, info.height) == (1, 1000.0, 800.0)
    # The page at 8 px/pt is 8000 by 6400; the tile whose left edge is 3584 holds the colours' border
    # (x = 4000) 416 pixels in.
    job = TileJob("pdf", str(sheet), 8000, 6400, 3584, 1024, 512, 512, "k1")
    tile = Image.open(io.BytesIO(run(lambda: pool.tile(job)))).convert("RGB")
    assert tile.size == (512, 512)
    assert near(tile.getpixel((400, 250)), RED)
    assert near(tile.getpixel((432, 250)), BLUE)
    # The last tile of a level is as narrow as the job says, to the pixel.
    edge = TileJob("pdf", str(sheet), 2000, 1600, 1536, 1536, 464, 64, "k1")
    assert Image.open(io.BytesIO(run(lambda: pool.tile(edge)))).size == (464, 64)


def test_a_job_larger_than_a_tile_is_refused_by_the_worker_itself(pool: TileProcessPool, sheet: Path) -> None:
    for job in [
        TileJob("pdf", str(sheet), 8000, 6400, 0, 0, 8000, 6400, "k1"),  # the whole sheet
        TileJob("pdf", str(sheet), 8000, 6400, 0, 0, 513, 512, "k1"),
        TileJob("pdf", str(sheet), 40_000, 6400, 0, 0, 512, 512, "k1"),  # a level past the side limit
        TileJob("pdf", str(sheet), 8000, 6400, 7900, 0, 512, 512, "k1"),  # past the edge
    ]:
        with pytest.raises(RenderFailed):
            run(lambda job=job: pool.tile(job))
    with pytest.raises(RenderFailed):  # not a PDF at all
        run(lambda: pool.tile(TileJob("pdf", __file__, 8000, 6400, 0, 0, 512, 512, "k2")))
    assert pool.stats()["deaths"] == 0  # refusals, not crashes


def test_beyond_the_queue_a_request_is_refused_at_once(pool: TileProcessPool) -> None:
    async def burst() -> tuple[list[object], float]:
        asks = [asyncio.ensure_future(pool.call("_sleep", (0.4, i), "f")) for i in range(3)]
        await asyncio.sleep(0.05)
        began = time.monotonic()
        refused: list[object] = []
        for i in range(3, 6):
            try:
                await pool.call("_sleep", (0.4, i), "f")
            except ApiError as exc:
                refused.append((exc.status, exc.code, exc.retry_after))
        took = time.monotonic() - began
        await asyncio.gather(*asks)
        return refused, took

    refused, took = run(burst)
    assert refused == [(503, "busy", "5")] * 3
    assert took < 0.2  # refused without waiting for the three that were admitted
    assert pool.stats()["shed"] == 3
    assert pool.stats()["pending"] == 0


def test_identical_requests_in_flight_share_one_answer(pool: TileProcessPool) -> None:
    async def twice() -> list[bytes]:
        return list(await asyncio.gather(*(pool.call("_sleep", (0.2, "same"), "f") for _ in range(8))))

    before = number(pool, "ping")
    assert run(twice) == [b""] * 8  # eight askers, a queue of three: one request
    assert pool.stats()["shed"] == 0
    assert number(pool, "ping") == before


def test_a_request_past_its_deadline_ends_the_worker_and_the_next_one_gets_a_new_one(sheet: Path) -> None:
    pool = TileProcessPool(queue=4, timeout=0.5, test_ops=True)
    try:
        first = number(pool, "ping")

        async def stuck() -> list[object]:
            asks = [pool.call("_sleep", (30,), "stuck.pdf"), pool.call("ping", ("behind",), "other.pdf")]
            return list(await asyncio.gather(*asks, return_exceptions=True))

        began = time.monotonic()
        answers = run(stuck)
        assert time.monotonic() - began < 5
        for a in answers:  # the one that was stuck, and the one waiting behind it
            assert isinstance(a, ApiError)
            assert a.status == 503
            assert a.retry_after == "5"
        assert pool.stats()["deaths"] == 1
        assert number(pool, "ping") not in (first, os.getpid())
        assert run(lambda: pool.info(sheet, "k1")).pages == 1
    finally:
        pool.close()


def test_the_worker_cannot_take_more_memory_than_its_limit(sheet: Path) -> None:
    pool = TileProcessPool(queue=4, timeout=20.0, memory_bytes=512 * MIB, test_ops=True)
    try:
        first = number(pool, "ping")
        assert number(pool, "_alloc", 64 * MIB) == 64 * MIB  # within the limit: held
        with pytest.raises(ApiError) as refused:
            number(pool, "_alloc", 1024 * MIB)
        assert refused.value.status == 503
        # The worker that hit its limit is gone; the API process went nowhere, and tiles go on.
        deadline = time.monotonic() + 5
        while pool.stats()["pid"] is not None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert pool.stats()["pid"] is None
        assert number(pool, "ping") != first
        job = TileJob("pdf", str(sheet), 8000, 6400, 3584, 1024, 512, 512, "k1")
        assert Image.open(io.BytesIO(run(lambda: pool.tile(job)))).size == (512, 512)
    finally:
        pool.close()


def test_rendering_every_level_of_a_sheet_stays_far_below_the_limit(tmp_path: Path) -> None:
    """A sheet as large as a real one (40 megapixels in one image, the worst case: every tile
    decodes all of it), every level above the preview, tile by tile: the worker's peak memory."""
    img = Image.effect_noise((7200, 5600), 40).convert("RGB")
    path = tmp_path / "big.pdf"
    img.save(path, resolution=288.0, quality=60)  # 1800 by 1400 points
    del img
    pool = TileProcessPool(queue=4, timeout=60.0, memory_bytes=1024 * MIB)
    try:
        made = 0
        for level in ((14400, 11200), (7200, 5600), (3600, 2800)):
            for left in range(0, level[0], 512 * 9):
                for top in range(0, level[1], 512 * 9):
                    w, h = min(512, level[0] - left), min(512, level[1] - top)
                    job = TileJob("pdf", str(path), level[0], level[1], left, top, w, h, "big")
                    tile = Image.open(io.BytesIO(run(lambda job=job: pool.tile(job))))
                    assert tile.size == (w, h)
                    made += 1
        assert made >= 12
        pid = pool.stats()["pid"]
        status = Path(f"/proc/{pid}/status").read_text()
        peak_kb = int(next(line for line in status.splitlines() if line.startswith("VmHWM")).split()[1])
        assert peak_kb < 450 * 1024, f"the worker peaked at {peak_kb // 1024} MB"
        assert pool.stats()["deaths"] == 0
    finally:
        pool.close()


def test_the_worker_cannot_write_a_file(pool: TileProcessPool, tmp_path: Path) -> None:
    target = tmp_path / "written-by-the-worker"
    with pytest.raises(RuntimeError, match="OSError"):
        run(lambda: pool.call("_write", (str(target),), "f"))
    assert not target.exists() or target.stat().st_size == 0
    assert number(pool, "ping") > 0  # refused, and still there


def test_a_file_that_keeps_ending_the_worker_is_refused_for_a_while(
    sheet: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tilepool, "RESTART_BURST", 100)  # the pause after many restarts is not this test's
    pool = TileProcessPool(queue=4, timeout=0.3, test_ops=True)
    try:
        kills = int(tilepool.STRIKES / tilepool.SLOW)  # running out of time counts half
        for i in range(kills):
            with pytest.raises(ApiError):
                run(lambda i=i: pool.call("_sleep", (30, i), "bad.pdf"))
            if i == tilepool.STRIKES - 1:  # three of them are not enough: a slow share does that
                assert number(pool, "ping", "not refused yet", file="bad.pdf") > 0
        assert pool.stats()["deaths"] == kills
        began = time.monotonic()
        with pytest.raises(ApiError) as refused:
            run(lambda: pool.call("_sleep", (30, "again"), "bad.pdf"))
        assert time.monotonic() - began < 0.2  # refused without starting anything
        assert refused.value.status == 503
        assert pool.stats()["deaths"] == kills
        assert run(lambda: pool.info(sheet, "k1")).pages == 1  # another file is served
    finally:
        pool.close()


def test_an_idle_worker_is_replaced_after_its_share_of_requests() -> None:
    pool = TileProcessPool(queue=4, recycle_after=3, test_ops=True)
    try:
        pids = [number(pool, "ping", i) for i in range(7)]
        assert pids[0] == pids[1] == pids[2]
        assert pids[3] == pids[4] == pids[5] != pids[0]
        assert pids[6] not in pids[:6]
        assert pool.stats()["deaths"] == 0  # replaced, not died
    finally:
        pool.close()


def test_a_closed_pool_answers_unavailable_and_leaves_no_process() -> None:
    pool = TileProcessPool(queue=4, test_ops=True)
    pid = number(pool, "ping")
    pool.close()
    with pytest.raises(ApiError) as refused:
        number(pool, "ping")
    assert (refused.value.status, refused.value.code) == (503, "unavailable")
    deadline = time.monotonic() + 5
    while Path(f"/proc/{pid}").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not Path(f"/proc/{pid}").exists()


def test_the_file_that_ran_out_of_memory_is_the_one_refused_not_the_one_waiting_behind(sheet: Path) -> None:
    pool = TileProcessPool(queue=4, timeout=20.0, memory_bytes=512 * MIB, test_ops=True)
    try:

        async def hostile_then_innocent(i: int) -> list[object]:
            asks = [
                pool.call("_alloc", (1024 * MIB, i), "hostile.pdf"),
                pool.call("ping", (i,), "innocent.pdf"),
            ]
            return list(await asyncio.gather(*asks, return_exceptions=True))

        for i in range(tilepool.STRIKES):
            first, _second = run(lambda i=i: hostile_then_innocent(i))
            assert isinstance(first, ApiError)
            deadline = time.monotonic() + 5
            while pool.stats()["pid"] is not None and time.monotonic() < deadline:
                time.sleep(0.02)  # the worker that hit its limit ends by itself
        with pytest.raises(ApiError) as refused:
            run(lambda: pool.call("ping", ("again",), "hostile.pdf"))
        assert refused.value.code == "unavailable"
        assert number(pool, "ping", "still served", file="innocent.pdf") > 0
    finally:
        pool.close()


def test_a_request_that_waited_behind_a_slow_open_gives_up_without_ending_the_worker() -> None:
    pool = TileProcessPool(queue=4, timeout=0.5, open_timeout=30.0, test_ops=True)
    try:
        pid = number(pool, "ping")

        async def slow_open_and_a_tile_behind() -> tuple[object, object]:
            slow = asyncio.ensure_future(pool.call("_sleep", (2.0,), "slow-open.pdf", timeout=30.0))
            await asyncio.sleep(0.05)
            try:
                behind: object = await pool.call("ping", ("behind",), "other.pdf")
            except ApiError as exc:
                behind = exc
            return await slow, behind

        slow, behind = run(slow_open_and_a_tile_behind)
        assert slow == b""  # the open went on to its end
        assert isinstance(behind, ApiError)  # the one behind it waited its half second and gave up
        assert (behind.status, behind.code) == (503, "timeout")
        assert pool.stats()["deaths"] == 0
        assert number(pool, "ping", "after") == pid  # the same worker: it did nothing wrong
        assert number(pool, "ping", "x", file="slow-open.pdf") == pid  # and no file was struck
    finally:
        pool.close()


def test_a_stuck_worker_is_ended_even_when_every_caller_is_refused_at_once() -> None:
    pool = TileProcessPool(queue=1, timeout=1.5, test_ops=True)
    try:
        pid = number(pool, "ping")

        async def stuck_and_gone() -> None:
            ask = asyncio.ensure_future(pool.call("_sleep", (60,), "stuck.pdf"))
            await asyncio.sleep(0.05)
            ask.cancel()  # its reader left; nobody waits for it any more

        run(stuck_and_gone)
        with pytest.raises(ApiError) as full:  # the queue of one is held by the stuck request
            run(lambda: pool.call("ping", ("early",), "f"))
        assert full.value.code == "busy"
        time.sleep(1.7)  # past the stuck request's own limit
        assert number(pool, "ping", "late") != pid  # the next request found it stuck and replaced it
    finally:
        pool.close()


def test_an_answer_no_worker_of_ours_sends_ends_that_worker_and_nothing_hangs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """What comes back from a process that parsed a hostile file is data: a short or senseless
    answer must not stop the thread that reads the answers."""
    fake = tmp_path / "fake.py"
    fake.write_text(
        "import sys\n"
        "from multiprocessing.connection import Connection\n"
        "fd_in, fd_out = (int(a.split('=')[1]) for a in sys.argv[1:3])\n"
        "inbox, out = Connection(fd_in, writable=False), Connection(fd_out, readable=False)\n"
        "inbox.recv_bytes()\n"
        "out.send_bytes(b'')\n"  # shorter than the header
        "inbox.recv_bytes()\n"
    )
    pool = TileProcessPool(queue=4, timeout=20.0, test_ops=True)
    real = pool._command  # pyright: ignore[reportPrivateUsage]

    def fake_command(fd_in: int, fd_out: int) -> list[str]:
        return [real(fd_in, fd_out)[0], str(fake), f"--fd-in={fd_in}", f"--fd-out={fd_out}"]

    monkeypatch.setattr(pool, "_command", fake_command)
    try:
        began = time.monotonic()
        with pytest.raises(ApiError) as refused:
            run(lambda: pool.call("ping", (), "f"))
        assert time.monotonic() - began < 10  # answered when the worker was dropped, not at the deadline
        assert (refused.value.status, refused.value.code) == (503, "unavailable")
        monkeypatch.undo()
        assert number(pool, "ping") > 0  # a real worker takes over
    finally:
        pool.close()


def test_a_preview_is_drawn_in_the_worker_in_bands(pool: TileProcessPool, sheet: Path) -> None:
    preview = Image.open(io.BytesIO(run(lambda: pool.preview(sheet, "k1")))).convert("RGB")
    assert preview.size == (2000, 1600)
    assert near(preview.getpixel((500, 800)), RED)
    assert near(preview.getpixel((1500, 800)), BLUE)
    # Thirteen bands, drawn one by one, are one picture: down every row of a column the red turns
    # green once, where the page does (y 600 of 800 points: row 1200), and no band is out of place.
    rows = [near(preview.getpixel((500, y)), RED) for y in range(1600)]
    assert rows == sorted(rows, reverse=True)
    assert 1190 <= sum(rows) <= 1210
    assert all(near(preview.getpixel((500, y)), GREEN) for y in range(1210, 1600))
    # The sheet stays open in the worker: the tile that follows does not read the file again.
    sheet.unlink()
    job = TileJob("pdf", str(sheet), 8000, 6400, 3584, 1024, 512, 512, "k1")
    assert Image.open(io.BytesIO(run(lambda: pool.tile(job)))).size == (512, 512)


def test_a_worker_whose_api_is_gone_ends_by_itself_even_in_the_middle_of_a_request(tmp_path: Path) -> None:
    import subprocess
    import sys

    script = tmp_path / "parent.py"
    script.write_text(
        "import asyncio, os, sys\n"
        "from wsp_api.tilepool import TileProcessPool\n"
        "pool = TileProcessPool(queue=4, test_ops=True)\n"
        "async def go():\n"
        "    pid = int(await pool.call('ping', (), 'f', timeout=30))\n"
        "    pool.submit('_sleep', (60,), 'f')\n"
        "    await asyncio.sleep(0.2)\n"
        "    print(pid, flush=True)\n"
        "    os._exit(0)\n"  # the API dies without closing anything
        "asyncio.run(go())\n"
    )
    out = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, timeout=60, check=True
    )
    pid = int(out.stdout.strip())
    deadline = time.monotonic() + 10
    while Path(f"/proc/{pid}").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not Path(f"/proc/{pid}").exists()  # it was asleep in a request for a minute


def test_a_worker_stuck_on_a_request_nobody_waits_for_is_ended_when_its_limit_is_up() -> None:
    """The stuck request's own reader has a long limit; the one behind gives up early, when the
    worker is not yet overdue. Nobody else comes: the pool must still end the worker in time."""
    pool = TileProcessPool(queue=4, timeout=0.3, test_ops=True)
    try:
        pid = number(pool, "ping")

        async def go() -> object:
            stuck = asyncio.ensure_future(pool.call("_sleep", (60,), "stuck.pdf", timeout=1.5))
            await asyncio.sleep(0.05)
            with pytest.raises(ApiError, match="in time"):
                await pool.call("ping", ("behind",), "other.pdf")  # gives up after 0.3 s
            stuck.cancel()  # and the stuck one's reader leaves too
            return None

        run(go)
        assert pool.stats()["deaths"] == 0  # not yet overdue when the last caller left
        deadline = time.monotonic() + 10
        while pool.stats()["deaths"] == 0 and time.monotonic() < deadline:
            time.sleep(0.05)  # no request is made meanwhile
        assert pool.stats()["deaths"] == 1
        assert pool.stats()["pending"] == 0
        assert number(pool, "ping", "after") != pid
    finally:
        pool.close()
