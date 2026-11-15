"""Embed runs (rank-oracle #15, #18, #19, #20): language filters, per-language staleness, the graph
built once, and only changed documents' text read."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from oracle_helpers import doc, zim_source

from wsp_core.listing import JunkRules
from wsp_index import HashingEmbedder, RefineryReader, RefineryWriter
from wsp_index.refinery import generation_dir
from wsp_oracle import embedbuild
from wsp_oracle.embedbuild import count_docs, embed_generation
from wsp_oracle.vectors import ChunkVectorStore

DIMS = 64


def library(root: Path, gen: str, *, de_text: str = "Wort " * 50) -> RefineryReader:
    docs = [
        replace(doc("w", "d1", "D1", de_text), lang="de"),
        replace(doc("w", "d2", "D2", de_text), lang="de"),
        doc("w", "e1", "E1", "word " * 50),
        replace(doc("w", "d3", "D3", de_text), lang="de"),
        doc("w", "e2", "E2", "word " * 50),
    ]
    with RefineryWriter(root, "w", gen, row_group_rows=2) as w:
        w.write(docs)
    return RefineryReader(generation_dir(root, "w", gen))


def test_language_filter_and_per_language_staleness(tmp_path: Path) -> None:
    root = tmp_path / "ref"
    g1 = library(root, "g1")
    s = ChunkVectorStore(tmp_path / "v", DIMS)
    emb = HashingEmbedder(DIMS)
    both = embed_generation(g1, s, emb, source_id="w", generation_id="g1")
    assert both.docs_embedded == 5
    assert len(s) == 5  # the graph was built at the end
    assert count_docs(g1, frozenset({"en"})) == 2
    g2 = library(root, "g2")
    en = embed_generation(g2, s, emb, source_id="w", generation_id="g2", langs=frozenset({"en"}))
    assert (en.docs_seen, en.total_docs, en.docs_unchanged, en.docs_removed) == (2, 2, 2, 0)
    assert s.doc_count("w") == 5  # the German vectors were not removed as stale
    assert sorted(s.stale_docs("w", "g2", ["de"])) == ["wsp:w/d1", "wsp:w/d2", "wsp:w/d3"]
    assert s.stale_docs("w", "g2", ["en"]) == []
    s.close()


def test_only_changed_documents_are_read(tmp_path: Path, monkeypatch: object) -> None:
    root = tmp_path / "ref"
    g1 = library(root, "g1")
    s = ChunkVectorStore(tmp_path / "v", DIMS)
    emb = HashingEmbedder(DIMS)
    embed_generation(g1, s, emb, source_id="w", generation_id="g1")
    g2 = library(root, "g2", de_text="Neu " * 50)
    reads: list[int] = []
    original = RefineryReader.part_rows

    def counting(self: RefineryReader, part: int, positions: object, columns: object = ()) -> object:
        reads.append(len(positions))  # type: ignore[arg-type]
        return original(self, part, positions, columns)  # type: ignore[arg-type]

    import pytest

    mp = pytest.MonkeyPatch()
    mp.setattr(RefineryReader, "part_rows", counting)
    try:
        upd = embed_generation(g2, s, emb, source_id="w", generation_id="g2")
    finally:
        mp.undo()
    assert (upd.docs_embedded, upd.docs_unchanged) == (3, 2)
    assert sum(reads) == 3  # the two unchanged English documents' text was never read
    assert not hasattr(embedbuild, "ProcessPoolExecutor")  # no fork after CUDA
    s.close()


def test_pages_with_next_to_nothing_to_say_get_no_vectors(tmp_path: Path) -> None:
    """2026-10-16: MDWiki's templates and Appropedia's file pages embed near every short query; the
    nearest passages to "running fix" were "Reflist" and a page of the wiki's menus."""
    footer = "This article is issued from WikiProjectMed under a free licence. " * 2
    root = tmp_path / "ref"
    docs = [
        doc("w", "Reflist", "Reflist", f"Reflist Documentation [create] [purge] {footer}"),
        doc("w", "_assets_/f8/File:Main_board.pdf", "null", "Main menu Navigation Main page " * 40),
        doc("w", "Stub", "Stub", "A short article that still says something about its subject. " * 5),
    ]
    with RefineryWriter(root, "w", "g1") as w:
        w.write(docs)
    s = ChunkVectorStore(tmp_path / "v", DIMS)
    emb = HashingEmbedder(DIMS)
    junk = JunkRules.of([zim_source("w", selector={"name": "appropedia_en_all"})]).is_junk
    first = embed_generation(
        RefineryReader(generation_dir(root, "w", "g1")),
        s,
        emb,
        source_id="w",
        generation_id="g1",
        is_junk=junk,
    )
    assert (first.docs_embedded, first.docs_left_out) == (1, 2)
    assert len(s) == 1
    assert "left out 2" in first.line()
    # Recorded: a later run neither reads nor embeds them again.
    with RefineryWriter(root, "w", "g2") as w:
        w.write(docs)
    again = embed_generation(
        RefineryReader(generation_dir(root, "w", "g2")),
        s,
        emb,
        source_id="w",
        generation_id="g2",
        is_junk=junk,
    )
    assert (again.docs_unchanged, again.docs_embedded, again.docs_removed) == (3, 0, 0)
    # A page that loses its text loses its vectors.
    with RefineryWriter(root, "w", "g3") as w:
        w.write([*docs[:2], doc("w", "Stub", "Stub", "Stub. Nothing left.")])
    embed_generation(
        RefineryReader(generation_dir(root, "w", "g3")),
        s,
        emb,
        source_id="w",
        generation_id="g3",
        is_junk=junk,
    )
    assert len(s) == 0
    s.close()


