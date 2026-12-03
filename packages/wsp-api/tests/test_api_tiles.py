"""Deep zoom for a stored map sheet: the pyramid's arithmetic and the tile routes."""

from __future__ import annotations

import asyncio
import io
import math
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import quote

import httpx
import pytest
from PIL import Image, ImageDraw

from wsp_api import ApiSettings, Services, create_app, tilerender, tileroutes
from wsp_api.testing import local_async_client, local_client
from wsp_api.testing.fakes import InMemoryDocumentStore, InMemoryVault, sample_services
from wsp_api.tilerender import RenderFailed, TileJob, checked
from wsp_api.tiles import MAX_SIDE, TILE, Box, NoPyramid, Pyramid
from wsp_core.ids import content_hash, make_doc_id
from wsp_core.model import DocRecord, SourceSpec, SourceStatus, Tier

MAPS = "usgs-historical-topo"
BOOKS = "gutenberg"
GEN = "2026-10-11.ct"
# The sheet: 1500 by 1100 points (about 21 by 15 inches), four coloured quarters and a black dot.
SHEET_PT = (1500, 1100)
QUARTERS = {"nw": (200, 40, 40), "ne": (40, 160, 40), "sw": (40, 60, 200), "se": (220, 200, 60)}


# --- the arithmetic ---


def test_a_sheet_page_gets_the_scans_detail_within_the_side_limit() -> None:
    p = Pyramid.for_page(1179, 1431)  # CT Sandisfield 1907: 16.4 by 19.9 inches
    assert (p.width, p.height, p.scale) == (9432, 11448, 8)
    assert p.levels == 6  # 512 << 5 covers 11448
    assert [p.size(z) for z in range(p.levels)] == [
        (295, 358),
        (590, 716),
        (1179, 1431),
        (2358, 2862),
        (4716, 5724),
        (9432, 11448),
    ]
    big = Pyramid.for_page(4000, 2000)  # 55 inches: 8 px/pt would be 32,000 a side
    assert (big.scale, big.width) == (4, 16000)
    assert max(Pyramid.for_page(MAX_SIDE, 100).size(Pyramid.for_page(MAX_SIDE, 100).levels - 1)) == MAX_SIDE


@pytest.mark.parametrize(
    "size",
    [(0, 500), (500, 0), (-1, 500), (10, 500), (MAX_SIDE + 1, 500), (math.nan, 500), (500, math.inf)],
)
def test_a_page_that_is_no_sheet_has_no_pyramid(size: tuple[float, float]) -> None:
    with pytest.raises(NoPyramid):
        Pyramid.for_page(*size)


