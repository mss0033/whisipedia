"""Kiwix release identity, content sets across generations and pinned id prefixes.

Audit 2026-10-11: C1 (a generation holds only the books it fetched), H3 (the version missed
re-releases and updates to every book but the newest), H4 (ids changed with the selector's size).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest
from adapters_testkit import REPO_ROOT, build_zim, make_ctx, make_spec

from wsp_adapters._common import IncompleteGenerationError
from wsp_adapters.kiwix import (
    KiwixOpdsAdapter,
    OpdsEntry,
    Selector,
    book_key,
    bundle_content,
    names_digest,
    prefix_books,
    release_version,
    select_entries,
)
from wsp_core.model import DocRecord
from wsp_core.testing.adapter_contract import FakeFetcher


def test_single_book_version_keeps_the_rerelease_letter() -> None:
    assert release_version(["wikipedia_en_all_maxi_2026-07.zim"], bundle=False) == "2026-07"
    assert release_version(["wikipedia_en_all_maxi_2026-07a.zim"], bundle=False) == "2026-07a"


def test_bundle_version_changes_when_any_book_changes() -> None:
    before = ["a_en_all_2026-05.zim", "b_en_all_2026-08.zim"]
    updated = ["a_en_all_2026-06.zim", "b_en_all_2026-08.zim"]  # not the newest book
    rereleased = ["a_en_all_2026-05a.zim", "b_en_all_2026-08.zim"]
    versions = {release_version(v, bundle=True) for v in (before, updated, rereleased)}
    assert len(versions) == 3
    assert all(v.startswith("2026-08+") for v in versions)
    assert release_version(before, bundle=True) == f"2026-08+{names_digest(before)}"
    assert release_version(list(reversed(before)), bundle=True) == release_version(before, bundle=True)


def test_rerelease_letter_wins_selection() -> None:
    def entry(date: str) -> OpdsEntry:
        name = f"x_en_all_{date}.zim"
        return OpdsEntry("x_en_all", "", "c", ("eng",), "x", None, f"https://k/zim/c/{name}.meta4", 1)

    spec = make_spec("s", {"adapter": "kiwix-opds", "selector": {"name": "x_en_all"}})
    (chosen,) = select_entries([entry("2026-07"), entry("2026-07a")], Selector.from_spec(spec))
    assert chosen.file_name == "x_en_all_2026-07a.zim"


_SEALED = iter(range(10, 60))


def _gen(lib: Path, gen_id: str, *names: str) -> Path:
    """A sealed generation (``MANIFEST.json`` carries only what the chain reads: ``sealed_at``)."""
    up = lib / gen_id / "upstream"
    up.mkdir(parents=True)
    for n in names:
        (up / n).write_bytes(b"")
    (lib / gen_id / "MANIFEST.json").write_text(
        json.dumps({"sealed_at": f"2026-10-11T00:{next(_SEALED)}:00"})
    )
    return lib / gen_id


def _bundle_id(names: list[str]) -> str:
    return release_version(names, bundle=True).replace("+", "-")


def test_bundle_content_carries_unchanged_books_and_verifies_the_digest(tmp_path: Path) -> None:
    lib = tmp_path / "bundle"
    first = ["a_en_all_2026-05.zim", "b_en_all_2026-08.zim", "c_en_all_2026-01.zim"]
    g1 = _gen(lib, _bundle_id(first), *first)
    second = ["a_en_all_2026-09.zim", "b_en_all_2026-08.zim", "c_en_all_2026-01.zim"]
    g2 = _gen(lib, _bundle_id(second), "a_en_all_2026-09.zim")  # only the changed book was fetched
    content = bundle_content(g2)
    assert sorted(p.name for p in content.values()) == sorted(second)
    assert content["b_en_all"].parent.parent == g1
    adapter = KiwixOpdsAdapter()
    ctx = make_ctx(
        make_spec("bundle", {"adapter": "kiwix-opds", "selector": {"names": ["a", "b"]}}),
        FakeFetcher(),
        tmp_path,
    )
    assert adapter.depends_on(ctx, g2) == frozenset({g1.name})
    assert adapter.depends_on(ctx, g1) == frozenset()

    # c is dropped from the bundle: the digest says so, and c is not carried any further.
    third = ["a_en_all_2026-09.zim", "b_en_all_2026-10.zim"]
    g3 = _gen(lib, _bundle_id(third), "b_en_all_2026-10.zim")
    assert sorted(p.name for p in bundle_content(g3).values()) == sorted(third)
    # Same newest date as g3: release order comes from sealed_at, not from the digests.
    fourth = [*third, "d_en_all_2026-10.zim"]
    g4 = _gen(lib, _bundle_id(fourth), "d_en_all_2026-10.zim")
    assert sorted(p.name for p in bundle_content(g4).values()) == sorted(fourth)  # c stays gone
    assert sorted(p.name for p in bundle_content(g3).values()) == sorted(third)  # g4 is later


def test_a_missing_carried_book_raises(tmp_path: Path) -> None:
    lib = tmp_path / "bundle"
    names = ["a_en_all_2026-05.zim", "b_en_all_2026-08.zim"]
    g = _gen(lib, _bundle_id(names), "a_en_all_2026-05.zim")  # b was never stored anywhere
    with pytest.raises(IncompleteGenerationError, match="bundle digest"):
        bundle_content(g)


def test_single_book_content_follows_the_newest_file(tmp_path: Path) -> None:
    lib = tmp_path / "single"
    _gen(lib, "2026-07", "w_en_all_maxi_2026-07.zim")
    g2 = _gen(lib, "2026-08", "w_en_all_nopic_2026-08.zim")  # flavour change: replaces, not adds
    assert [p.name for p in bundle_content(g2, single_book=True).values()] == ["w_en_all_nopic_2026-08.zim"]
    empty = _gen(lib, "2026-08a")  # nothing new fetched: the previous file is the content
    assert [p.name for p in bundle_content(empty, single_book=True).values()] == [
        "w_en_all_nopic_2026-08.zim"
    ]


def test_book_key() -> None:
    assert book_key("wikipedia_en_all_maxi_2026-07a.zim") == "wikipedia_en_all_maxi"
    assert book_key("x.zim") == "x"


def test_prefix_books_is_pinned_by_the_registry() -> None:
    one = {"adapter": "kiwix-opds", "selector": {"name": "w"}}
    two = {"adapter": "kiwix-opds", "selector": {"names": ["w", "v"]}}
    assert prefix_books(make_spec("s", one)) is False  # default: the old rule
    assert prefix_books(make_spec("s", two)) is True
    # Pinned: adding a book to a pinned single-book source does not rename its ids.
    assert prefix_books(make_spec("s", {**two, "prefix_books": False})) is False
    assert prefix_books(make_spec("s", {**one, "prefix_books": True})) is True
    with pytest.raises(ValueError, match="prefix_books"):
        prefix_books(make_spec("s", {**one, "prefix_books": "yes"}))


def test_unprefixed_ids_refuse_a_second_book(tmp_path: Path) -> None:
    lib = tmp_path / "src"
    gen = lib / "2026-08" / "upstream"
    build_zim(gen / "w_en_all_2026-08.zim", name="w_en_all", articles=[("A", "A", "<p>a</p>")])
    build_zim(gen / "v_en_all_2026-08.zim", name="v_en_all", articles=[("A", "A", "<p>b</p>")])
    spec = make_spec(
        "src",
        {
            "adapter": "kiwix-opds",
            "selector": {"names": ["w_en_all", "v_en_all"]},
            "prefix_books": False,
            "workers": 1,
        },
    )
    with pytest.raises(ValueError, match="collide"):
        list(KiwixOpdsAdapter().entries(make_ctx(spec, FakeFetcher(), tmp_path / "w"), gen.parent))
    spec = make_spec(
        "src", {"adapter": "kiwix-opds", "selector": {"names": ["w_en_all", "v_en_all"]}, "workers": 1}
    )
    docs = [e for e in KiwixOpdsAdapter().entries(make_ctx(spec, FakeFetcher(), tmp_path / "w"), gen.parent)]
    assert sorted(d.native_id for d in docs if isinstance(d, DocRecord)) == ["v_en_all/A", "w_en_all/A"]


def test_stack_exchange_listing_pages_are_not_documents(tmp_path: Path) -> None:
    """Audit 2026-10-11 M6: ``questions_page=N`` and friends are indexes of other pages."""
    gen = tmp_path / "src" / "2026-08" / "upstream"
    pages = [("questions/1/q", "Q", "<p>question</p>"), ("questions_page=2", "Q", "<p>list</p>")]
    build_zim(gen / "se_en_all_2026-08.zim", name="se", articles=[*pages, ("users_page=3", "U", "<p>u</p>")])
    base = {"adapter": "kiwix-opds", "selector": {"name": "se"}, "workers": 1}
    ctx = make_ctx(make_spec("se", base), FakeFetcher(), tmp_path / "w")
    ids = [e.native_id for e in KiwixOpdsAdapter().documents(ctx, gen.parent)]
    assert ids == ["questions/1/q"]
    ctx = make_ctx(make_spec("se", {**base, "skip_paths": []}), FakeFetcher(), tmp_path / "w")
    assert len(list(KiwixOpdsAdapter().documents(ctx, gen.parent))) == 3


def test_profiles_frames_and_print_copies_are_not_documents(tmp_path: Path) -> None:
    """Trawl 2026-11-10, data-quality 01 and 04: about 14 M of Stack Exchange's 46.9 M documents were
    user profiles, and a crawl's Disqus frames and print copies were documents beside the pages."""
    gen = tmp_path / "src" / "2026-08" / "upstream"
    pages = [
        ("questions/1/q", "Q", "<p>question</p>"),
        ("users/12936469/hog-rider", "User Hog Rider", "<p>Hog Rider 1 reputation</p>"),
        ("users/100", "User", "<p>u</p>"),
        ("disqus.com/embed/comments/?base=default&f=devhints", "Disqus Comments", "<p>unable to load</p>"),
        ("printer.gotquestions.net/GeneratePF?articleId=512", "Why", "<p>Question: why?</p>"),
        ("www.gotquestions.org/why.html", "Why", "<p>Question: why?</p>"),
        ("example.org/tag/news/page/2/", "news", "<p>posts</p>"),
        ("Portal:Panama", "Portal:Panama", "<p>a curated page</p>"),
        ("Category:Nocardia_species", "Nocardia", "<p>Nocardia species are aerobic organisms.</p>"),
    ]
    build_zim(gen / "se_en_all_2026-08.zim", name="se", articles=pages)
    base = {"adapter": "kiwix-opds", "selector": {"name": "se"}, "workers": 1}
    ctx = make_ctx(make_spec("se", base), FakeFetcher(), tmp_path / "w")
    ids = sorted(e.native_id for e in KiwixOpdsAdapter().documents(ctx, gen.parent))
    assert ids == [
        "Category:Nocardia_species",
        "Portal:Panama",
        "questions/1/q",
        "www.gotquestions.org/why.html",
    ]
    # in a bundle the rule reads the entry path, and the ids carry the book
    bundle = make_spec("se", {**base, "prefix_books": True})
    ids = sorted(
        e.native_id
        for e in KiwixOpdsAdapter().documents(make_ctx(bundle, FakeFetcher(), tmp_path / "w"), gen.parent)
    )
    assert ids == [
        f"se/{i}"
        for i in (
            "Category:Nocardia_species",
            "Portal:Panama",
            "questions/1/q",
            "www.gotquestions.org/why.html",
        )
    ]


