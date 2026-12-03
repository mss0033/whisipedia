"""The library snapshot (audit 2026-10-11 #4, #5, #11): metadata read off the request path."""

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from starlette.testclient import TestClient

from wsp_api import ApiSettings, create_app
from wsp_api.errors import ApiError
from wsp_api.snapshot import LibraryState, Refreshed, StateSettings, build_snapshot, memoize_domains
from wsp_api.testing import local_client
from wsp_api.testing.fakes import CountingVault, InMemoryLedger, InMemoryVault, sample_services
from wsp_api.views import Library
from wsp_core.model import Generation, GenerationStatus
from wsp_core.ports import Ledger, Vault

BASE = "http://127.0.0.1:8737"


def _counting() -> tuple[Any, CountingVault]:
    services = sample_services()
    vault = CountingVault(cast(InMemoryVault, services.vault))
    return replace(services, vault=cast(Vault, vault)), vault


def test_in_process_reuses_the_snapshot_for_its_period() -> None:
    services, vault = _counting()
    with local_client(create_app(services, ApiSettings(snapshot_seconds=30))) as c:
        for _ in range(3):
            assert c.get("/v1/sources").status_code == 200
            assert c.get("/v1/system").status_code == 200
    reads = [name for name, _ in vault.calls if name == "current"]
    assert len(reads) == len(services.sources)  # one pass over the sources, not one per request


def test_tests_see_vault_changes_at_once() -> None:
    services = sample_services()
    vault = cast(InMemoryVault, services.vault)
    with local_client(create_app(services)) as c:  # snapshot_seconds=0: rebuilt per request
        before = c.get("/v1/sources/rfc").json()["current_generation"]
        vault.add(
            Generation("rfc", "2099-01-01", GenerationStatus.SEALED, sealed_at=datetime.now(UTC)),
            promote=True,
        )
        assert c.get("/v1/sources/rfc").json()["current_generation"] == "2099-01-01" != before


class _SlowLedger(InMemoryLedger):
    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def verify(self) -> bool:
        self.release.wait(10)
        return super().verify()


def test_server_never_blocks_on_the_ledger_replay() -> None:
    services, vault = _counting()
    ledger = _SlowLedger()
    for e in services.ledger.events():
        ledger.append(e.kind, e.subject, e.data)
    services = replace(services, ledger=cast(Ledger, ledger))
    app = create_app(services, ApiSettings(background=True, snapshot_seconds=3600, ops_seconds=3600))
    with TestClient(app, base_url=BASE) as c:
        t0 = time.monotonic()
        first = c.get("/v1/system").json()
        assert time.monotonic() - t0 < 5
        assert first["ledger_ok"] is None  # "unknown" while the replay runs
        vault.calls.clear()
        assert c.get("/v1/sources").status_code == 200
        assert c.get("/v1/sources/rfc/generations").status_code == 200
        assert vault.calls == []  # served from memory
        ledger.release.set()
        deadline = time.monotonic() + 10
        while c.get("/v1/system").json()["ledger_ok"] is None:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert c.get("/v1/system").json()["ledger_ok"] is True


def test_health_is_async_and_answers_while_the_nas_executor_is_saturated() -> None:
    services = sample_services()
    gate = threading.Event()
    calls = {"n": 0}

    class StuckDocs:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        def get(self, doc_id: Any, *, at_generation: str | None = None) -> Any:
            calls["n"] += 1
            gate.wait(10)
            return self.inner.get(doc_id, at_generation=at_generation)

        def history(self, doc_id: Any) -> Any:
            return self.inner.history(doc_id)

    services = replace(services, documents=cast(Any, StuckDocs(services.documents)))
    settings = ApiSettings(nas_workers=2, nas_queue=1, nas_timeout_seconds=0.3)
    app = create_app(services, settings)
    with TestClient(app, base_url=BASE) as c:
        results: list[int] = []

        def view() -> None:
            results.append(c.get("/v1/documents/wsp%3Arfc%2F9110").status_code)

        threads = [threading.Thread(target=view) for _ in range(6)]
        for t in threads:
            t.start()
        time.sleep(0.1)
        t0 = time.monotonic()
        assert c.get("/v1/health").status_code == 200
        assert time.monotonic() - t0 < 1
        for t in threads:
            t.join(10)
        gate.set()
        assert sorted(results) == [503] * 6  # 3 admitted then timed out, 3 shed at once
        busy = c.get("/v1/documents/wsp%3Arfc%2F9110")  # slots free again once the stuck reads end
        deadline = time.monotonic() + 5
        while busy.status_code == 503 and time.monotonic() < deadline:
            time.sleep(0.05)
            busy = c.get("/v1/documents/wsp%3Arfc%2F9110")
        assert busy.status_code == 200
        assert busy.headers.get("retry-after") is None


