"""Recordings, films and PDFs inside ZIM archives: read in slices, sent with ``Range`` (P7a)."""

import asyncio
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path, PurePosixPath

import httpx
import pytest

from wsp_api import browse, create_app, zimread
from wsp_api.ranges import (
    MAX_RANGE_BYTES,
    Unsatisfiable,
    etag_of,
    if_range_holds,
    is_code,
    is_sliced,
    is_xml,
    kind_of,
    none_match,
    parse_range,
    sent_type,
)
from wsp_api.testing import local_async_client, local_client
from wsp_api.testing.browse import browse_services
from wsp_api.testing.fakes import SAMPLE_GEN_2, InMemoryVault, sample_services
from wsp_api.testing.zims import write_zim
from wsp_api.zim import ZimAssetStore
from wsp_api.zimpool import ZimProcessPool
from wsp_api.zimread import (
    RANGE_CHUNK,
    EntryData,
    InProcessZimReader,
    Want,
    open_archive,
    read_slice,
    stat_entry,
)
from wsp_core.model import Artifact, Generation, GenerationStatus

SRC = "wikipedia-en-zim"
BASE = f"/v1/assets/{SRC}/{SAMPLE_GEN_2}"
SONG = bytes(range(256)) * 13  # 3,328 bytes, every offset tells its value
FILM = (b"".join(i.to_bytes(4, "big") for i in range(1024))) * 2304  # 9 MiB: more than one response carries
ITEMS: list[tuple[str, str, str | bytes]] = [
    ("A/Home", "text/html", "<p>home</p>"),
    ("media/song.mp3", "audio/mpeg", SONG),
    ("media/song.mp3?_=1", "Audio/MPEG; x=1", SONG),
    ("media/film.mp4", "video/mp4", FILM),
    ("media/tune.mid", "audio/midi", b"MThd"),
    ("media/empty.mp3", "audio/mpeg", b""),
    ("docs/score.pdf", "application/pdf", b"%PDF-1.4 " + SONG),
    ("docs/pack.rar", "application/x-rar-compressed", b"Rar!" + SONG),
    ("docs/feed.xml", "application/rss+xml", "<rss/>"),
    ("docs/help.chm", "application/vnd.ms-htmlhelp", b"ITSF"),
    ("docs/note.txt", "text/plain; charset=iso-8859-1", b"caf\xe9"),
    ("I/pic.svg", "image/svg+xml", '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'),
    ("code/upper.js", "Text/JavaScript", "alert(1)"),
    ("code/x.js", "text/x-javascript", "alert(1)"),
    ("code/one-five.js", "text/javascript1.5", "alert(1)"),
    ("code/jscript.js", "text/jscript", "alert(1)"),
    ("code/odd.js", "application/json,text/javascript", "alert(1)"),
    ("code/page.htm", "TEXT/HTML;raw=true", "<script>alert(1)</script>"),
    ("code/fragment", "text/fragment+html", "<script>alert(1)</script>"),
    ("code/page.xhtml", "Application/XHTML+XML", "<html/>"),
    ("code/s.css", "Text/CSS", "body{}"),
]


class _WatchedReader(InProcessZimReader):
    """Records what is read whole and in slices; ``gate`` holds slice reads back when set up."""

    def __init__(self) -> None:
        super().__init__()
        self.whole: list[str] = []
        self.slices: list[tuple[str, int, int]] = []
        self.lock = threading.Lock()
        self.active = 0
        self.most = 0
        self.gate: threading.Event | None = None

    def read(self, file: str, path: str, want: Want) -> EntryData | None:
        if want is Want.ANY:
            self.whole.append(path)
        return super().read(file, path, want)

    def read_range(self, file: str, path: str, start: int, length: int) -> bytes | None:
        with self.lock:
            self.slices.append((path, start, length))
            self.active += 1
            self.most = max(self.most, self.active)
        try:
            if self.gate is not None:
                self.gate.wait(10)
            return super().read_range(file, path, start, length)
        finally:
            with self.lock:
                self.active -= 1


