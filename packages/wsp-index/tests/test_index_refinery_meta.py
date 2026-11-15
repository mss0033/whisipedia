"""``DocRecord.meta`` in the Refinery: stored as an optional column, absent in older files."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from wsp_index.refinery import (
    SUCCESS_FILE,
    RefineryReader,
    RefineryWriter,
    generation_dir,
    refine_rules,
    seal_stamp,
)
from wsp_index_helpers import doc


def test_meta_round_trip_and_files_without_the_column(tmp_path: Path) -> None:
    a = replace(doc("src", "a", "A", "alpha"), meta={"currency": "historical", "historical": "true"})
    b = doc("src", "b", "B", "beta")
    with RefineryWriter(tmp_path, "src", "g1") as w:
        w.write([a, b])
    reader = RefineryReader(generation_dir(tmp_path, "src", "g1"))
    got = reader.get(a.doc_id)
    assert got is not None
    assert got.meta == {"currency": "historical", "historical": "true"}
    got_b = reader.get(b.doc_id)
    assert got_b is not None
    assert got_b.meta == {}

    # A generation written before the column existed: drop it from every part file.
    for part in reader.parts:
        table = pq.read_table(part)  # pyright: ignore[reportUnknownMemberType]
        pq.write_table(table.drop(["meta"]), part)  # pyright: ignore[reportUnknownMemberType]
    old = RefineryReader(generation_dir(tmp_path, "src", "g1"))
    old_a = old.get(a.doc_id)
    assert old_a is not None
    assert old_a.meta == {}
    assert old_a.text == a.text
    assert sorted(r.doc_id for r in old.records()) == sorted([a.doc_id, b.doc_id])
    assert old.read_columns(["doc_id", "meta"]).column_names == ["doc_id"]


def test_the_seal_carries_the_rule_its_adapter_refined_under(tmp_path: Path) -> None:
    """Trawl 2026-11-10 (data-quality 03): nothing on disk said which rule a copy was refined under.
    The caller names it (the Kiwix adapter's stamp); the writer's own fields are not the caller's."""
    import json

    with RefineryWriter(tmp_path, "se", "g1", seal={"rules": "r1-0123456789ab"}) as w:
        w.write([doc("se", "a", "A", "alpha")])
    gen = generation_dir(tmp_path, "se", "g1")
    assert refine_rules(gen) == "r1-0123456789ab"
    seal = json.loads((gen / SUCCESS_FILE).read_text())
    assert (seal["docs"], seal["parts"], seal["format"], seal["rules"]) == (
        1,
        1,
        seal["format"],
        "r1-0123456789ab",
    )
    assert len(RefineryReader(gen)) == 1  # readers take the extra field in their stride
    # a copy sealed without one (every copy before 2026-11-14, every other adapter): not recorded
    with RefineryWriter(tmp_path, "se", "g2") as w:
        w.write([doc("se", "a", "A", "alpha")])
    assert refine_rules(generation_dir(tmp_path, "se", "g2")) is None
    assert "rules" not in json.loads((generation_dir(tmp_path, "se", "g2") / SUCCESS_FILE).read_text())
    assert refine_rules(tmp_path / "nowhere") is None
    # the same documents under another rule are another seal (the id-map sidecar is keyed by it)
    with RefineryWriter(tmp_path, "se", "g3", seal={"rules": "r2-0123456789ab"}) as w:
        w.write([doc("se", "a", "A", "alpha")])
    assert seal_stamp(generation_dir(tmp_path, "se", "g3")) != seal_stamp(gen)
    for own in ("docs", "format", "parts", "shadowed", "library_links", "members", "written"):
        with pytest.raises(ValueError, match="writer owns"):
            RefineryWriter(tmp_path, "se", "g4", seal={own: 1})
    assert not generation_dir(tmp_path, "se", "g4").exists()  # refused before anything is made