def test_shed_and_timed_out_requests_carry_retry_after() -> None:
    services = sample_services()

    class Slow:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        def get(self, doc_id: Any, *, at_generation: str | None = None) -> Any:
            time.sleep(0.5)
            return self.inner.get(doc_id, at_generation=at_generation)

        def history(self, doc_id: Any) -> Any:
            return self.inner.history(doc_id)

    services = replace(services, documents=cast(Any, Slow(services.documents)))
    with local_client(create_app(services, ApiSettings(nas_timeout_seconds=0.1))) as c:
        r = c.get("/v1/documents/wsp%3Arfc%2F9110")
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "timeout"
        assert r.headers["retry-after"] == "5"


def test_executor_threads_never_hold_up_process_exit() -> None:
    """A read stuck on a dead SMB mount must not keep the API (or a test run) from exiting."""
    before = {t.ident for t in threading.enumerate()}
    with local_client(create_app(sample_services())) as c:
        assert c.get("/v1/documents/wsp%3Arfc%2F9110").status_code == 200
        assert c.get("/v1/search", params={"q": "turing"}).status_code == 200
    new = [t for t in threading.enumerate() if t.ident not in before and t.is_alive()]
    assert new
    assert all(t.daemon for t in new)


def test_a_landing_page_that_cannot_be_read_yet_is_retried() -> None:
    """A cold open of a 100 GB ZIM over SMB outlasted the reader's timeout on the real library: the
    failure must not be remembered as "no landing page"."""
    from wsp_api.zimread import ZimUnavailable

    services = sample_services()
    lib = Library(services, ApiSettings(background=True))
    answers: list[str | Exception] = [ZimUnavailable("timed out"), "A/Main"]

    class Finder:
        def home(self, source_id: str, generation_id: str) -> str | None:
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    lib.state.home_finder = Finder()
    snap = lib.state.core.refresh()
    zim = next(s for s in services.sources if s.adapter == "kiwix-opds")
    current = snap.source(zim.id).current
    lib.state._find_homes(snap)  # pyright: ignore[reportPrivateUsage]
    assert lib.state.home_doc_id(zim, current) is None
    lib.state._find_homes(snap)  # pyright: ignore[reportPrivateUsage]
    assert lib.state.home_doc_id(zim, current) == f"wsp:{zim.id}/A/Main"


def test_the_refresher_opens_a_landing_archive_before_reading_its_page() -> None:
    services = sample_services()
    lib = Library(services, ApiSettings(background=True))
    calls: list[str] = []

    class Finder:
        def open_landing(self, source_id: str, generation_id: str) -> None:
            calls.append(f"open {source_id}")

        def home(self, source_id: str, generation_id: str) -> str | None:
            calls.append(f"home {source_id}")
            return "A/Main"

    lib.state.home_finder = Finder()
    snap = lib.state.core.refresh()
    lib.state._find_homes(snap)  # pyright: ignore[reportPrivateUsage]
    zims = [s.id for s in services.sources if s.adapter == "kiwix-opds"]
    assert zims
    assert calls[:2] == [f"open {calls[0].split()[1]}", f"home {calls[0].split()[1]}"]
    assert len(calls) == 2 * len(zims)


def test_warming_up_is_a_503_not_a_hang() -> None:
    services = sample_services()
    lib = Library(services, ApiSettings(background=True))
    state = LibraryState(
        vault=services.vault,
        specs=services.sources,
        catalog=lib.catalog,
        ledger=services.ledger,
        ops=None,
        clock=services.clock,
        settings=StateSettings(background=True, snapshot_seconds=60, wait_seconds=0.05),
    )
    with pytest.raises(ApiError) as err:  # never started: no snapshot to serve
        state.snapshot()
    assert (err.value.status, err.value.code) == (503, "warming_up")
    state.core.refresh()
    assert state.snapshot().source("rfc").current is not None