def test_the_embedder_asks_the_librarys_one_rule(tmp_path: Path) -> None:
    """Trawl 2026-11-10: a Stack Exchange profile with a long "about me" got vectors (no rule named
    it), and the embedder read the default list its own way: on every source of any adapter, with
    the first segment of the id removed (review of plan B, P1 item 2)."""
    from wsp_oracle.embedbuild import worth_a_vector

    words = "A page that says a good deal about its subject, in forty words or more. " * 6
    rules = JunkRules.of(
        [
            zim_source("stackexchange", selector={"category": "stack_exchange"}),
            zim_source("kiwix-example-org", selector={"name": "example.org_en_all"}),
        ]
    )
    cases = {
        "wsp:stackexchange/raspberrypi.stackexchange.com_en_all/users/123900/robert-berger": False,
        "wsp:stackexchange/raspberrypi.stackexchange.com_en_all/questions/1/why": True,
        "wsp:kiwix-example-org/example.org/questions/tagged/python": True,  # the host is no book
        "wsp:kiwix-example-org/example.org/tag/news/": False,
        "wsp:pdfs/users/5/x": True,  # not a ZIM source: its ids mean something else
    }
    for doc_id, worth in cases.items():
        assert worth_a_vector(doc_id, "A title", words, is_junk=rules.is_junk) is worth, doc_id
        assert worth_a_vector(doc_id, "A title", "Too short.", is_junk=rules.is_junk) is False
    # end to end: the profile is recorded with no passages
    root = tmp_path / "ref"
    docs = [
        doc("stackexchange", "so_en_all/users/123900/robert-berger", "User robert.berger", words),
        doc("stackexchange", "so_en_all/questions/1/why", "Why", words),
    ]
    with RefineryWriter(root, "stackexchange", "g1") as w:
        w.write(docs)
    s = ChunkVectorStore(tmp_path / "v", DIMS)
    stats = embed_generation(
        RefineryReader(generation_dir(root, "stackexchange", "g1")),
        s,
        HashingEmbedder(DIMS),
        source_id="stackexchange",
        generation_id="g1",
        is_junk=rules.is_junk,
    )
    assert (stats.docs_embedded, stats.docs_left_out) == (1, 1)
    s.close()


def test_the_embed_command_reads_the_rule_from_the_registry() -> None:
    """``wsp-oracle-embed`` has no library to ask: it reads the registry beside its config directory
    (or ``--registry``), and refuses to embed without one."""
    import pytest

    repo = Path(__file__).resolve().parents[3]
    rules = embedbuild._junk_rules({}, repo / "config", None)  # pyright: ignore[reportPrivateUsage]
    assert rules.is_junk("wsp:stackexchange/stackoverflow.com_en_all/users/12936469/hog-rider")
    assert not rules.is_junk("wsp:stackexchange/stackoverflow.com_en_all/questions/1/why")
    same = embedbuild._junk_rules({}, repo / "nowhere", repo / "registry" / "sources.yaml")  # pyright: ignore[reportPrivateUsage]
    assert same.is_junk("wsp:stackexchange/stackoverflow.com_en_all/users/12936469/hog-rider")
    with pytest.raises(FileNotFoundError):
        embedbuild._junk_rules({}, repo / "nowhere" / "config", None)  # pyright: ignore[reportPrivateUsage]
