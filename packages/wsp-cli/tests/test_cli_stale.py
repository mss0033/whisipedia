"""The rules stamp in a refined copy's seal and ``wsp index stale`` (trawl 2026-11-10, data-quality 03:
adapter fixes had not reached 120 of 124 Kiwix sources and nothing on disk said which)."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from wsp_cli.indexer import Indexer, refine_seal, refine_stamp
from wsp_cli.stale import junk_count, stale_sources, write_table
from wsp_core.ids import content_hash, make_doc_id
from wsp_core.listing import DEFAULT_SKIP_PATHS, junk_rule, rules_stamp, skip_paths
from wsp_core.model import (
    Artifact,
    DocRecord,
    Generation,
    GenerationStatus,
    SourceSpec,
    SourceStatus,
    Tier,
)
from wsp_index import SqliteChangeFeed, TantivyIndex
from wsp_index.refinery import RefineryReader, RefineryWriter, generation_dir, refine_rules

GID = "2026-01"
ZIM = "kiwix-opds"
PAGES = (
    "stackoverflow.com_en_all/questions/1/why",
    "stackoverflow.com_en_all/users/12936469/hog-rider",
    "stackoverflow.com_en_all/users/100/cheese",
    "stackoverflow.com_en_all/questions/tagged/python",
    "wikem_en_all/Portal:Categories",
)


def spec(sid: str, adapter: str = ZIM, **raw: Any) -> SourceSpec:
    access = {"adapter": adapter, "selector": {"category": "stack_exchange"}, **raw.pop("access", {})}
    return SourceSpec(
        id=sid,
        name=sid,
        tier=Tier.T1,
        status=SourceStatus.ACTIVE,
        license="CC0-1.0",
        legal_basis="open-license",
        domain=("qa",),
        adapter=adapter,
        raw={"id": sid, "access": access, **raw},
    )


def generation(sid: str, size: int = 1000) -> Generation:
    from pathlib import PurePosixPath

    artifact = Artifact(sid, GID, PurePosixPath("upstream/x.zim"), size, "0" * 64, "0" * 64)
    return Generation(sid, GID, GenerationStatus.SEALED, artifacts=(artifact,))


class Vault:
    def __init__(self, root: Path, sizes: dict[str, int]) -> None:
        self.root, self.sizes = root, sizes

    def generations(self, source_id: str) -> list[Generation]:
        return [generation(source_id, self.sizes[source_id])] if source_id in self.sizes else []

    def current(self, source_id: str) -> Generation | None:
        return generation(source_id, self.sizes[source_id]) if source_id in self.sizes else None

    def current_set(self, source_id: str) -> list[Generation]:
        return self.generations(source_id)

    def generation_path(self, source_id: str, generation_id: str) -> Path:
        return self.root / source_id / generation_id


class Zim:
    """Stands in for the Kiwix adapter: every page of :data:`PAGES`, and a stamp of its rule."""

    id = ZIM
    recipe = 1

    def documents(self, ctx: Any, generation_path: Path) -> Iterator[DocRecord]:
        for native in PAGES:
            sid = ctx.source.id
            yield DocRecord(
                make_doc_id(sid, native),
                sid,
                native,
                native,
                "en",
                "CC0-1.0",
                native,
                content_hash=content_hash(native),
            )

    def refine_stamp(self, source: SourceSpec) -> str:
        return rules_stamp(skip_paths(source.raw["access"]), self.recipe)  # type: ignore[arg-type]


class Plain:
    """An adapter that names no rule: its copies carry no stamp and are never stale."""

    id = "plain"

    def documents(self, ctx: Any, generation_path: Path) -> Iterator[DocRecord]:
        yield DocRecord(
            make_doc_id(ctx.source.id, "a"),
            ctx.source.id,
            "a",
            "A",
            "en",
            "CC0-1.0",
            "a",
            content_hash=content_hash("a"),
        )


def indexer(tmp_path: Path, specs: list[SourceSpec], adapters: dict[str, Any]) -> Indexer:
    root = tmp_path / "index"
    return Indexer(
        Vault(tmp_path / "vault", {s.id: 1000 for s in specs}),  # type: ignore[arg-type]
        specs,
        adapters,
        root,
        TantivyIndex(root / "lexical"),
        SqliteChangeFeed(root / "changes.sqlite"),
    )


def test_a_refine_seals_the_rule_it_ran_under_and_a_refine_again_brings_it_up_to_date(tmp_path: Path) -> None:
    zim, plain = Zim(), Plain()
    specs = [spec("se"), spec("docs", "plain")]
    adapters: dict[str, Any] = {ZIM: zim, "plain": plain}
    ix = indexer(tmp_path, specs, adapters)
    refinery = tmp_path / "index" / "refinery"
    try:
        ix.build(["se", "docs"])
        first = rules_stamp(DEFAULT_SKIP_PATHS, 1)
        assert refine_rules(generation_dir(refinery, "se", GID)) == first
        assert refine_rules(generation_dir(refinery, "docs", GID)) is None  # no rule: no stamp
        assert json.loads((generation_dir(refinery, "docs", GID) / "_SUCCESS.json").read_text()).keys() == {
            "docs",
            "format",
            "library_links",
            "parts",
            "shadowed",
            "written",
        }
        assert stale_sources(specs, adapters, refinery, ix.vault.current) == []
        # the adapter changes what it writes for the same archive (P3 bumps the recipe)
        zim.recipe = 2
        (stale,) = stale_sources(specs, adapters, refinery, ix.vault.current)
        assert (stale.source_id, stale.generation_id, stale.sealed_under, stale.current, stale.docs) == (
            "se",
            GID,
            first,
            rules_stamp(DEFAULT_SKIP_PATHS, 2),
            len(PAGES),
        )
        assert ix.build(["se"])[0].refined == ()  # a plain build does not refine a sealed copy again
        ix.refine_again("se")
        assert refine_rules(generation_dir(refinery, "se", GID)) == rules_stamp(DEFAULT_SKIP_PATHS, 2)
        assert stale_sources(specs, adapters, refinery, ix.vault.current) == []
    finally:
        ix.close()


def _copy(
    refinery: Path, sid: str, *, seal: dict[str, object] | None = None, pages: tuple[str, ...] = PAGES
) -> None:
    with RefineryWriter(refinery, sid, GID, seal=seal) as w:
        w.write(
            DocRecord(make_doc_id(sid, n), sid, n, n, "en", "CC0-1.0", n, content_hash=content_hash(n))
            for n in pages
        )


def test_stale_lists_what_a_refine_again_can_fix_smallest_first_with_the_count(tmp_path: Path) -> None:
    """Review of plan B, P1 item 7: unpartitioned, searchable ZIM sources whose digest differs, with
    the generation id, the bytes, the documents and how many today's rule leaves out."""
    refinery = tmp_path / "refinery"
    today = rules_stamp(DEFAULT_SKIP_PATHS, 1)
    specs = [
        spec("big"),  # sealed before the stamp existed
        spec("small"),  # sealed under an older rule
        spec("current"),
        spec("own", access={"skip_paths": ["drafts/.*"]}),  # its own patterns: its own digest
        spec("parts", access={"partitioned": True}),
        spec("unsearched", index=False),
        spec("unrefined"),
        spec("nothing-held"),
        spec("pdfs", "plain"),
    ]
    _copy(refinery, "big")
    _copy(refinery, "small", seal={"rules": "r0-000000000000"}, pages=PAGES[:2])
    _copy(refinery, "current", seal={"rules": today})
    _copy(refinery, "own", seal={"rules": rules_stamp(["drafts/.*"], 1)})
    _copy(refinery, "parts")
    _copy(refinery, "unsearched")
    _copy(refinery, "pdfs")
    sizes = {s.id: 500 for s in specs if s.id != "nothing-held"} | {"big": 9000}
    vault = Vault(tmp_path / "vault", sizes)
    adapters: dict[str, Any] = {ZIM: Zim(), "plain": Plain()}
    found = stale_sources(specs, adapters, refinery, vault.current, count=True)
    assert [(s.source_id, s.sealed_under, s.docs, s.vault_bytes, s.junk) for s in found] == [
        ("small", "r0-000000000000", 2, 500, 1),
        ("big", None, 5, 9000, 3),  # two profiles and a tag listing; the Portal page stays
    ]
    assert all(s.current == today and s.generation_id == GID for s in found)
    assert [s.junk for s in stale_sources(specs, adapters, refinery, vault.current)] == [None, None]
    assert [s.source_id for s in stale_sources(specs, adapters, refinery, vault.current, only=["big"])] == [
        "big"
    ]
    # the count is the rule search and Random ask
    rule = junk_rule(specs[0])
    assert rule is not None
    reader = RefineryReader(generation_dir(refinery, "big", GID))
    assert junk_count(reader, rule, "big") == sum(rule.is_junk(n) for n in PAGES) == 3
    assert found[0].to_json()["junk"] == 1
    # what a person reads: one line per source, the generation the launcher needs, the count
    text = io.StringIO()
    write_table(found, text)
    head, small, big, last = text.getvalue().splitlines()
    assert head.split() == [
        "source",
        "generation",
        "sealed",
        "under",
        "docs",
        "own",
        "GB",
        "left",
        "out",
        "now",
    ]
    assert small.split() == ["small", GID, "r0-000000000000", "2", "0.00", "1"]
    assert big.split() == ["big", GID, "no", "stamp", "5", "0.00", "3"]
    assert last.startswith(
        f"stale: 2 source(s) refined under another rule than today's ({today} for the first)"
    )
    # a source whose vault pointer cannot be read does not end the listing

    def current(sid: str) -> Generation | None:
        if sid == "small":
            raise RuntimeError("CURRENT names a generation that is not there")
        return vault.current(sid)

    assert [s.source_id for s in stale_sources(specs, adapters, refinery, current)] == ["big"]