def test_a_failing_source_keeps_its_last_known_state() -> None:
    services = sample_services()
    lib = Library(services)
    good = build_snapshot(services.vault, services.sources, lib.catalog)

    class Flaky:
        def __getattr__(self, name: str) -> Any:
            return getattr(services.vault, name)

        def generations(self, source_id: str) -> Any:
            if source_id == "rfc":
                raise OSError("Host is down")
            return services.vault.generations(source_id)

    later = build_snapshot(cast(Any, Flaky()), services.sources, lib.catalog, good)
    assert later.source("rfc").current == good.source("rfc").current
    assert later.source("rfc").error == "Host is down"
    assert later.source("gutenberg").error is None


def test_refreshed_is_single_flight_in_process() -> None:
    builds: list[int] = []

    def build() -> int:
        builds.append(1)
        time.sleep(0.2)
        return len(builds)

    value = Refreshed("x", build, every=60, background=False)
    got: list[int | None] = []
    threads = [threading.Thread(target=lambda: got.append(value.get())) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert builds == [1]
    assert got == [1] * 16


def test_background_refresh_publishes_new_values_atomically() -> None:
    n = {"v": 0}

    def build() -> dict[str, int]:
        n["v"] += 1
        return {"a": n["v"], "b": n["v"]}  # a reader must never see a half-built value

    value = Refreshed("x", build, every=0.01, background=True)
    assert value.get() is None
    value.start()
    deadline = time.monotonic() + 5
    seen = 0
    while seen < 5 and time.monotonic() < deadline:
        cur = value.get()
        if cur is not None:
            assert cur["a"] == cur["b"]
            seen = cur["a"]
    value.stop()
    assert seen >= 5


def test_domain_lookups_are_memoized(tmp_path: Path) -> None:
    class Vault:
        def __init__(self) -> None:
            self.listings = 0

        def domain_of(self, source_id: str) -> str:
            self.listings += 1
            return "encyclopedia"

        def source_dir(self, source_id: str) -> Path:
            return tmp_path / self.domain_of(source_id) / source_id

    v = Vault()
    assert memoize_domains(v, ttl=60)
    for _ in range(10):
        v.source_dir("wiki")
        v.domain_of("wiki")
    assert v.listings == 1
    assert not memoize_domains(object())


def test_archives_other_pages_render_with_open_first() -> None:
    from wsp_api.snapshot import warm_order
    from wsp_core.model import SourceSpec, SourceStatus, Tier

    def spec(sid: str, **access: object) -> SourceSpec:
        return SourceSpec(
            id=sid,
            name=sid,
            tier=Tier.T1,
            status=SourceStatus.ACTIVE,
            license="x",
            legal_basis="x",
            domain=("encyclopedia",),
            adapter="kiwix-opds",
            raw={"access": {"adapter": "kiwix-opds", **access}},
        )

    specs = [
        spec("askubuntu"),
        spec("dump", rendition=[{"lang": "en", "source": "wikipedia-en-zim"}]),
        spec("stackexchange"),
        spec("wikipedia-en-zim"),
    ]
    assert [s.id for s in warm_order(specs)] == ["wikipedia-en-zim", "askubuntu", "dump", "stackexchange"]


def _art(source: str, gen: str, name: str, size: int) -> Any:
    from pathlib import PurePosixPath

    from wsp_core.model import Artifact

    return Artifact(source, gen, PurePosixPath(f"upstream/{name}"), size, "0" * 64, "0" * 64)


def test_the_snapshot_keeps_older_generations_without_their_files_and_reads_one_when_asked() -> None:
    """2026-10-23: every file of every generation in memory grew with the library (505,000 artifacts,
    twice during a refresh). Lists keep sizes; a page that needs an older generation's files gets them."""
    from wsp_api.seams import full_generation
    from wsp_api.snapshot import FULL_ARTIFACTS, SnapshotVault

    services = sample_services()
    vault = cast(InMemoryVault, services.vault)
    old = Generation(
        "rfc",
        "2020-01-01",
        GenerationStatus.SEALED,
        (_art("rfc", "2020-01-01", "a.txt", 10), _art("rfc", "2020-01-01", "b.txt", 5)),
    )
    vault.add(old)
    lib = Library(services)
    snap = build_snapshot(services.vault, services.sources, lib.catalog)
    st = snap.source("rfc")
    listed = next(g for g in st.generations if g.generation_id == "2020-01-01")
    assert listed.artifacts == ()
    assert st.sizes["2020-01-01"] == (2, 15)
    assert st.current == services.vault.current("rfc")  # the served generation as the vault has it

    class _State:
        def snapshot(self) -> Any:
            return snap

    view = SnapshotVault(cast(Any, _State()), services.vault)
    full = full_generation(view, listed)
    assert [str(a.relpath) for a in full.artifacts] == ["upstream/a.txt", "upstream/b.txt"]
    assert full_generation(view, listed) is full  # read once, then kept
    assert full_generation(services.vault, old) is old  # a plain vault lists them already
    assert FULL_ARTIFACTS > 0


def test_generation_lists_show_sizes_from_the_snapshot(client: Any) -> None:
    body = client.get("/v1/sources/rfc/generations").json()
    assert body["items"]
    assert all(item["artifact_count"] >= 0 and item["total_bytes"] >= 0 for item in body["items"])


def test_a_partitioned_sources_size_comes_from_the_sizes_when_its_members_are_light() -> None:
    """CIA's batches will be a million files: members are kept without their artifacts too."""
    from wsp_api import convert

    spec = sample_services().sources[0]
    members = [
        Generation(
            spec.id, "2026-10-20.b0001", GenerationStatus.SEALED, (), datetime(2026, 10, 20, tzinfo=UTC)
        ),
        Generation(
            spec.id, "2026-10-21.b0002", GenerationStatus.SEALED, (), datetime(2026, 10, 21, tzinfo=UTC)
        ),
    ]
    sizes = {"2026-10-20.b0001": (9000, 4_000_000_000), "2026-10-21.b0002": (8000, 3_000_000_000)}
    info = convert.source_info(spec, None, members=members, sizes=sizes)
    assert info.bytes == 7_000_000_000
    assert info.current_generation == "2026-10-21.b0002"


# --- the archives readers ask for first are opened at once after a start (2026-12-03) ---


class _Opens:
    """A home finder that records what it is asked to open (and never has a landing page)."""

    def __init__(self, result: bool | Exception | None = True) -> None:
        self.calls: list[tuple[str, str]] = []
        self.result = result

    def open_landing(self, source_id: str, generation_id: str) -> bool | None:
        self.calls.append((source_id, generation_id))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def home(self, source_id: str, generation_id: str) -> str | None:
        return None


def _rendered_with_zims(
    count: int = 1, **state: Any
) -> tuple[LibraryState, _Opens, list[str], threading.Event]:
    """A server's state over the sample library where ``count`` Kiwix sources are what another
    source's pages render with, with a snapshot kept from the last run, and a vault whose reads
    wait for the event: the first snapshot build after the start does not end before it is set."""
    services = sample_services()
    kiwix = next(s for s in services.sources if s.adapter == "kiwix-opds")
    current = services.vault.current(kiwix.id)
    assert current is not None
    zims = [replace(kiwix, id=f"zim{n}", name=f"zim{n}") for n in range(count)]
    vault = cast(InMemoryVault, services.vault)
    for z in zims:
        vault.add(replace(current, source_id=z.id), promote=True)
    rules = [{"source": z.id} for z in zims]
    dump = replace(
        next(s for s in services.sources if s.adapter != "kiwix-opds"),
        id="dump",
        name="dump",
        raw={"access": {"rendition": rules}},
    )
    specs = (*services.sources, *zims, dump)
    lib = Library(services)
    seed = build_snapshot(services.vault, specs, lib.catalog)
    catalog = lib.catalog
    lib.close()
    building = threading.Event()

    class SlowVault:
        def __getattr__(self, name: str) -> Any:
            building.wait(10)
            return getattr(services.vault, name)

    made = LibraryState(
        vault=cast(Any, SlowVault()),
        specs=specs,
        catalog=catalog,
        ledger=services.ledger,
        ops=None,
        clock=services.clock,
        settings=StateSettings(background=True, snapshot_seconds=3600, ops_seconds=3600),
        **state,
    )
    made.core.seed(seed)
    finder = _Opens()
    made.home_finder = finder
    return made, finder, [z.id for z in zims], building


def test_the_archives_asked_for_first_are_opened_at_the_start_not_after_the_first_snapshot(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """2026-12-03: the opener ahead of readers follows a snapshot build, and the first after a start
    took ten minutes; a reader 12 s after the restart started the 119 GB Wikipedia's open with
    their own request. With a snapshot kept from the last run, the archives other sources' pages
    render with are opened at once, and the log says so, one line each."""
    state, finder, zims, building = _rendered_with_zims()
    with caplog.at_level("WARNING", logger="wsp_api.snapshot"):
        state.start()
        try:
            deadline = time.monotonic() + 5
            while not finder.calls and time.monotonic() < deadline:
                time.sleep(0.01)
            assert [source for source, _ in finder.calls] == zims
            assert state.core.errors == 0
            assert state.core.age() is not None
            assert cast(float, state.core.age()) > 3600, (
                "still the kept snapshot: the first build has not ended"
            )
            deadline = time.monotonic() + 5
            while not caplog.messages and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            building.set()
            state.stop()
    lines = [m for m in caplog.messages if m.startswith("opened ")]
    assert len(lines) == 1
    assert lines[0].startswith(f"opened {zims[0]}/")
    assert lines[0].endswith(" after the start in 0 s")


def test_only_a_few_archives_are_opened_at_the_start_and_none_without_a_snapshot_or_a_storage() -> None:
    from wsp_api.snapshot import FIRST_OPENS

    state, finder, zims, building = _rendered_with_zims(FIRST_OPENS + 3)
    building.set()
    assert state.open_first(state.core.peek()) == FIRST_OPENS
    assert [source for source, _ in finder.calls] == zims[:FIRST_OPENS], "registry order, one at a time"

    state, finder, _, building = _rendered_with_zims(2, storage_ok=lambda: False)
    building.set()
    assert state.open_first(state.core.peek()) == 0
    assert finder.calls == [], "a storage that does not answer opens nothing"

    state, finder, _, building = _rendered_with_zims(2)
    building.set()
    assert state.open_first(None) == 0  # a first start: no snapshot kept
    assert finder.calls == []


def test_an_archive_that_does_not_open_at_the_start_does_not_stop_the_others(
    caplog: pytest.LogCaptureFixture,
) -> None:
    state, finder, zims, building = _rendered_with_zims(2)
    building.set()
    finder.result = OSError("Host is down")
    with caplog.at_level("WARNING", logger="wsp_api.snapshot"):
        assert state.open_first(state.core.peek()) == 0
    assert [source for source, _ in finder.calls] == zims
    assert sum("could not open" in m for m in caplog.messages) == 2
    finder.calls.clear()
    finder.result = False  # the reader said no (a timeout): logged, and the next is tried
    with caplog.at_level("WARNING", logger="wsp_api.snapshot"):
        assert state.open_first(state.core.peek()) == 0
    assert [source for source, _ in finder.calls] == zims


def test_a_stop_while_an_archive_is_being_opened_at_the_start_says_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verification of D1b: a restart during the first opens closes the reader under the opener,
    which answers "not open" (or raises). That is the stop, not an archive that does not open: no
    line in the log, and the next archive is not tried."""
    for result in (False, RuntimeError("ZIM reader closed")):
        state, finder, zims, building = _rendered_with_zims(2)
        building.set()
        opening = threading.Event()
        closed = threading.Event()

        def open_landing(
            source_id: str,
            generation_id: str,
            finder: _Opens = finder,
            result: bool | Exception = result,
            opening: threading.Event = opening,
            closed: threading.Event = closed,
        ) -> bool | None:
            finder.calls.append((source_id, generation_id))
            opening.set()
            closed.wait(5)
            if isinstance(result, Exception):
                raise result
            return result

        finder.open_landing = open_landing  # type: ignore[method-assign]
        done: list[int] = []
        caplog.clear()
        with caplog.at_level("WARNING", logger="wsp_api.snapshot"):

            def run(state: LibraryState = state, done: list[int] = done) -> None:
                done.append(state.open_first(state.core.peek()))

            opener = threading.Thread(target=run)
            opener.start()
            assert opening.wait(5)
            state.stop()
            closed.set()
            opener.join(5)
        assert done == [0]
        assert [source for source, _ in finder.calls] == zims[:1]
        assert caplog.messages == []