def test_tiles_cover_each_level_exactly_and_nothing_else() -> None:
    p = Pyramid.for_page(1179, 1431)
    for z in range(p.levels):
        w, h = p.size(z)
        cols, rows = -(-w // TILE), -(-h // TILE)
        area = 0
        for x in range(cols):
            for y in range(rows):
                box = p.box(z, x, y)
                assert box is not None
                assert 0 < box.width <= TILE
                assert 0 < box.height <= TILE
                assert (box.left, box.top) == (x * TILE, y * TILE)
                area += box.width * box.height
        assert area == w * h
        assert p.box(z, cols, 0) is None
        assert p.box(z, 0, rows) is None
    assert p.box(0, 0, 0) == Box(0, 0, 295, 358)
    assert p.box(5, 18, 22) == Box(9216, 11264, 216, 184)  # the last tile is as narrow as the level
    assert p.box(p.levels, 0, 0) is None
    assert p.box(-1, 0, 0) is None
    assert p.box(0, -1, 0) is None
    assert p.box(0, 0, -1) is None


def test_levels_up_to_the_preview_are_the_ones_cut_from_it() -> None:
    p = Pyramid.for_page(1179, 1431)
    assert p.cut_levels(2000) == 3  # 358, 716 and 1431 on the long side; 2862 and up are rendered
    assert p.cut_levels(100) == 1  # the smallest level is cut whatever the preview
    assert p.cut_levels(10**6) == p.levels
    # From an inch a side up, the smallest level is never larger than the preview (4 px/pt at most).
    for side in (72, 100, 127, 128, 500, 2000, 14400):
        small = Pyramid.for_page(side, side)
        assert max(small.size(0)) <= min(2000, side * 4)


def test_a_job_that_is_not_one_tile_inside_its_level_is_refused() -> None:
    ok = TileJob("cut", "x.jpg", 1000, 800, 512, 512, 488, 288)
    assert checked(ok) is ok
    for bad in [
        TileJob("cut", "x.jpg", 1000, 800, 0, 0, 1000, 800),  # the whole level
        TileJob("cut", "x.jpg", 1000, 800, 0, 0, TILE + 1, TILE),
        TileJob("cut", "x.jpg", 1000, 800, 0, 0, TILE, TILE + 1),
        TileJob("cut", "x.jpg", 1000, 800, 600, 0, TILE, 100),  # past the right edge
        TileJob("cut", "x.jpg", 1000, 800, -1, 0, 10, 10),
        TileJob("cut", "x.jpg", 1000, 800, 0, 0, 0, 10),
        TileJob("pdf", "x.pdf", MAX_SIDE + 1, 800, 0, 0, TILE, TILE),  # a level past the side limit
    ]:
        with pytest.raises(RenderFailed):
            checked(bad)


# --- the routes ---


def sheet_image(scale: float = 1.0) -> Image.Image:
    w, h = round(SHEET_PT[0] * scale), round(SHEET_PT[1] * scale)
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, w // 2, h // 2), fill=QUARTERS["nw"])
    draw.rectangle((w // 2, 0, w, h // 2), fill=QUARTERS["ne"])
    draw.rectangle((0, h // 2, w // 2, h), fill=QUARTERS["sw"])
    draw.rectangle((w // 2, h // 2, w, h), fill=QUARTERS["se"])
    return img


def rec(source: str, native: str, ref: str | None, text: str) -> DocRecord:
    return DocRecord(
        doc_id=make_doc_id(source, native),
        source_id=source,
        native_id=native,
        title=f"Sheet {native}",
        lang="en",
        license="LicenseRef-US-Gov-PD",
        text=text,
        content_hash=content_hash(text),
        html_ref=ref,
    )


@dataclass
class Lab:
    client: httpx.Client
    services: Services
    tmp: Path
    gen_dir: Path


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[Lab]:
    base = sample_services()
    vault_root = tmp_path / "vault"
    gen_dir = vault_root / MAPS / GEN / "upstream"
    gen_dir.mkdir(parents=True)
    books_dir = vault_root / BOOKS / GEN / "upstream"
    books_dir.mkdir(parents=True)
    # A real PDF: one page of SHEET_PT points holding the picture (72 px an inch: a pixel a point).
    sheet_image().save(gen_dir / "sheet.pdf", resolution=72.0)
    sheet_image().save(gen_dir / "atlas.pdf", resolution=72.0, save_all=True, append_images=[sheet_image()])
    sheet_image().save(gen_dir / "pilot.pdf", resolution=72.0)
    sheet_image().save(books_dir / "plate.pdf", resolution=72.0)
    sheet_image().save(gen_dir / "scan.tif")
    (gen_dir / "broken.pdf").write_bytes(b"%PDF-1.4\n" + b"x" * 500 + b"\n%%EOF\n")
    (vault_root / MAPS / "secret.pdf").write_bytes((gen_dir / "sheet.pdf").read_bytes())
    docs = base.documents
    assert isinstance(docs, InMemoryDocumentStore)
    up = "file:" + GEN + "/upstream/"
    for source, native, ref, text in [
        (MAPS, "sheet", up + "sheet.pdf", "USGS 1:62,500 Sandisfield, CT 1907"),
        (MAPS, "atlas", up + "atlas.pdf", "Two pages"),
        (MAPS, "pilot", up + "pilot.pdf", "Coast Pilot. " * 400),  # a book in a maps source
        (MAPS, "scan", up + "scan.tif", "A scan"),
        (MAPS, "broken", up + "broken.pdf", "Damaged"),
        (MAPS, "escape", "file:" + GEN + "/../secret.pdf", "Outside"),
        (MAPS, "gone", up + "gone.pdf", "Missing"),
        (BOOKS, "plate", up + "plate.pdf", "A plate"),
    ]:
        docs.put(GEN, rec(source, native, ref, text))
    maps = SourceSpec(
        id=MAPS,
        name="USGS Historical Topographic Map Collection",
        tier=Tier.T2,
        status=SourceStatus.ACTIVE,
        license="LicenseRef-US-Gov-PD",
        legal_basis="public-domain",
        domain=("geography", "maps"),
    )
    services = Services(
        index=base.index,
        documents=docs,
        changes=base.changes,
        vault=InMemoryVault(vault_root),
        ledger=base.ledger,
        sources=(*base.sources, maps),
    )
    app = create_app(services, ApiSettings(cache_dir=tmp_path / "cache"))
    with local_client(app) as c:
        yield Lab(c, services, tmp_path, gen_dir)


def url(native: str, tail: str = "", source: str = MAPS) -> str:
    return f"/v1/files/{quote(make_doc_id(source, native), safe='')}{tail}"


def picture(r: httpx.Response) -> Image.Image:
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/jpeg"
    return Image.open(io.BytesIO(r.content)).convert("RGB")


def near(pixel: object, colour: tuple[int, int, int], slack: int = 24) -> bool:
    got = cast(tuple[int, int, int], pixel)
    return all(abs(a - b) <= slack for a, b in zip(got, colour, strict=True))


def test_only_a_map_sheet_is_offered_tiles(lab: Lab) -> None:
    def original(native: str, source: str = MAPS) -> dict[str, object]:
        doc_id = quote(make_doc_id(source, native), safe="")
        return lab.client.get(f"/v1/documents/{doc_id}").json()["original"]

    assert original("sheet")["tiles_url"] == url("sheet", "/tiles.json")
    assert original("pilot")["tiles_url"] is None  # two million characters: a book, read in the PDF view
    assert original("scan")["tiles_url"] is None
    assert original("plate", BOOKS)["tiles_url"] is None  # a PDF outside a maps source


def test_the_pyramid_of_a_sheet(lab: Lab) -> None:
    r = lab.client.get(url("sheet", "/tiles.json"))
    assert r.status_code == 200, r.text
    # The page is 1500 by 1100 points: 12000 by 8800 at 8 px/pt (576 dpi), six levels down to 375
    # by 275.
    assert r.json() == {
        "width": 12000,
        "height": 8800,
        "tile_size": 512,
        "levels": 6,
        "dpi": 576.0,
        "url_template": r.json()["url_template"],
    }
    # A tile's address names the file it is of: a replaced file's tiles are other addresses.
    address, _, version = r.json()["url_template"].partition("?v=")
    assert address == url("sheet", "/tiles/{z}/{x}/{y}.jpg")
    assert len(version) == 12
    assert int(version, 16) >= 0
    assert r.headers["cache-control"] == "private, max-age=86400"
    tile = address.replace("{z}", "0").replace("{x}", "0").replace("{y}", "0") + "?v=" + version
    assert lab.client.get(tile).headers["content-type"] == "image/jpeg"


@pytest.mark.parametrize(
    ("native", "source", "code"),
    [
        ("atlas", MAPS, "no_tiles"),  # two pages
        ("pilot", MAPS, "no_tiles"),
        ("scan", MAPS, "no_tiles"),
        ("broken", MAPS, "no_tiles"),
        ("plate", BOOKS, "no_tiles"),
        ("escape", MAPS, "no_original"),  # a path outside its generation
        ("gone", MAPS, "no_original"),
        ("nothing", MAPS, "document_not_found"),
    ],
)
def test_what_is_no_sheet_has_no_pyramid_and_no_tile(lab: Lab, native: str, source: str, code: str) -> None:
    for tail in ("/tiles.json", "/tiles/0/0/0.jpg"):
        r = lab.client.get(url(native, tail, source))
        assert r.status_code == 404, (tail, r.text)
        assert r.json()["error"]["code"] == code


def test_tiles_show_the_sheet_and_meet_at_their_edges(lab: Lab) -> None:
    whole = picture(lab.client.get(url("sheet", "/tiles/0/0/0.jpg")))
    assert whole.size == (375, 275)
    assert near(whole.getpixel((60, 60)), QUARTERS["nw"])
    assert near(whole.getpixel((300, 60)), QUARTERS["ne"])
    assert near(whole.getpixel((60, 220)), QUARTERS["sw"])
    assert near(whole.getpixel((300, 220)), QUARTERS["se"])

    # The largest level cut from the preview: 1500 by 1100 in 3 by 3 tiles, the last column and row
    # narrower.
    level = Image.new("RGB", (1500, 1100))
    for x in range(3):
        for y in range(3):
            tile = picture(lab.client.get(url("sheet", f"/tiles/2/{x}/{y}.jpg")))
            assert tile.size == (512 if x < 2 else 476, 512 if y < 2 else 76)
            level.paste(tile, (x * 512, y * 512))
    assert near(level.getpixel((100, 100)), QUARTERS["nw"])
    assert near(level.getpixel((1400, 100)), QUARTERS["ne"])
    assert near(level.getpixel((100, 1000)), QUARTERS["sw"])
    assert near(level.getpixel((1400, 1000)), QUARTERS["se"])
    # The quarters' border runs through the pyramid where it does on the page (x 750, y 550).
    assert near(level.getpixel((740, 300)), QUARTERS["nw"])
    assert near(level.getpixel((760, 300)), QUARTERS["ne"])
    assert near(level.getpixel((300, 540)), QUARTERS["nw"])
    assert near(level.getpixel((300, 560)), QUARTERS["sw"])


@pytest.mark.parametrize(
    "address", ["6/0/0", "9/0/0", "2/3/0", "2/0/3", "0/1/0", "0/0/1", "5/24/0", "5/0/18", "2/99/99"]
)
def test_a_tile_outside_the_pyramid_is_404_and_makes_nothing(
    lab: Lab, address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert lab.client.get(url("sheet", "/tiles/0/0/0.jpg")).status_code == 200  # the sheet is known

    def never(*_a: object, **_k: object) -> bytes:
        raise AssertionError("a tile outside the pyramid was made")

    monkeypatch.setattr(tileroutes, "render", never)
    monkeypatch.setattr(tileroutes, "page_info", never)
    r = lab.client.get(url("sheet", f"/tiles/{address}.jpg"))
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "no_tile"


@pytest.mark.parametrize(
    "address",
    [
        *("00/0/0", "0/01/0", "0/0/00", "-1/0/0", "0/-1/0", "0/0/1.5", "a/0/0", "0/0/x"),
        *("10/0/0", "0/100/0", "0/0/+1", "0/0/%201", "0/0/1e1"),
    ],
)
def test_a_malformed_tile_address_is_refused_before_anything_is_looked_up(
    lab: Lab, address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_a: object, **_k: object) -> object:
        raise AssertionError("looked up a sheet for a malformed address")

    monkeypatch.setattr(tileroutes.Sheets, "get", never)
    r = lab.client.get(url("sheet", f"/tiles/{address}.jpg"))
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "invalid_request"


def test_a_tile_address_is_one_document_and_three_numbers(lab: Lab) -> None:
    # The document id is one encoded segment; a path through it reaches no file.
    for path in [
        f"/v1/files/wsp:{MAPS}/sheet/tiles/0/0/0.jpg",  # the id not encoded: another route's 404
        url("sheet", "/tiles/0/0/0.png"),
        url("sheet", "/tiles/0/0/0"),
        url("sheet", "/tiles/0/0/0.jpg/x"),
        url("sheet", "/tiles/0/0/../../../secret.pdf"),
        f"/v1/files/{quote('wsp:' + MAPS + '/../secret.pdf', safe='')}/tiles/0/0/0.jpg",
        f"/v1/files/{quote('../../etc/passwd', safe='')}/tiles/0/0/0.jpg",
    ]:
        r = lab.client.get(path)
        assert r.status_code in (400, 404, 422), (path, r.status_code)
        assert "image" not in r.headers.get("content-type", "")


def test_a_tile_carries_a_validator_and_a_browser_that_has_it_costs_nothing(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = lab.client.get(url("sheet", "/tiles/2/1/1.jpg"))
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert etag.startswith('"')
    assert first.headers["cache-control"] == "private, max-age=604800"
    other = lab.client.get(url("sheet", "/tiles/2/0/1.jpg")).headers["etag"]
    assert other != etag

    def never(*_a: object, **_k: object) -> bytes:
        raise AssertionError("made a tile the browser already has")

    monkeypatch.setattr(tileroutes, "render", never)
    for asked in (etag, f"W/{etag}", f'"zzz", {etag}', "*"):
        again = lab.client.get(url("sheet", "/tiles/2/1/1.jpg"), headers={"If-None-Match": asked})
        assert again.status_code == 304, asked
        assert again.content == b""
        assert again.headers["etag"] == etag
    # A tile that does not exist is 404 whatever the browser says it has.
    assert lab.client.get(url("sheet", "/tiles/2/9/9.jpg"), headers={"If-None-Match": "*"}).status_code == 404

    # The file replaced by another: the validator changes with it (the sheet is looked at again
    # once what was remembered is a minute old).
    sheet_image().transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(lab.gen_dir / "sheet.pdf", resolution=72.0)
    monkeypatch.undo()
    still = lab.client.get(url("sheet", "/tiles/2/1/1.jpg"), headers={"If-None-Match": etag})
    assert still.status_code == 304  # within the minute nothing is read, not even the file's date
    later = tileroutes._monotonic() + tileroutes.SHEET_TTL + 1  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(tileroutes, "_monotonic", lambda: later)
    fresh = lab.client.get(url("sheet", "/tiles/2/1/1.jpg"), headers={"If-None-Match": etag})
    assert fresh.status_code == 200
    assert fresh.headers["etag"] != etag


def test_the_levels_cut_from_the_preview_never_render_the_pdf(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    assert lab.client.get(url("sheet", "/preview")).status_code == 200  # the page's picture: it is cached
    pyramid = lab.client.get(url("sheet", "/tiles.json")).json()

    def never(*_a: object, **_k: object) -> object:
        raise AssertionError("pdfium rendered for a level that is cut from the preview")

    monkeypatch.setattr(pdfium.PdfPage, "render", never)
    monkeypatch.setattr(pdfium_c, "FPDF_RenderPageBitmap", never)
    monkeypatch.setattr(pdfium.PdfDocument, "__init__", never)  # nor is the PDF opened again
    made = 0
    for z in range(3):  # 375, 750 and 1500 pixels wide: no larger than the 2000 px preview
        shift = pyramid["levels"] - 1 - z
        w, h = -(-pyramid["width"] >> shift), -(-pyramid["height"] >> shift)
        for x in range(-(-w // 512)):
            for y in range(-(-h // 512)):
                tile = picture(lab.client.get(url("sheet", f"/tiles/{z}/{x}/{y}.jpg")))
                assert tile.size[0] * tile.size[1] <= 512 * 512
                made += 1
    assert made == 1 + 4 + 9


def test_a_sheet_is_looked_up_once_for_all_its_tiles(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    real_info = tilerender.page_info

    def counted(path: str, ident: str, docs: tilerender.Documents) -> tilerender.PageInfo:
        opened.append(path)
        return real_info(path, ident, docs)

    looked: list[str] = []
    real_find = tileroutes.Sheets._find  # pyright: ignore[reportPrivateUsage]

    def find(self: tileroutes.Sheets, segment: str) -> tuple[Path, str]:
        looked.append(segment)
        return real_find(self, segment)

    monkeypatch.setattr(tileroutes, "page_info", counted)
    monkeypatch.setattr(tileroutes.Sheets, "_find", find)
    for _ in range(3):
        assert lab.client.get(url("sheet", "/tiles.json")).status_code == 200
        assert lab.client.get(url("sheet", "/tiles/2/1/1.jpg")).status_code == 200
        assert lab.client.get(url("atlas", "/tiles/0/0/0.jpg")).status_code == 404
    assert len(looked) == 2  # each document once: "has no tiles" is remembered too
    assert len(opened) == 2  # each PDF opened once


def test_tiles_are_made_one_at_a_time_and_refused_beyond_the_queue(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert lab.client.get(url("sheet", "/tiles/0/0/0.jpg")).status_code == 200  # preview and sheet known
    monkeypatch.setattr(tileroutes, "RENDER_QUEUE", 3)
    # A fresh app, so its renderer is built with the short queue; same vault and cache.
    gate = threading.Event()
    running = 0
    most = 0
    lock = threading.Lock()
    real = tilerender.render

    def slow(job: TileJob, docs: tilerender.Documents) -> bytes:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        try:
            assert gate.wait(10)
            return real(job, docs)
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(tileroutes, "render", slow)
    app = create_app(lab.services, ApiSettings(cache_dir=lab.tmp / "cache"))

    async def run() -> list[httpx.Response]:
        async with local_async_client(app) as c:
            first = await c.get(url("sheet", "/tiles.json"))  # the sheet is known before the burst
            assert first.status_code == 200
            addresses = [url("sheet", f"/tiles/2/{i % 3}/{i // 3}.jpg") for i in range(9)]
            asks = [asyncio.ensure_future(c.get(a)) for a in addresses]
            # Nothing is made until the gate opens, so every answer before it is a refusal: wait
            # for the five there must be, by count and not by the clock.
            for _ in range(1000):
                if sum(a.done() for a in asks) >= 5:
                    break
                await asyncio.sleep(0.01)
            assert sum(a.done() for a in asks) == 5
            gate.set()
            return list(await asyncio.gather(*asks))

    answers = asyncio.run(run())
    codes = sorted(r.status_code for r in answers)
    assert codes == [200] * 4 + [503] * 5  # one being made, three waiting, the rest refused at once
    assert most == 1
    for r in answers:
        if r.status_code == 503:
            assert r.json()["error"]["code"] == "busy"
            assert r.headers["retry-after"] == "5"
            assert r.headers["cache-control"] == "no-store"


def test_a_sheet_opened_cold_by_many_tiles_at_once_is_previewed_once(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    renders: list[str] = []
    real = tilerender.pdf_preview

    def counted(path: str, ident: str, docs: tilerender.Documents) -> bytes:
        renders.append(path)
        time.sleep(0.2)  # long enough for every request to have arrived
        return real(path, ident, docs)

    monkeypatch.setattr(tileroutes, "pdf_preview", counted)
    app = create_app(lab.services, ApiSettings(cache_dir=lab.tmp / "cold-cache"))

    async def run() -> list[httpx.Response]:
        async with local_async_client(app) as c:
            # More than the preview queue admits (one being made, four waiting).
            addresses = [url("sheet", f"/tiles/2/{i % 3}/{i // 3}.jpg") for i in range(9)]
            return list(await asyncio.gather(*(c.get(a) for a in addresses)))

    answers = asyncio.run(run())
    assert [r.status_code for r in answers] == [200] * 9
    assert len(renders) == 1


def test_a_read_that_failed_is_not_remembered_as_a_file_without_tiles(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tilerender.page_info
    failures: list[Exception] = [
        tilerender.SourceUnavailable("OSError"),
        RenderFailed("unreadable PDF: Failed to load document (PDFium: File access error)."),
    ]

    def flaky(path: str, ident: str, docs: tilerender.Documents) -> tilerender.PageInfo:
        if failures:
            raise failures.pop(0)
        return real(path, ident, docs)

    monkeypatch.setattr(tileroutes, "page_info", flaky)
    away = lab.client.get(url("sheet", "/tiles.json"))
    assert away.status_code == 503  # the share did not answer: try again, and nothing is remembered
    assert away.headers["retry-after"] == "5"
    unreadable = lab.client.get(url("sheet", "/tiles.json"))
    assert unreadable.status_code == 404
    assert unreadable.json()["error"]["code"] == "no_tiles"
    assert lab.client.get(url("sheet", "/tiles.json")).status_code == 404  # for a minute, from memory
    assert failures == []
    later = tileroutes._monotonic() + tileroutes.SHEET_TTL + 1  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(tileroutes, "_monotonic", lambda: later)
    assert lab.client.get(url("sheet", "/tiles.json")).status_code == 200  # looked at again: it reads


def _pdf_with_page(media_box: str) -> bytes:
    """A one-page PDF with nothing on the page, whose size is what ``media_box`` says."""
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [{media_box}] >>",
    ]
    out = "%PDF-1.4\n"
    offsets: list[int] = []
    for i, body in enumerate(objects):
        offsets.append(len(out))
        out += f"{i + 1} 0 obj\n{body}\nendobj\n"
    xref = len(out)
    rows = "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"xref\n0 4\n0000000000 65535 f \n{rows}trailer\n<< /Size 4 /Root 1 0 R >>\n"
    out += f"startxref\n{xref}\n%%EOF\n"
    return out.encode("latin-1")


@pytest.mark.parametrize(
    "media_box", ["0 0 100000 100000", "0 0 40000 600", "0 0 600 40", "0 0 31000 31000", "0 0 -5 -5"]
)
def test_a_page_of_a_hostile_size_has_no_tiles(lab: Lab, media_box: str) -> None:
    (lab.gen_dir / "sheet.pdf").write_bytes(_pdf_with_page(media_box))
    for tail in ("/tiles.json", "/tiles/0/0/0.jpg", "/tiles/6/58/58.jpg"):
        r = lab.client.get(url("sheet", tail))
        assert r.status_code == 404, (tail, r.text)
        assert r.json()["error"]["code"] == "no_tiles"


@pytest.mark.parametrize("media_box", ["0 0 0 0", "0 0 1e30 1e30"])
def test_a_page_size_pdfium_does_not_take_is_tiled_as_what_it_draws(lab: Lab, media_box: str) -> None:
    # pdfium draws a page whose box is empty or absurd as a letter page (612 by 792 points): the
    # pyramid is that page's, well inside every limit.
    (lab.gen_dir / "sheet.pdf").write_bytes(_pdf_with_page(media_box))
    pyramid = lab.client.get(url("sheet", "/tiles.json")).json()
    assert (pyramid["width"], pyramid["height"], pyramid["levels"]) == (4896, 6336, 5)
    assert picture(lab.client.get(url("sheet", "/tiles/2/2/3.jpg"))).size == (200, 48)


def test_a_plain_page_of_a_sheets_size_is_tiled(lab: Lab) -> None:
    (lab.gen_dir / "sheet.pdf").write_bytes(_pdf_with_page("0 0 2961 1799"))  # KY Campbellsville 1986
    pyramid = lab.client.get(url("sheet", "/tiles.json")).json()
    assert (pyramid["width"], pyramid["height"], pyramid["levels"]) == (23688, 14392, 7)
    blank = picture(lab.client.get(url("sheet", "/tiles/6/46/28.jpg")))  # the last tile of the top level
    assert blank.size == (136, 56)
    assert near(blank.getpixel((60, 30)), (255, 255, 255))  # an empty page is white paper


# --- the levels above the preview: rendered from the PDF, a tile at a time ---


def test_a_level_above_the_preview_is_rendered_from_the_pdf_a_tile_at_a_time(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pypdfium2 as pdfium

    bitmaps: list[tuple[int, int]] = []
    real_bitmap = pdfium.PdfBitmap.new_native  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]

    def counted(width: int, height: int, colours: int) -> object:
        bitmaps.append((width, height))
        return real_bitmap(width, height, colours)

    def never(*_a: object, **_k: object) -> object:
        raise AssertionError("a whole page was rendered for a tile")

    monkeypatch.setattr(pdfium.PdfBitmap, "new_native", counted)
    monkeypatch.setattr(pdfium.PdfPage, "render", never)  # the whole-page call the preview uses

    # The top level is 12000 by 8800: the quarters meet at x 6000, y 4400. Tile 11, 8 starts at
    # 5632, 4096, so the border is 368 pixels in and 304 down.
    tile = picture(lab.client.get(url("sheet", "/tiles/5/11/8.jpg")))
    assert tile.size == (512, 512)
    assert near(tile.getpixel((300, 200)), QUARTERS["nw"])
    assert near(tile.getpixel((440, 200)), QUARTERS["ne"])
    assert near(tile.getpixel((300, 400)), QUARTERS["sw"])
    assert near(tile.getpixel((440, 400)), QUARTERS["se"])
    assert near(tile.getpixel((340, 200)), QUARTERS["nw"])  # the border, to within the scan's blur
    assert near(tile.getpixel((396, 200)), QUARTERS["ne"])
    # The last tile of the level, and one of each level above the preview.
    assert picture(lab.client.get(url("sheet", "/tiles/5/23/17.jpg"))).size == (224, 96)
    assert picture(lab.client.get(url("sheet", "/tiles/4/11/8.jpg"))).size == (368, 304)
    assert picture(lab.client.get(url("sheet", "/tiles/3/5/4.jpg"))).size == (440, 152)
    assert bitmaps == [(512, 512), (224, 96), (368, 304), (440, 152)]  # never more than a tile
    assert all(w * h <= 512 * 512 for w, h in bitmaps)


def test_tiles_of_a_rendered_level_meet_the_level_below(lab: Lab) -> None:
    """Level 3 (3000 by 2200, from the PDF) shows what level 2 (1500 by 1100, from the preview)
    shows, twice as large: the two ways of making a tile agree on where the sheet is."""
    low = picture(lab.client.get(url("sheet", "/tiles/2/1/1.jpg")))  # pixels 512-1023, 512-1023
    high = picture(lab.client.get(url("sheet", "/tiles/3/2/2.jpg")))  # pixels 1024-1535, 1024-1535
    # The quarters' border: x 750, y 550 at level 2 (238, 38 in the tile); x 1500, y 1100 at level 3
    # (476, 76 in the tile).
    assert near(low.getpixel((230, 30)), QUARTERS["nw"])
    assert near(low.getpixel((246, 46)), QUARTERS["se"])
    assert near(high.getpixel((468, 68)), QUARTERS["nw"])
    assert near(high.getpixel((484, 84)), QUARTERS["se"])
    assert near(high.getpixel((484, 68)), QUARTERS["ne"])
    assert near(high.getpixel((468, 84)), QUARTERS["sw"])


def test_the_server_makes_tiles_in_a_worker_process_and_never_opens_the_pdf_itself(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pypdfium2 as pdfium

    app = create_app(lab.services, ApiSettings(cache_dir=lab.tmp / "cache", tile_workers=1))

    def never(*_a: object, **_k: object) -> None:
        raise AssertionError("the API process opened a PDF for a tile")

    monkeypatch.setattr(pdfium.PdfDocument, "__init__", never)  # in this process only
    try:
        with local_client(app) as c:
            assert c.get(url("sheet", "/tiles.json")).json()["levels"] == 6
            # The first thing a viewer asks for is the whole sheet in one tile: the preview it is
            # cut from is drawn by the worker too, not by this process.
            whole = picture(c.get(url("sheet", "/tiles/0/0/0.jpg")))
            assert near(whole.getpixel((60, 60)), QUARTERS["nw"])
            with Image.open(io.BytesIO(c.get(url("sheet", "/preview")).content)) as preview:
                assert preview.size == (2000, 1467)
            tile = picture(c.get(url("sheet", "/tiles/5/11/8.jpg")))
            assert near(tile.getpixel((300, 200)), QUARTERS["nw"])
            assert near(tile.getpixel((440, 400)), QUARTERS["se"])
            assert c.get(url("atlas", "/tiles.json")).json()["error"]["code"] == "no_tiles"
            assert c.get(url("broken", "/tiles/0/0/0.jpg")).json()["error"]["code"] == "no_tiles"
            gone = c.get(url("sheet", "/tiles/5/24/0.jpg"))
            assert gone.status_code == 404
    finally:
        app.state.library.close()


def test_a_sheet_replaced_by_another_file_is_not_served_from_the_one_still_open(lab: Lab) -> None:
    before = picture(lab.client.get(url("sheet", "/tiles/5/2/2.jpg")))
    assert near(before.getpixel((100, 100)), QUARTERS["nw"])
    flipped = sheet_image().transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    flipped.save(lab.gen_dir / "sheet.pdf", resolution=72.0)
    app = create_app(lab.services, ApiSettings(cache_dir=lab.tmp / "cache"))  # nothing remembered
    with local_client(app) as c:
        after = picture(c.get(url("sheet", "/tiles/5/2/2.jpg")))
    assert near(after.getpixel((100, 100)), QUARTERS["ne"])  # the new file's north-west corner


def test_no_bitmap_larger_than_a_tile_is_ever_made_of_a_pdf_not_even_for_its_preview(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One render of a whole sheet is 0.5-1.6 GB. The preview is drawn in bands and every tile into
    a bitmap of its own size: nothing asks pdfium for more than 512 by 512 pixels at once."""
    import pypdfium2 as pdfium

    bitmaps: list[tuple[int, int]] = []
    real_bitmap = pdfium.PdfBitmap.new_native  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]

    def counted(width: int, height: int, colours: int) -> object:
        bitmaps.append((width, height))
        return real_bitmap(width, height, colours)

    def never(*_a: object, **_k: object) -> object:
        raise AssertionError("a whole page was rendered")

    monkeypatch.setattr(pdfium.PdfBitmap, "new_native", counted)
    monkeypatch.setattr(pdfium.PdfPage, "render", never)
    r = lab.client.get(url("sheet", "/preview"))
    assert r.status_code == 200, r.text
    with Image.open(io.BytesIO(r.content)) as preview:
        assert preview.size == (2000, 1467)
        rgb = preview.convert("RGB")
        assert near(rgb.getpixel((300, 300)), QUARTERS["nw"])
        assert near(rgb.getpixel((1700, 300)), QUARTERS["ne"])
        assert near(rgb.getpixel((300, 1200)), QUARTERS["sw"])
        assert near(rgb.getpixel((1700, 1200)), QUARTERS["se"])
        # The bands meet: down one column that crosses eleven of them, the colour changes once.
        column = [near(rgb.getpixel((300, y)), QUARTERS["nw"]) for y in range(1467)]
        assert column == sorted(column, reverse=True)
        assert 725 <= sum(column) <= 740  # at the page's middle (row 733), to within the scan's blur
    assert len(bitmaps) == 12  # 1467 rows in bands of 131
    assert picture(lab.client.get(url("sheet", "/tiles/0/0/0.jpg"))).size == (375, 275)
    assert picture(lab.client.get(url("sheet", "/tiles/5/0/0.jpg"))).size == (512, 512)
    assert max(w * h for w, h in bitmaps) <= 512 * 512


# --- the cache ---


def _cache_files(lab: Lab) -> list[Path]:
    return sorted(f for f in (lab.tmp / "cache").rglob("*") if f.is_file())


def test_a_tile_made_once_is_served_from_the_cache_without_being_made_again(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut = lab.client.get(url("sheet", "/tiles/2/1/1.jpg"))
    drawn = lab.client.get(url("sheet", "/tiles/5/11/8.jpg"))
    assert (cut.status_code, drawn.status_code) == (200, 200)
    kept = [f.relative_to(lab.tmp / "cache").parts for f in _cache_files(lab)]
    tiles = [parts for parts in kept if parts[0] == "tiles"]
    assert sorted(parts[-1] for parts in tiles) == ["2-1-1.jpg", "5-11-8.jpg"]
    assert {parts[1] for parts in tiles} == {"v1"}
    assert len({parts[3] for parts in tiles}) == 1  # one folder a sheet, named for the file
    assert len([parts for parts in kept if parts[0] == "previews"]) == 1

    def never(*_a: object, **_k: object) -> bytes:
        raise AssertionError("a kept tile was made again")

    monkeypatch.setattr(tileroutes, "render", never)
    # A new server on the same cache (a restart): nothing is rendered, nothing but the cache read.
    app = create_app(lab.services, ApiSettings(cache_dir=lab.tmp / "cache"))
    with local_client(app) as c:
        assert c.get(url("sheet", "/tiles/2/1/1.jpg")).content == cut.content
        again = c.get(url("sheet", "/tiles/5/11/8.jpg"))
        assert again.content == drawn.content
        assert again.headers["etag"] == drawn.headers["etag"]
        assert again.headers["cache-control"] == "private, max-age=604800"


def test_the_cache_stays_within_its_bound_and_what_was_removed_is_made_again(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wsp_api import tilecache

    monkeypatch.setattr(tilecache, "PROTECTED", 0.0)  # nobody is reading: everything may go
    bound = 300 * 1024
    app = create_app(lab.services, ApiSettings(cache_dir=lab.tmp / "small", tile_cache_bytes=bound))
    (lab.gen_dir / "second.pdf").write_bytes((lab.gen_dir / "sheet.pdf").read_bytes())
    docs = lab.services.documents
    assert isinstance(docs, InMemoryDocumentStore)
    docs.put(GEN, rec(MAPS, "second", "file:" + GEN + "/upstream/second.pdf", "USGS another sheet"))
    with local_client(app) as c:
        first = c.get(url("sheet", "/tiles/0/0/0.jpg"))  # makes the sheet's preview and one tile
        assert first.status_code == 200
        for native in ("sheet", "second"):
            for i in range(40):
                assert c.get(url(native, f"/tiles/5/{i % 20}/{i // 20}.jpg")).status_code == 200
        size = sum(f.stat().st_size for f in (lab.tmp / "small").rglob("*") if f.is_file())
        assert size <= bound
        # The first sheet's tiles went, all of them and its preview with them...
        folders = [d for d in (lab.tmp / "small" / "tiles" / "v1").glob("*/*") if d.is_dir()]
        assert len(folders) == 1
        # ...and are made again when asked for, preview and all.
        again = c.get(url("sheet", "/tiles/0/0/0.jpg"))
        assert again.status_code == 200
        assert picture(again).size == (375, 275)


def test_a_cache_that_cannot_be_written_is_try_again_and_is_not_remembered(lab: Lab) -> None:
    blocked = lab.tmp / "blocked"
    blocked.mkdir()
    (blocked / "previews").write_text("a file where the previews' folder should be")
    app = create_app(lab.services, ApiSettings(cache_dir=blocked))
    with local_client(app) as c:
        for tail in ("/preview", "/tiles/0/0/0.jpg"):
            r = c.get(url("sheet", tail))
            assert r.status_code == 503, (tail, r.text)  # was a 500, or a 404 kept for a minute
            assert r.headers["retry-after"] == "5"
        deep = c.get(url("sheet", "/tiles/5/0/0.jpg"))  # needs no preview: made, served, not kept
        assert deep.status_code == 200
        (blocked / "previews").unlink()  # the disk has room again
        assert c.get(url("sheet", "/preview")).status_code == 200
        assert c.get(url("sheet", "/tiles/0/0/0.jpg")).status_code == 200


def test_a_preview_cleared_away_is_made_again_for_the_next_tile(lab: Lab) -> None:
    assert lab.client.get(url("sheet", "/tiles/0/0/0.jpg")).status_code == 200
    (preview,) = (lab.tmp / "cache" / "previews").glob("*.jpg")
    preview.unlink()  # the cache made room, or someone cleared the folder
    assert picture(lab.client.get(url("sheet", "/tiles/1/1/0.jpg"))).size == (238, 512)
    assert preview.exists()
    # Gone between the look and the cut (the job already names it): try again, never a 500.
    with pytest.raises(tilerender.SourceUnavailable):
        tilerender.cut_tile(TileJob("cut", str(lab.tmp / "gone.jpg"), 375, 275, 0, 0, 375, 275))