def test_an_adapter_without_a_rule_seals_nothing_extra() -> None:
    assert refine_stamp(Plain(), spec("docs", "plain")) is None  # type: ignore[arg-type]
    assert refine_seal(Plain(), spec("docs", "plain")) == {}  # type: ignore[arg-type]
    assert refine_seal(Zim(), spec("se")) == {"rules": rules_stamp(DEFAULT_SKIP_PATHS, 1)}  # type: ignore[arg-type]


def test_the_registered_kiwix_adapter_names_its_rule() -> None:
    """The adapter the registry's ``kiwix-opds`` loads (the mirror adapter), not only its base class."""
    from wsp_adapters import load_adapter
    from wsp_adapters.kiwix import REFINE_RECIPE

    se = replace(spec("se"), raw={"access": {"adapter": ZIM, "selector": {"category": "stack_exchange"}}})
    assert refine_seal(load_adapter(ZIM), se) == {"rules": rules_stamp(DEFAULT_SKIP_PATHS, REFINE_RECIPE)}


def test_wsp_index_stale_reads_only_and_waits_for_no_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It runs beside a heavy job and an index writer: it takes neither lock and opens no index."""
    from test_cli_autonomy import ROOT

    from wsp_cli.locks import HEAVY, INDEX, exclusive, lock_dir_for
    from wsp_cli.main import main

    monkeypatch.chdir(ROOT)
    monkeypatch.delenv("WSP_CONFIG_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("WSP__VAULT__ROOT", str(tmp_path / "vault"))
    monkeypatch.setenv("WSP__INDEX__ROOT", str(tmp_path / "index"))
    monkeypatch.setenv("WSP__ORCHESTRATOR__STATE_DB", str(tmp_path / "state" / "o.sqlite3"))
    monkeypatch.setenv("WSP__ORCHESTRATOR__WORKDIR", str(tmp_path / "work"))
    (tmp_path / "vault" / "library").mkdir(parents=True)
    out = io.StringIO()
    with (
        exclusive(lock_dir_for(tmp_path / "index"), HEAVY),
        exclusive(lock_dir_for(tmp_path / "index"), INDEX),
    ):
        assert main(["index", "stale", "--count"], out=out) == 0
    assert out.getvalue() == "stale: no source was refined under an older rule\n"
    assert not (tmp_path / "index" / "lexical").exists()
    assert not (tmp_path / "index" / "refinery").exists()
    raw = io.StringIO()
    assert main(["index", "stale", "--json"], out=raw) == 0
    assert json.loads(raw.getvalue()) == []