def _services(tmp_path: Path, reader: InProcessZimReader | None = None):
    rel = "upstream/wikipedia_en_2026-09.zim"
    write_zim(tmp_path / SRC / SAMPLE_GEN_2 / rel, "wikipedia_en", ITEMS)
    vault = InMemoryVault(root=tmp_path)
    art = Artifact(SRC, SAMPLE_GEN_2, PurePosixPath(rel), 10, "a" * 64, "b" * 64)
    vault.add(Generation(SRC, SAMPLE_GEN_2, GenerationStatus.SEALED, artifacts=(art,)), promote=True)
    services = replace(sample_services(), vault=vault)
    return services if reader is None else replace(services, assets=ZimAssetStore(vault, reader))


@pytest.fixture(scope="module")
def zim_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("ranges")


@pytest.fixture(scope="module")
def reader() -> _WatchedReader:
    return _WatchedReader()


@pytest.fixture(scope="module")
def api(zim_dir: Path, reader: _WatchedReader) -> Iterator[httpx.Client]:
    with local_client(create_app(_services(zim_dir, reader))) as c:
        yield c


# --- the header -----------------------------------------------------------------------------------


def test_one_byte_range_is_parsed_strictly() -> None:
    assert parse_range("bytes=0-0", 10) == (0, 1)
    assert parse_range("bytes=2-5", 10) == (2, 4)
    assert parse_range(" bytes=2-5 ", 10) == (2, 4)
    assert parse_range("bytes=7-", 10) == (7, 3)
    assert parse_range("bytes=-3", 10) == (7, 3)
    assert parse_range("bytes=-30", 10) == (0, 10)  # a suffix longer than the file is the file
    assert parse_range("bytes=5-99", 10) == (5, 5)  # an end past the end is the end
    assert parse_range("bytes=0-", 100, cap=8) == (0, 8)  # one response carries at most the cap
    assert parse_range("bytes=-50", 100, cap=8) == (50, 8)
    for bad in (
        "bytes=10-",  # starts at the end
        "bytes=11-12",
        "bytes=5-2",
        "bytes=-0",
        "bytes=-",
        "bytes=0-1,4-5",  # several ranges: no multipart answers here
        "bytes=0-1, 4-5",
        "bytes=a-b",
        "bytes=0x0-1",
        "bytes=1e1-",
        "bytes=-1-2",
        "bytes= 0-1",
        "bytes=0 - 1",
        "items=0-1",
        "BYTES=0-1x",
        "0-1",
        "",
        "bytes=" + "9" * 40 + "-",
    ):
        with pytest.raises(Unsatisfiable):
            parse_range(bad, 10)
    with pytest.raises(Unsatisfiable):
        parse_range("bytes=0-", 0)


def test_code_is_refused_by_rule_whatever_its_case() -> None:
    """The list was nine exact names: ``Text/JavaScript`` and ``text/x-javascript`` passed it."""
    for mimetype in (
        "text/html",
        "Text/HTML; charset=utf-8",
        "application/xhtml+xml",
        "text/fragment+html",
        "text/css",
        "TEXT/CSS",
        "text/javascript",
        "Text/JavaScript",
        "application/javascript",
        "application/x-javascript",
        "text/x-javascript",
        "application/ecmascript",
        "text/ecmascript",
        "application/x-ecmascript",
        "text/x-ecmascript",
        "text/jscript",
        "text/livescript",
        "text/javascript1.0",
        "text/javascript1.5",
        "application/json,text/javascript",
        "application/wasm",
    ):
        assert is_code(kind_of(mimetype)), mimetype
    for mimetype in (
        "audio/mpeg",
        "application/pdf",
        "image/svg+xml",
        "application/json",
        "text/plain",
        "application/vnd.ms-htmlhelp",  # a .chm is a download, not a page
    ):
        assert not is_code(kind_of(mimetype)), mimetype


