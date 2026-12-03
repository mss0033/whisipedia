"""``/v1/system/memory``: where the API's memory is (2026-10-23: 4.3 GB after 26 hours, every cache
bounded, and nothing said which part grew)."""

from __future__ import annotations

import tracemalloc
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from wsp_api import memory


def test_the_memory_report_names_each_part(client: httpx.Client) -> None:
    r = client.get("/v1/system/memory")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {
        "process_mb",
        "glibc",
        "arrow",
        "readers",
        "maps",
        "cgroup",
        "children",
        "counts",
        "python",
    }
    # Which allocator the resident memory sits in: glibc's counters see glibc only.
    assert body["maps"]["glibc_main_heap"]["resident_mb"] >= 0
    assert sum(kind["resident_mb"] for kind in body["maps"].values()) > 0
    assert body["counts"]["threads"] >= 1
    assert body["counts"]["open_files"] > 0
    assert isinstance(body["children"], list)
    assert body["process_mb"]["VmRSS"] > 0
    assert body["glibc"]["in_use_mb"] >= 0
    assert body["arrow"]["allocated_mb"] >= 0
    assert body["python"]["objects"] > 0
    assert body["python"]["types"]["dict"] > 0  # live objects by type: what grows between reports
    assert "WSP_DIAG_TRACEMALLOC" in body["python"]["tracing"]  # off unless asked for


def test_tracing_is_turned_on_only_when_asked_and_then_names_lines() -> None:
    assert not memory.start_tracing_from_env({})
    assert not memory.start_tracing_from_env({"WSP_DIAG_TRACEMALLOC": "no"})
    try:
        assert memory.start_tracing_from_env({"WSP_DIAG_TRACEMALLOC": "3"})
        hold = [bytes(1024) for _ in range(2000)]
        top = memory.report(object())["python"]["top"]
        assert top
        assert any("test_api_memory.py" in row["where"] for row in top)
        del hold
    finally:
        tracemalloc.stop()


def test_trim_says_what_the_process_was_before_and_after(client: httpx.Client) -> None:
    r = client.post("/v1/system/memory/trim")
    assert r.status_code == 200
    body = r.json()
    assert body["before_mb"]["VmRSS"] > 0
    assert body["after_mb"]["VmRSS"] > 0


class _Wrapped:
    """As the server holds the store: ``wsp_cli.bootstrap.RefineryDocuments``."""

    def __init__(self, store: object) -> None:
        self.store = store


class _Holder:
    def __init__(self, rows: list[tuple[str, str, int]], budget: int = 0) -> None:
        self.rows = rows
        self.memory_budget = budget
        self.asked = 0

    def open_readers(self) -> list[tuple[str, str, int]]:
        return list(self.rows)

    def release_idle(self) -> int:
        self.asked += 1
        gone, self.rows = len(self.rows), []
        return gone


def test_the_readers_are_found_where_the_server_keeps_them() -> None:
    """In production the report said ``"readers": null``: it looked for them on the wrapper the
    server gives the routes, not on the store inside it (trawl 2026-11-10, api-perf-security 02)."""
    mb = 1024 * 1024
    store = _Holder([("pubmed", "g7", 300 * mb), ("wikipedia", "g2", 800 * mb)], budget=1536 * mb)
    catalog = _Holder([("open-library", "g1", 50 * mb)])
    readers = memory.report(SimpleNamespace(documents=_Wrapped(store), catalog=catalog))["readers"]
    assert readers["open"] == 2
    assert readers["estimated_mb"] == 1100
    assert readers["budget_mb"] == 1536
    assert readers["largest"][0] == {"source": "wikipedia", "generation": "g2", "estimated_mb": 800}
    assert readers["catalog"]["open"] == 1
    assert readers["catalog"]["estimated_mb"] == 50
    # A store handed over bare (the in-process CLI) is found too; one that holds no readers is not.
    assert memory.report(SimpleNamespace(documents=store))["readers"]["open"] == 2
    assert memory.report(SimpleNamespace(documents=object()))["readers"] is None


def test_the_real_store_behind_the_servers_wrapper_is_reported(tmp_path: Path) -> None:
    from wsp_core.ids import make_doc_id
    from wsp_core.model import DocRecord
    from wsp_index import ParquetDocumentStore, RefineryWriter

    record = DocRecord(
        doc_id=make_doc_id("src", "a"),
        source_id="src",
        native_id="a",
        title="A",
        lang="en",
        license="CC0-1.0",
        text="words",
    )
    with RefineryWriter(tmp_path, "src", "g1") as w:
        w.write([record])
    store = ParquetDocumentStore(tmp_path)
    assert store.get(record.doc_id) is not None
    readers = memory.report(SimpleNamespace(documents=_Wrapped(store)))["readers"]
    assert readers["open"] == 1
    assert readers["largest"][0]["source"] == "src"
    assert readers["budget_mb"] == 1536