def test_the_refine_and_the_library_ask_one_rule() -> None:
    """The adapter names its documents by the function the rule reads them with (review of plan B,
    P1 item 2), for every Kiwix source of the registry; and its pattern is the rule's."""
    from wsp_adapters.kiwix import prefix_books, skip_pattern
    from wsp_core.listing import junk_rule, prefixes_books
    from wsp_core.registry import load_registry

    specs = load_registry(
        REPO_ROOT / "registry" / "sources.yaml", REPO_ROOT / "registry" / "schema" / "source.schema.json"
    )
    kiwix = [s for s in specs if s.adapter == "kiwix-opds"]
    assert len(kiwix) > 100
    for spec in kiwix:
        rule = junk_rule(spec)
        assert rule is not None
        raw = cast(dict[str, object], spec.raw["access"])
        assert prefix_books(spec) is prefixes_books(raw) is rule.bundle, spec.id
        # the shape the adapter's own selector reads (it names releases and finds a bundle's books
        # by it): unpinned, a single book has no prefix; a pin is taken as it is
        pinned = raw.get("prefix_books")
        assert rule.bundle is (
            pinned if isinstance(pinned, bool) else not Selector.from_spec(spec).single_book
        )
        assert skip_pattern(spec) == rule.regex, spec.id


def test_the_refine_stamp_changes_with_the_patterns_and_the_recipe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of plan B, P1 item 7: a digest per source, which a later adapter change can bump."""
    from wsp_adapters import kiwix
    from wsp_core.listing import DEFAULT_SKIP_PATHS, rules_stamp

    base = {"adapter": "kiwix-opds", "selector": {"name": "se"}}
    default = KiwixOpdsAdapter().refine_stamp(make_spec("se", base))
    assert default == rules_stamp(DEFAULT_SKIP_PATHS, kiwix.REFINE_RECIPE)
    assert KiwixOpdsAdapter().refine_stamp(make_spec("other", {**base, "prefix_books": True})) == default
    own = KiwixOpdsAdapter().refine_stamp(make_spec("se", {**base, "skip_paths": ["drafts/.*"]}))
    assert own != default
    monkeypatch.setattr(kiwix, "REFINE_RECIPE", kiwix.REFINE_RECIPE + 1)
    bumped = KiwixOpdsAdapter().refine_stamp(make_spec("se", base))
    assert bumped != default
    assert bumped.startswith(f"r{kiwix.REFINE_RECIPE}-")


BOT_WALL_PAGE = (
    "<html><head><title></title><script>window.gokuProps = {};</script>"
    '<script src="challenge.js"></script></head><body><noscript><h1>JavaScript is disabled</h1>'
    "In order to continue, we need to verify that you&#039;re not a robot. This requires JavaScript. "
    "Enable JavaScript and then reload the page.</noscript></body></html>"
)


def test_a_captured_bot_check_is_not_a_document(tmp_path: Path) -> None:
    """2026-11-05 deep dive: FAS's Military Medicine archive holds the SF Medical Handbook's part 1 as
    an AWS WAF page at the PDF's own address; Random landed on it every other visit."""
    gen = tmp_path / "src" / "2026-05" / "upstream"
    pages = [
        ("irp.fas.org/index.html", "Military Medicine", "<p>Handbooks of military medicine.</p>"),
        ("irp.fas.org/doddir/milmed/sfhandbook-pt1.pdf", "sfhandbook pt1", BOT_WALL_PAGE),
    ]
    build_zim(gen / "irp.fas.org_en_military-medicine_2026-05.zim", name="milmed", articles=pages)
    spec = make_spec("milmed", {"adapter": "kiwix-opds", "selector": {"name": "milmed"}, "workers": 1})
    ctx = make_ctx(spec, FakeFetcher(), tmp_path / "w")
    assert [e.native_id for e in KiwixOpdsAdapter().documents(ctx, gen.parent)] == ["irp.fas.org/index.html"]