def test_types_sent_and_validators() -> None:
    assert is_sliced("audio/mpeg")
    assert is_sliced("video/x-anything")
    assert is_sliced("application/pdf")
    assert not is_sliced("image/png")
    assert not is_sliced("text/plain")
    assert is_xml("application/rss+xml")
    assert is_xml("text/xml")
    assert not is_xml("image/svg+xml")
    assert sent_type("audio/mpeg") == "audio/mpeg"
    assert sent_type("application/rss+xml") == "application/octet-stream"
    assert sent_type("audio/mpeg\r\nx-evil: 1") == "application/octet-stream"
    assert sent_type("nonsense") == "application/octet-stream"
    tag = etag_of("uuid-1", "a/b.mp3", 10)
    assert tag.startswith('"')
    assert tag.endswith('"')
    assert len(tag) == 34
    assert tag != etag_of("uuid-2", "a/b.mp3", 10)  # another release of the archive
    assert tag != etag_of("uuid-1", "a/c.mp3", 10)
    assert tag != etag_of("uuid-1", "a/b.mp3", 11)
    assert none_match(tag, tag)
    assert none_match(f'"x", W/{tag}', tag)
    assert none_match("*", tag)
    assert not none_match(None, tag)
    assert not none_match('"x"', tag)
    assert if_range_holds(None, tag)
    assert if_range_holds(tag, tag)
    assert not if_range_holds(f"W/{tag}", tag)  # strong comparison
    assert not if_range_holds("Wed, 21 Oct 2015 07:28:00 GMT", tag)


# --- the reader -----------------------------------------------------------------------------------


def test_a_slice_is_read_without_the_entry(zim_dir: Path, api: httpx.Client) -> None:
    archive = open_archive(str(zim_dir / SRC / SAMPLE_GEN_2 / "upstream/wikipedia_en_2026-09.zim"))
    found = stat_entry(archive, "media/film.mp4")
    assert found is not None
    assert (found.path, found.mimetype, found.size) == ("media/film.mp4", "video/mp4", len(FILM))
    assert found.archive == str(archive.uuid)
    assert stat_entry(archive, "media/none.mp4") is None
    assert read_slice(archive, "media/song.mp3", 10, 5) == SONG[10:15]
    assert read_slice(archive, "media/song.mp3", len(SONG) - 2, 50) == SONG[-2:]  # none past the end
    assert read_slice(archive, "media/song.mp3", len(SONG), 5) == b""
    assert read_slice(archive, "media/song.mp3", 10**12, 5) == b""
    assert read_slice(archive, "media/none.mp3", 0, 5) is None
    got = read_slice(archive, "media/film.mp4", 4096, 64 * RANGE_CHUNK)
    assert got == FILM[4096 : 4096 + RANGE_CHUNK]  # never more than a chunk, whatever is asked
    for start, length in ((-1, 5), (0, -5)):
        with pytest.raises(ValueError, match="slice"):
            read_slice(archive, "media/song.mp3", start, length)