def test_the_resident_memory_is_told_by_kind_of_mapping(tmp_path: Path) -> None:
    smaps = tmp_path / "smaps"
    smaps.write_text(
        "2599b000-46f9b000 rw-p 00000000 00:00 0                          [heap]\n"
        "Rss:              540000 kB\nSwap:              20480 kB\n"
        "7f0774000000-7f07b4000000 rw-p 00000000 00:00 0 \n"  # 1 GiB: mimalloc
        "Rss:              150528 kB\nSwap:                  0 kB\n"
        "7f07e4000000-7f07e8000000 rw-p 00000000 00:00 0 \n"  # 64 MiB, aligned: a glibc arena
        "Rss:               64512 kB\nSwap:                  0 kB\n"
        "7f0846b7f000-7f084c67f000 rw-p 00000000 00:00 0 \n"
        "Rss:               92160 kB\nSwap:               1024 kB\n"
        "7f1000000000-7f1040000000 r--s 00000000 08:20 77  /home/x/index/lexical/tantivy/a.pos\n"
        "Rss:             2468864 kB\nSwap:                  0 kB\n"
        "7f2000000000-7f2000100000 rw-s 00000000 00:01 9   /dev/zero (deleted)\n"
        "Rss:                1024 kB\nSwap:                  0 kB\n"
    )
    maps = memory._maps(str(smaps))  # pyright: ignore[reportPrivateUsage]
    assert maps == {
        "anon_gib_reservations": {"resident_mb": 147, "swapped_mb": 0},
        "anon_other": {"resident_mb": 90, "swapped_mb": 1},
        "files": {"resident_mb": 2411, "swapped_mb": 0},
        "glibc_main_heap": {"resident_mb": 527, "swapped_mb": 20},
        "glibc_other_arenas": {"resident_mb": 63, "swapped_mb": 0},
        "shared_memory": {"resident_mb": 1, "swapped_mb": 0},
    }
    assert memory._maps(str(tmp_path / "none")) is None  # pyright: ignore[reportPrivateUsage]


def test_the_cgroup_is_read_from_where_the_process_is(tmp_path: Path) -> None:
    mb = 1024 * 1024
    own = tmp_path / "cgroup"
    own.write_text("0::/user.slice/app.slice/whisipedia-api.service\n")
    base = tmp_path / "sys" / "user.slice" / "app.slice" / "whisipedia-api.service"
    base.mkdir(parents=True)
    (base / "memory.current").write_text(f"{9000 * mb}\n")
    (base / "memory.peak").write_text(f"{10100 * mb}\n")
    (base / "memory.stat").write_text(
        f"anon {2900 * mb}\nfile {6100 * mb}\nkernel 5\nfile_mapped {4700 * mb}\n"
        f"shmem {88 * mb}\nslab {35 * mb}\n"
    )
    assert memory._cgroup(tmp_path / "sys", str(own)) == {  # pyright: ignore[reportPrivateUsage]
        "current": 9000,
        "anon": 2900,
        "file": 6100,
        "file_mapped": 4700,
        "shmem": 88,
        "slab": 35,
        "peak": 10100,
    }
    assert memory._cgroup(tmp_path / "elsewhere", str(own)) is None  # pyright: ignore[reportPrivateUsage]


def test_the_keeper_lets_idle_readers_go_and_trims_only_when_there_is_something_to_give_back() -> None:
    trims: list[int] = []

    def trimmer() -> dict[str, Any]:
        trims.append(1)
        return {"before_mb": {"RssAnon": 5000}, "after_mb": {"RssAnon": 4200}, "seconds": 0.2}

    free = [10]
    store = _Holder([("a", "g", 1), ("b", "g", 1)])
    keeper = memory.Keeper(
        [store.release_idle], every=300, min_free_mb=256, free_mb=lambda: free[0], trimmer=trimmer
    )
    first = keeper.tick()
    assert first["released"] == 2  # readers went, but they left next to nothing free: no trim
    assert first["trim"] is None
    assert store.open_readers() == []
    store.rows = [("c", "g", 1)]
    free[0] = 70  # a reader went and left 64 MB or more free: given back
    assert keeper.tick()["trim"] is not None
    free[0] = 10
    quiet = keeper.tick()
    assert (quiet["released"], quiet["trim"]) == (0, None)  # nothing went, little is kept: no trim
    free[0] = 900  # glibc keeps 900 MB free but resident (the memory log: up to 1.1 GB)
    assert keeper.tick()["trim"] is not None
    assert len(trims) == keeper.trims == 2
    # A trim gives the pages back, but glibc still counts the chunks free: the same 900 MB is not
    # a reason to trim every period for ever (review 2026-12-03). 256 MB more is.
    assert keeper.tick()["trim"] is None
    free[0] = 1100
    assert keeper.tick()["trim"] is None
    free[0] = 1160
    assert keeper.tick()["trim"] is not None
    assert len(trims) == keeper.trims == 3
    assert store.asked == 7


def test_the_keeper_runs_on_its_timer_and_starts_again_after_a_stop() -> None:
    import threading

    rounds = threading.Semaphore(0)

    def release() -> int:
        rounds.release()
        return 0

    keeper = memory.Keeper([release], every=0.01, free_mb=lambda: 0, trimmer=dict[str, Any])
    for _ in range(2):  # a second lifespan of the same app has a keeper too
        keeper.start()
        assert rounds.acquire(timeout=10)
        keeper.stop()
        assert keeper._thread is None  # pyright: ignore[reportPrivateUsage]
    assert keeper.trims == 0


def test_a_release_that_fails_does_not_end_the_round() -> None:
    def broken() -> int:
        raise OSError("the share is away")

    store = _Holder([("a", "g", 1)])
    keeper = memory.Keeper(
        [broken, store.release_idle], every=300, free_mb=lambda: None, trimmer=lambda: {"seconds": 0.0}
    )
    assert keeper.tick()["released"] == 1


def test_the_servers_keeper_is_over_the_store_inside_the_wrapper_and_the_catalog() -> None:
    store, catalog = _Holder([("a", "g", 1)]), _Holder([("b", "g", 1)])
    keeper = memory.keeper_for(SimpleNamespace(documents=_Wrapped(store), catalog=catalog), every=0)
    keeper._trim = dict[str, Any]  # pyright: ignore[reportPrivateUsage]
    assert keeper.tick()["released"] == 2
    keeper.start()  # every=0: no thread
    assert keeper._thread is None  # pyright: ignore[reportPrivateUsage]