def test_a_title_cut_at_a_character_reference_is_completed_from_the_page(tmp_path: Path) -> None:
    """2026-11-05 deep dive: warc2zim stores "Auteur Encyclopédie de l" for a page titled
    "Auteur Encyclopédie de l&#039;Environnement"; a title that is whole stays the archive's."""
    gen = tmp_path / "src" / "2026-05" / "upstream"
    pages = [
        (
            "site.org/author/x/",
            "Mohamed HANCHANE - Auteur Encyclopédie de l",
            "<html><head><title>Mohamed HANCHANE - Auteur Encyclopédie de l&#039;Environnement</title>"
            "</head><body><p>Author page.</p></body></html>",
        ),
        (
            "site.org/learn/spoofing/",
            "What is email spoofing? | How it works",
            "<title>What is email spoofing? | How it works &amp; prevention | Cloudflare</title><p>x</p>",
        ),
        ("A/Alan_Turing", "Alan Turing", "<title>Alan Turing - Wikipedia</title><p>Turing.</p>"),
    ]
    build_zim(gen / "site_en_all_2026-05.zim", name="site", articles=pages)
    spec = make_spec("site", {"adapter": "kiwix-opds", "selector": {"name": "site"}, "workers": 1})
    ctx = make_ctx(spec, FakeFetcher(), tmp_path / "w")
    titles = {d.native_id: d.title for d in KiwixOpdsAdapter().documents(ctx, gen.parent)}
    assert titles == {
        "site.org/author/x/": "Mohamed HANCHANE - Auteur Encyclopédie de l'Environnement",
        "site.org/learn/spoofing/": "What is email spoofing? | How it works & prevention | Cloudflare",
        "A/Alan_Turing": "Alan Turing",
    }