def test_an_entry_over_the_ceiling_is_not_read_in_slices(
    zim_dir: Path, api: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each slice costs libzim a pass over the whole entry, so the ceiling for whole reads holds."""
    archive = open_archive(str(zim_dir / SRC / SAMPLE_GEN_2 / "upstream/wikipedia_en_2026-09.zim"))
    monkeypatch.setattr(zimread, "MAX_SEND_BYTES", 1000)
    assert read_slice(archive, "media/song.mp3", 0, 5) is None
    monkeypatch.setattr(browse, "MAX_SEND_BYTES", 1000)
    r = api.get(f"{BASE}/media/song.mp3", headers={"Range": "bytes=0-9"})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "asset_too_large"
    assert api.head(f"{BASE}/media/song.mp3").status_code == 404
    assert api.get(f"{BASE}/media/tune.mid").status_code == 200  # 4 bytes


def test_the_worker_pool_answers_stat_and_slices(zim_dir: Path, api: httpx.Client) -> None:
    file = str(zim_dir / SRC / SAMPLE_GEN_2 / "upstream/wikipedia_en_2026-09.zim")
    pool = ZimProcessPool(workers=1, threads=2, timeout=30)
    try:
        found = pool.stat(file, "media/film.mp4")
        assert found is not None
        assert (found.mimetype, found.size) == ("video/mp4", len(FILM))
        assert pool.stat(file, "media/none.mp4") is None
        assert pool.read_range(file, "media/film.mp4", len(FILM) - 7, 100) == FILM[-7:]
        assert pool.read_range(file, "media/film.mp4", 0, 64 * RANGE_CHUNK) == FILM[:RANGE_CHUNK]
        assert pool.read_range(file, "media/none.mp4", 0, 5) is None
    finally:
        pool.close()


# --- the route ------------------------------------------------------------------------------------


def test_a_recording_is_sent_inline_with_validators_and_never_read_whole(
    api: httpx.Client, reader: _WatchedReader
) -> None:
    r = api.get(f"{BASE}/media/song.mp3")
    assert r.status_code == 200
    assert r.content == SONG
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.headers["content-length"] == str(len(SONG))
    assert "content-encoding" not in r.headers  # the client offered gzip
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-disposition"] == "inline; filename*=UTF-8''song.mp3"
    assert "immutable" in r.headers["cache-control"]
    assert r.headers["etag"].startswith('"')
    assert r.headers["x-content-type-options"] == "nosniff"
    assert any("sandbox" in p for p in r.headers.get_list("content-security-policy"))
    assert "media/song.mp3" not in reader.whole
    # The type's case and parameters, and a "?_=1" in the entry's name (a WordPress player's link).
    odd = api.get(f"{BASE}/media/song.mp3%3F_%3D1", headers={"Range": "bytes=1-2"})
    assert (odd.status_code, odd.content, odd.headers["content-type"]) == (206, SONG[1:3], "audio/mpeg")
    assert odd.headers["etag"] != r.headers["etag"]


def test_a_range_is_answered_with_206(api: httpx.Client) -> None:
    url = f"{BASE}/media/song.mp3"
    r = api.get(url, headers={"Range": "bytes=10-19"})
    assert r.status_code == 206
    assert r.content == SONG[10:20]
    assert r.headers["content-range"] == f"bytes 10-19/{len(SONG)}"
    assert r.headers["content-length"] == "10"
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-type"] == "audio/mpeg"
    tail = api.get(url, headers={"Range": "bytes=-5"})
    assert (tail.status_code, tail.content) == (206, SONG[-5:])
    assert tail.headers["content-range"] == f"bytes {len(SONG) - 5}-{len(SONG) - 1}/{len(SONG)}"
    past = api.get(url, headers={"Range": f"bytes=3000-{10**9}"})  # a slice past the end stops at it
    assert (past.status_code, past.content) == (206, SONG[3000:])
    assert past.headers["content-range"] == f"bytes 3000-{len(SONG) - 1}/{len(SONG)}"
    pdf = api.get(f"{BASE}/docs/score.pdf", headers={"Range": "bytes=0-8"})
    assert (pdf.status_code, pdf.content) == (206, b"%PDF-1.4 ")
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["content-disposition"].startswith("inline;")
    assert pdf.headers.get_list("content-security-policy") == ["default-src 'none'; frame-ancestors 'self'"]


def test_what_cannot_be_answered_is_416(api: httpx.Client, reader: _WatchedReader) -> None:
    url = f"{BASE}/media/song.mp3"
    before = len(reader.slices)
    for asked in (f"bytes={len(SONG)}-", "bytes=0-1,5-6", "bytes=a-b", "bytes=9-3", "bytes=-0"):
        r = api.get(url, headers={"Range": asked})
        assert r.status_code == 416, asked
        assert r.headers["content-range"] == f"bytes */{len(SONG)}"
        assert r.json()["error"]["code"] == "range_not_satisfiable"
        # Never the file's year-long header: a cache keyed by the address would keep the refusal.
        assert r.headers["cache-control"] == "no-store"
        assert "etag" not in r.headers
    assert len(reader.slices) == before  # refused without a read
    # Another unit is ignored (RFC 9110): the whole file. The unit's name is in any case.
    other = api.get(url, headers={"Range": "items=0-1"})
    assert (other.status_code, other.content) == (200, SONG)
    upper = api.get(url, headers={"Range": "Bytes=0-1"})
    assert (upper.status_code, upper.content) == (206, SONG[:2])
    empty = api.get(f"{BASE}/media/empty.mp3", headers={"Range": "bytes=0-"})
    assert empty.status_code == 416
    assert empty.headers["content-range"] == "bytes */0"
    assert api.get(f"{BASE}/media/empty.mp3").status_code == 200


def test_one_response_carries_at_most_its_cap_in_chunks(api: httpx.Client, reader: _WatchedReader) -> None:
    """A player asks for "bytes=0-": it gets the first 8 MiB and asks again; the reader is asked for
    a chunk at a time and the whole film is never in one place."""
    url = f"{BASE}/media/film.mp4"
    del reader.slices[:]
    r = api.get(url, headers={"Range": "bytes=0-"})
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 0-{MAX_RANGE_BYTES - 1}/{len(FILM)}"
    assert r.headers["content-length"] == str(MAX_RANGE_BYTES)
    assert r.content == FILM[:MAX_RANGE_BYTES]
    assert [(s, n) for _, s, n in reader.slices] == [(i * RANGE_CHUNK, RANGE_CHUNK) for i in range(8)]
    rest = api.get(url, headers={"Range": f"bytes={MAX_RANGE_BYTES}-"})
    assert rest.content == FILM[MAX_RANGE_BYTES:]
    assert rest.headers["content-range"] == f"bytes {MAX_RANGE_BYTES}-{len(FILM) - 1}/{len(FILM)}"
    # Without a Range (a download) the whole file is sent, still a chunk at a time.
    del reader.slices[:]
    whole = api.get(url)
    assert whole.status_code == 200
    assert whole.headers["content-length"] == str(len(FILM))
    assert whole.content == FILM
    assert len(reader.slices) == 9
    assert all(n <= RANGE_CHUNK for _, _, n in reader.slices)
    assert "media/film.mp4" not in reader.whole


def test_head_and_conditional_requests(api: httpx.Client, reader: _WatchedReader) -> None:
    url = f"{BASE}/media/song.mp3"
    del reader.slices[:]
    head = api.head(url)
    assert head.status_code == 200
    assert head.headers["content-length"] == str(len(SONG))
    assert head.headers["accept-ranges"] == "bytes"
    assert head.headers["content-type"] == "audio/mpeg"
    assert head.content == b""
    etag = head.headers["etag"]
    ranged = api.head(url, headers={"Range": "bytes=0-0"})  # a range is for GET: HEAD says the whole
    assert (ranged.status_code, ranged.headers["content-length"]) == (200, str(len(SONG)))
    assert "content-range" not in ranged.headers
    same = api.get(url, headers={"If-None-Match": etag})
    assert (same.status_code, same.content, same.headers["etag"]) == (304, b"", etag)
    assert reader.slices == []  # none of these read a byte of the recording
    assert api.get(url, headers={"If-None-Match": '"other"'}).status_code == 200
    # A PDF's 304 carries the policy its 200 does (it is framed by our pages), not the sandbox.
    pdf = api.get(f"{BASE}/docs/score.pdf")
    again = api.get(f"{BASE}/docs/score.pdf", headers={"If-None-Match": pdf.headers["etag"]})
    assert again.status_code == 304
    assert again.headers.get_list("content-security-policy") == pdf.headers.get_list(
        "content-security-policy"
    )
    assert again.headers.get_list("content-security-policy") == ["default-src 'none'; frame-ancestors 'self'"]
    held = api.get(url, headers={"Range": "bytes=0-3", "If-Range": etag})
    assert (held.status_code, held.content) == (206, SONG[:4])
    stale = api.get(url, headers={"Range": "bytes=0-3", "If-Range": '"an-older-release"'})
    assert (stale.status_code, stale.content) == (200, SONG)  # the whole file as it is now
    assert "content-range" not in stale.headers
    # A picture answers HEAD too (it was 405), and is read as before.
    pic = api.head(f"{BASE}/I/pic.svg")
    assert pic.status_code == 200
    assert pic.headers["content-type"].startswith("image/svg+xml")
    assert int(pic.headers["content-length"]) > 0
    assert pic.content == b""
    assert api.get(f"{BASE}/I/pic.svg").status_code == 200


def test_other_files_are_downloads_and_code_is_never_served(api: httpx.Client) -> None:
    mid = api.get(f"{BASE}/media/tune.mid")  # a recording no browser plays
    assert (mid.status_code, mid.content) == (200, b"MThd")
    assert mid.headers["content-disposition"] == "attachment; filename*=UTF-8''tune.mid"
    rar = api.get(f"{BASE}/docs/pack.rar", headers={"Range": "bytes=0-3"})
    assert (rar.status_code, rar.content) == (206, b"Rar!")
    assert rar.headers["content-disposition"].startswith("attachment;")
    chm = api.get(f"{BASE}/docs/help.chm")
    assert (chm.status_code, chm.content) == (200, b"ITSF")
    assert chm.headers["content-disposition"].startswith("attachment;")
    note = api.get(f"{BASE}/docs/note.txt")  # its own charset, not one made up here
    assert note.headers["content-type"] == "text/plain; charset=iso-8859-1"
    feed = api.get(f"{BASE}/docs/feed.xml")
    assert feed.status_code == 200
    assert feed.headers["content-type"] == "application/octet-stream"
    assert feed.headers["content-disposition"].startswith("attachment;")
    for path in (
        "code/upper.js",
        "code/x.js",
        "code/one-five.js",
        "code/jscript.js",
        "code/odd.js",
        "code/page.htm",
        "code/fragment",
        "code/page.xhtml",
        "code/s.css",
        "A/Home",
    ):
        for method in ("GET", "HEAD"):
            bad = api.request(method, f"{BASE}/{path}", headers={"Range": "bytes=0-"})
            assert bad.status_code == 404, path
        assert api.get(f"{BASE}/{path}").json()["error"]["code"] == "asset_not_found"


def test_the_fake_store_refuses_code_by_the_same_rule() -> None:
    """A store that is not a ZIM store (the sample backend) goes the old way, under the same rule."""
    from wsp_api.testing.browse import InMemoryAssetStore
    from wsp_core.model import Asset

    services = browse_services()
    assert isinstance(services.assets, InMemoryAssetStore)
    services.assets.files[(SRC, SAMPLE_GEN_2, "I/up.js")] = Asset(b"alert(1)", "Text/JavaScript")
    services.assets.files[(SRC, SAMPLE_GEN_2, "I/x.js")] = Asset(b"alert(1)", "text/x-javascript")
    services.assets.files[(SRC, SAMPLE_GEN_2, "I/p.htm")] = Asset(b"<p>", "Text/HTML")
    with local_client(create_app(services)) as c:
        for path in ("I/up.js", "I/x.js", "I/p.htm"):
            assert c.get(f"{BASE}/{path}").status_code == 404, path
        assert c.get(f"{BASE}/I/enigma.png").status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "../../../../etc/passwd",
        "%2e%2e/%2e%2e/%2e%2e/etc/passwd",
        "..%2f..%2f..%2fetc%2fpasswd",
        "media/../../../../../etc/passwd",
        "/etc/passwd",
        "%2fetc%2fpasswd",
        "media/song.mp3/../../../../etc/hostname",
        "..%5c..%5cetc%5cpasswd",
    ],
)
def test_a_path_names_an_entry_never_a_file(api: httpx.Client, path: str) -> None:
    for headers in ({}, {"Range": "bytes=0-9"}):
        r = api.get(f"{BASE}/{path}", headers=headers)
        assert r.status_code in (404, 307), path  # 307: the client folded the dots away
        assert b"root:" not in r.content


def test_few_slices_are_read_at_once(tmp_path: Path) -> None:
    """Six players at once: no more than the read turns are in the ZIM reader together, so pages keep
    the rest of the pool; all six are answered."""
    watched = _WatchedReader()
    watched.gate = threading.Event()
    app = create_app(_services(tmp_path, watched))

    async def run() -> list[httpx.Response]:
        async with local_async_client(app) as c:
            tasks = [
                asyncio.create_task(c.get(f"{BASE}/media/song.mp3", headers={"Range": f"bytes={i}-{i + 9}"}))
                for i in range(6)
            ]
            for _ in range(200):  # until the turns are taken and the rest wait
                await asyncio.sleep(0.01)
                if watched.active >= browse.MAX_RANGE_READS:
                    break
            await asyncio.sleep(0.2)
            assert watched.active == browse.MAX_RANGE_READS
            page = await c.get(f"{BASE}/I/pic.svg")  # a page's picture is not behind the recordings
            assert page.status_code == 200
            assert watched.gate is not None
            watched.gate.set()
            return list(await asyncio.gather(*tasks))

    answers = asyncio.run(run())
    assert [a.status_code for a in answers] == [206] * 6
    assert [a.content for a in answers] == [SONG[i : i + 10] for i in range(6)]
    assert watched.most == browse.MAX_RANGE_READS


def test_a_read_that_gets_no_turn_is_told_to_come_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watched = _WatchedReader()
    watched.gate = threading.Event()
    monkeypatch.setattr(browse, "RANGE_READ_WAIT", 0.2)
    app = create_app(_services(tmp_path, watched))

    async def run() -> httpx.Response:
        async with local_async_client(app) as c:
            held = [
                asyncio.create_task(c.get(f"{BASE}/media/song.mp3", headers={"Range": f"bytes={i}-{i}"}))
                for i in range(browse.MAX_RANGE_READS)
            ]
            for _ in range(200):
                await asyncio.sleep(0.01)
                if watched.active >= browse.MAX_RANGE_READS:
                    break
            late = await c.get(f"{BASE}/media/song.mp3", headers={"Range": "bytes=9-9"})
            assert watched.gate is not None
            watched.gate.set()
            await asyncio.gather(*held)
            return late

    late = asyncio.run(run())
    assert late.status_code == 503
    assert late.json()["error"]["code"] == "busy"
    assert late.headers["retry-after"]


def test_a_reader_who_hangs_up_does_not_free_a_turn_its_read_still_holds(tmp_path: Path) -> None:
    """The turn goes back when the read ends: six players that hang up mid-read left six threads in
    the archive against two turns (2026-11-27 review)."""
    watched = _WatchedReader()
    watched.gate = threading.Event()
    app = create_app(_services(tmp_path, watched))
    cap = browse.MAX_RANGE_READS

    async def run() -> list[httpx.Response]:
        async with local_async_client(app) as c:

            def ask(i: int) -> "asyncio.Task[httpx.Response]":
                return asyncio.create_task(
                    c.get(f"{BASE}/media/song.mp3", headers={"Range": f"bytes={i}-{i}"})
                )

            gone = [ask(i) for i in range(cap)]
            for _ in range(200):
                await asyncio.sleep(0.01)
                if watched.active >= cap:
                    break
            assert watched.active == cap
            for task in gone:  # the readers hang up; their reads are still in the archive
                task.cancel()
            await asyncio.gather(*gone, return_exceptions=True)
            later = [ask(10 + i) for i in range(4)]
            await asyncio.sleep(0.4)
            assert watched.active == cap  # none of the four got in past the reads still running
            assert watched.gate is not None
            watched.gate.set()
            return list(await asyncio.gather(*later))

    answers = asyncio.run(run())
    assert [a.status_code for a in answers] == [206] * 4
    assert watched.most == cap
