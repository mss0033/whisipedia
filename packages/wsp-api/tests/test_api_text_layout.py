"""A document says how its text's lines read and whether its page writes formulas in dollar signs
(registry ``text_layout`` and ``math``; trawl 2026-11-10, P4-1).

Lines of verse, of a drug label and of an Act were joined into run-on paragraphs by a reader that
could not tell them from a hard-wrapped book; ProofWiki's formulas stayed raw TeX."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import httpx
import pytest

from wsp_api.convert import document
from wsp_api.schemas import Rendition
from wsp_core.ids import content_hash, make_doc_id
from wsp_core.model import DocRecord, SourceSpec, SourceStatus, Tier
from wsp_core.registry import RegistryError, load_registry

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = ROOT / "registry/schema/source.schema.json"
ENTRY = (
    "schema_version: 1\nsources:\n  - {id: x, name: X, domain: [a], tier: T1, status: candidate,"
    " license: CC0-1.0, legal_basis: open-license"
)


def spec(source_id: str, **raw: object) -> SourceSpec:
    return SourceSpec(
        id=source_id,
        name=source_id,
        tier=Tier.T1,
        status=SourceStatus.ACTIVE,
        license="CC0-1.0",
        legal_basis="open-license",
        domain=("literature",),
        raw=raw,
    )


def rec(source_id: str, native_id: str, text: str = "one\ntwo") -> DocRecord:
    return DocRecord(
        doc_id=make_doc_id(source_id, native_id),
        source_id=source_id,
        native_id=native_id,
        title="A page",
        lang="en",
        license="CC0-1.0",
        text=text,
        content_hash=content_hash(text),
    )


def wire(doc: DocRecord, source: SourceSpec | None, **kw: object) -> dict[str, object]:
    return document(doc, spec=source, **kw).model_dump()  # type: ignore[arg-type]


def test_a_document_carries_its_sources_text_layout() -> None:
    poem = rec("ganjoor-persian-poetry", "ganjoor:hafez/ghazal/sh1")
    assert wire(poem, spec("ganjoor-persian-poetry", text_layout="verse")).get("text_layout") == "verse"
    assert wire(poem, spec("dailymed", text_layout="lines")).get("text_layout") == "lines"
    # Wrapped prose is the absence of the field, for a source that says nothing or an unknown source.
    assert wire(poem, spec("gutenberg")).get("text_layout", "missing") is None
    assert wire(poem, None).get("text_layout", "missing") is None
    # A value the reader does not know is not passed on as if it were one.
    assert wire(poem, spec("x", text_layout="columns")).get("text_layout", "missing") is None


def test_dollar_math_is_said_only_for_the_page_on_screen() -> None:
    proofwiki = spec("kiwix-proofwiki-org-en-all", math="dollars")
    page = rec("kiwix-proofwiki-org-en-all", "Pythagoras's_Theorem")
    assert wire(page, proofwiki, html="<p>$a^2$</p>").get("math") == "dollars"
    # No page, no formulas to typeset: the flag describes `html`.
    assert wire(page, proofwiki).get("math", "missing") is None
    # Another source's page shown for this title is not this source's markup.
    other = Rendition(
        source_id="wikipedia-en-zim", generation_id="2026-10-01", doc_id="wsp:wikipedia-en-zim/X"
    )
    assert wire(page, proofwiki, html="<p>$5</p>", rendition=other).get("math", "missing") is None
    assert wire(page, spec("wikipedia-en-zim"), html="<p>$5 and $10</p>").get("math", "missing") is None


def test_dollar_math_by_book_names_the_mathematical_sites_only() -> None:
    books = spec("stackexchange", math={"dollars": ["math.stackexchange.com", "mathoverflow.net"]})

    def flag(native_id: str) -> object:
        return wire(rec("stackexchange", native_id), books, html="<p>$x$</p>").get("math", "missing")

    assert flag("math.stackexchange.com_en_all/questions/2181538/a-question") == "dollars"
    assert flag("mathoverflow.net_en_all_2026-02/questions/1/q") == "dollars"
    assert flag("math.stackexchange.com/questions/1/q") == "dollars"
    # A price on the money site stays a price; a book that merely starts with a listed name is not it.
    assert flag("money.stackexchange.com_en_all/questions/9/is-5-or-10-a-fair-fee") is None
    assert flag("math.stackexchange.com.evil_en_all/questions/1/q") is None
    assert flag("mathematica.stackexchange.com_en_all/questions/1/q") is None


def test_the_registry_names_the_line_structured_and_dollar_sources() -> None:
    raw = {s.id: s.raw for s in load_registry(ROOT / "registry/sources.yaml", SCHEMA)}
    for source_id in ("ganjoor-persian-poetry", "ecpa-poetry", "benyehuda-hebrew"):
        assert raw[source_id].get("text_layout") == "verse", source_id
    for source_id in ("legislation-gov-uk", "medlineplus", "dailymed"):
        assert raw[source_id].get("text_layout") == "lines", source_id
    for source_id in ("kiwix-proofwiki-org-en-all", "kiwix-stacks-math-columbia-edu-en-all"):
        assert raw[source_id].get("math") == "dollars", source_id
    stack = raw["stackexchange"].get("math")
    assert isinstance(stack, dict)
    books = [str(b) for b in cast(dict[str, list[object]], stack)["dollars"]]
    assert "math.stackexchange.com" in books
    # Stack Exchange is one source of many sites: never every page of it.
    assert not any(b.startswith(("money.", "travel.", "bitcoin.")) for b in books)
    # Hard-wrapped prose keeps its joined lines: nothing else took the key by accident.
    assert raw["gutenberg"].get("text_layout") is None


@pytest.mark.parametrize(
    ("extra", "ok"),
    [
        (", text_layout: verse}", True),
        (", text_layout: lines}", True),
        (", math: dollars}", True),
        (", math: {dollars: [math.stackexchange.com]}}", True),
        (", text_layout: columns}", False),
        (", math: euros}", False),
        (", math: {dollars: []}}", False),
        (", math: {dollars: ['Math Site']}}", False),
        (", math: {euros: [a]}}", False),
    ],
)
def test_the_schema_knows_the_two_keys_and_their_values(tmp_path: Path, extra: str, ok: bool) -> None:
    reg = tmp_path / "r.yaml"
    reg.write_text(ENTRY + extra + "\n")
    if ok:
        (only,) = load_registry(reg, SCHEMA)
        assert set(only.raw) & {"text_layout", "math"}
    else:
        with pytest.raises(RegistryError):
            load_registry(reg, SCHEMA)


def test_the_served_contract_documents_both_fields(client: httpx.Client) -> None:
    props = client.get("/v1/openapi.json").json()["components"]["schemas"]["Document"]["properties"]
    assert "verse" in str(props.get("text_layout"))
    assert "dollars" in str(props.get("math"))
