"""The readers the API keeps open are bounded in time and in number (trawl 2026-11-10, M1: the API's
anonymous memory went from 2.5 GB to 5 GB within a day or three of every start; each open reader
holds its files' footers in the heap, and nothing ever let an idle one go)."""

from __future__ import annotations

import random
from pathlib import Path

from wsp_core.ids import make_doc_id
from wsp_index import ParquetDocumentStore, RefineryWriter, SqliteChangeFeed
from wsp_index.catalog import RefineryCatalog
from wsp_index_helpers import doc


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _sources(root: Path, n: int) -> list[str]:
    names = [f"src{i:02d}" for i in range(n)]
    for name in names:
        with RefineryWriter(root, name, "g1") as w:
            w.write([doc(name, f"n{j}", f"Title {j}") for j in range(3)])
    return names


def test_a_reader_nobody_asked_for_in_a_quarter_of_an_hour_is_let_go(tmp_path: Path) -> None:
    names = _sources(tmp_path, 3)
    clock = Clock()
    store = ParquetDocumentStore(tmp_path, monotonic=clock)
    for name in names[:2]:
        assert store.get(make_doc_id(name, "n1")) is not None
    assert len(store._readers) == 2  # pyright: ignore[reportPrivateUsage]
    clock.now += 600
    assert store.get(make_doc_id(names[0], "n2")) is not None  # the first is read again: it is not idle
    clock.now += 600
    assert store.get(make_doc_id(names[2], "n1")) is not None  # opening one sweeps the idle
    open_now = {key[0] for key in store._readers}  # pyright: ignore[reportPrivateUsage]
    assert open_now == {names[0], names[2]}
    clock.now += 3600  # and with nobody reading at all, the timer's call does it
    assert store.release_idle() == 2
    assert store.open_readers() == []
    assert store.get(make_doc_id(names[1], "n0")) is not None  # a reader let go is opened again


def test_the_store_says_which_readers_it_holds_and_what_they_cost(tmp_path: Path) -> None:
    names = _sources(tmp_path, 2)
    store = ParquetDocumentStore(tmp_path, memory_budget=1 << 30)
    assert store.get(make_doc_id(names[1], "n1")) is not None
    ((source, generation, cost),) = store.open_readers()
    assert (source, generation) == (names[1], "g1")
    assert 0 < cost <= store.memory_budget == 1 << 30


def test_random_picks_keep_readers_for_the_sources_picked_last_only(tmp_path: Path) -> None:
    refinery = tmp_path / "refinery"
    names = _sources(refinery, 12)
    clock = Clock()
    cat = RefineryCatalog(
        refinery, tmp_path / "catalog", SqliteChangeFeed(tmp_path / "changes.sqlite"), monotonic=clock
    )
    for name in names:
        clock.now += 10  # past the memo of the current generation, as picks minutes apart are
        assert cat.random_doc(sources=[name], rng=random.Random(1)) is not None
    held = [key[0] for key in cat._readers]  # pyright: ignore[reportPrivateUsage]
    assert held == names[-8:]  # one per source ever picked from stayed, for the life of the API
    clock.now += 3600
    assert cat.release_idle() == 8
    assert cat.open_readers() == []
    assert cat.random_doc(sources=[names[0]], rng=random.Random(1)) is not None


def test_counting_the_documents_of_every_source_keeps_no_reader(tmp_path: Path) -> None:
    """The API's snapshot asks every source's count every half minute."""
    refinery = tmp_path / "refinery"
    names = _sources(refinery, 12)
    cat = RefineryCatalog(refinery, tmp_path / "catalog", SqliteChangeFeed(tmp_path / "changes.sqlite"))
    assert [cat.doc_count(name) for name in names] == [3] * 12
    assert [cat.doc_count(name) for name in names] == [3] * 12
    assert len(cat._readers) == 0  # pyright: ignore[reportPrivateUsage]
    assert cat.doc_count("no-such-source") is None
