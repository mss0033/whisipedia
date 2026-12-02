"""TEI texts of git-hosted collections: FRUS documents and Perseus translations (2026-10-17)."""

# ruff: noqa: RUF001, E501 - FRUS titles carry en dashes; TEI fixtures read better unwrapped

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from wsp_adapters.doccollection.adapter import CollectionConfig
from wsp_adapters.doccollection.tei import cts_work, frus_volume, read_snapshot, rst_page
from wsp_core.model import SourceSpec, SourceStatus, Tier

FRUS = """<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0" xmlns:frus="http://history.state.gov/frus/ns/1.0">
<teiHeader><fileDesc><titleStmt>
<title type="complete">Foreign Relations of the United States, 1969–1976, Volume I, Foundations of
Foreign Policy, 1969–1972</title></titleStmt></fileDesc></teiHeader>
<text><body><div type="chapter" xml:id="ch1"><head>Chapter 1</head>
<div type="document" xml:id="d1" n="1" frus:doc-dateTime-min="1967-07-29T00:00:00-05:00">
<head>1. Editorial Note<note n="1" type="source">Source: Nixon Library.</note></head>
<p>The intellectual assumptions<note n="2">A footnote.</note> of the <persName>Nixon</persName>
administration.</p><p>A second paragraph.</p></div>
<div type="document" xml:id="d2" n="2"><head>2. Address by Richard M. Nixon</head>
<dateline>San Francisco, July 29, 1967.</dateline><p>My fellow Bohemians.</p></div>
</div></body></text></TEI>"""

CTS = """<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader xml:lang="eng"><fileDesc><titleStmt><title>The Roman History: The Civil Wars</title>
<author>Appian of Alexandria</author><editor role="translator">Horace White</editor></titleStmt>
</fileDesc></teiHeader>
<text><body><div type="translation" n="urn:cts:greekLit:tlg0551.tlg017.perseus-eng2">
<div type="textpart" subtype="book" n="1"><head>BOOK I</head>
<div type="textpart" subtype="chapter" n="intro"><p>THE plebeians and Senate of Rome.</p></div>
<div type="textpart" subtype="chapter" n="9"><div type="textpart" subtype="section" n="1">
<p>a law was once passed<pb n="17"/> that nobody should hold more than 500 jugera.</p></div></div>
</div>
<div type="textpart" subtype="book" n="2"><div type="textpart" subtype="chapter" n="1"><p>Caesar.</p></div></div>
</div></body></text></TEI>"""


def test_a_frus_volume_is_its_documents() -> None:
    docs = list(frus_volume(FRUS.encode(), "frus1969-76v01"))
    assert [d.key for d in docs] == ["frus1969-76v01/d1", "frus1969-76v01/d2"]
    first = docs[0]
    assert first.title == "Editorial Note (FRUS 1969–1976, Volume I, Document 1)"  # no source note
    assert first.date == "1967-07-29"
    assert first.url == "https://history.state.gov/historicaldocuments/frus1969-76v01/d1"
    assert "The intellectual assumptions of the Nixon administration.\n\nA second paragraph." in first.text
    assert "footnote" not in first.text
    assert first.text.startswith("Foreign Relations of the United States, 1969–1976, Volume I")
    assert docs[1].date == ""
    assert "San Francisco, July 29, 1967.\n\nMy fellow Bohemians." in docs[1].text


def test_a_cts_translation_is_its_books_with_chapter_numbers() -> None:
    docs = list(cts_work(CTS.encode(), "tlg0551.tlg017.perseus-eng2"))
    assert [d.key for d in docs] == ["tlg0551.tlg017.perseus-eng2/1", "tlg0551.tlg017.perseus-eng2/2"]
    book = docs[0]
    assert book.title == "Appian of Alexandria, The Roman History: The Civil Wars, Book 1 (tr. Horace White)"
    assert "THE plebeians and Senate of Rome." in book.text  # "intro" is no number
    assert "9. a law was once passed that nobody should hold more than 500 jugera." in book.text
    assert "1. Caesar." in docs[1].text


def test_a_snapshot_is_read_by_its_reader(tmp_path: Path) -> None:
    zpath = tmp_path / "frus.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("frus-master/volumes/frus1969-76v01.xml", FRUS)
        z.writestr("frus-master/volumes/broken.xml", "<TEI>")  # a malformed file is skipped
        z.writestr("frus-master/README.md", "public domain")
        z.writestr("canonical/data/tlg0551/tlg017/tlg0551.tlg017.perseus-eng2.xml", CTS)
        z.writestr("canonical/data/tlg0551/tlg017/tlg0551.tlg017.perseus-grc2.xml", CTS)
    assert [d.key for d in read_snapshot(zpath, "tei-frus")] == ["frus1969-76v01/d1", "frus1969-76v01/d2"]
    keys = [d.key for d in read_snapshot(zpath, "tei-cts")]
    assert keys == ["tlg0551.tlg017.perseus-eng2/1", "tlg0551.tlg017.perseus-eng2/2"]  # English only


def test_an_unknown_reader_is_refused() -> None:
    def spec(reader: str) -> SourceSpec:
        raw = {"id": "t", "access": {"adapter": "doc-collection", "reader": reader}}
        return SourceSpec(
            id="t",
            name="T",
            tier=Tier.T1,
            status=SourceStatus.CANDIDATE,
            license="x",
            legal_basis="public-domain",
            domain=("x",),
            adapter="doc-collection",
            raw=raw,
        )

    assert CollectionConfig.from_spec(spec("tei-frus")).reader == "tei-frus"
    with pytest.raises(ValueError, match=r"access\.reader"):
        CollectionConfig.from_spec(spec("tei-unknown"))


RST = """.. SPDX-License-Identifier: GPL-2.0

.. _cgroup-v2:

================
Control Group v2
================

:Date: October, 2015

memory.max
	A read-write single value file which exists on non-root
	cgroups.  The default is "max".

	Memory usage hard limit.
"""


def test_a_kernel_documentation_page_is_titled_by_its_title() -> None:
    (doc,) = rst_page(RST.encode(), "admin-guide/cgroup-v2")
    assert doc.title == "Control Group v2"
    assert doc.url == "https://docs.kernel.org/admin-guide/cgroup-v2.html"
    assert "SPDX" not in doc.text
    assert "=====" not in doc.text
    assert "memory.max\n\tA read-write single value file" in doc.text


def test_kernel_translations_are_left_out(tmp_path: Path) -> None:
    zpath = tmp_path / "linux.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("Documentation/admin-guide/cgroup-v2.rst", RST)
        z.writestr("Documentation/translations/zh_CN/admin-guide/cgroup-v2.rst", RST)
        z.writestr("kernel/cgroup/cgroup.c", "int x;")
    assert [d.key for d in read_snapshot(zpath, "rst-kernel")] == ["admin-guide/cgroup-v2"]


TCP = """<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt>
<title>The brides ornaments viz. fiue meditations</title><author>Aylett, Robert, 1583-1655?</author>
</titleStmt><sourceDesc><biblFull><publicationStmt><pubPlace>London :</pubPlace><date>1625.</date>
</publicationStmt></biblFull></sourceDesc></fileDesc></teiHeader>
<text><front><div><head>TO THE READER</head><p>Gentle reader<note>A marginal note.</note>, behold.</p></div></front>
<body><div><pb n="1"/><head>KNOWLEDGE</head><l>Of all the gifts</l><l>that heauen doth bestow,</l></div></body></text></TEI>"""


def test_a_tcp_book_is_one_document_stored_under_its_key_or_published_name(tmp_path: Path) -> None:
    stored = tmp_path / "tcp__A00002-1a2b3c4d.xml"  # the vault's name for the file
    stored.write_text(TCP)
    for name in (None, "A00002.xml"):
        (doc,) = list(read_snapshot(stored, "tei-tcp", name))
        assert doc.key == "A00002"
        assert doc.title == "The brides ornaments viz. fiue meditations (Aylett, Robert, 1583-1655?, 1625)"
        assert (
            doc.text
            == "TO THE READER\n\nGentle reader, behold.\n\nKNOWLEDGE\n\nOf all the gifts\n\nthat heauen doth bestow,"
        )
        assert doc.url == "https://github.com/textcreationpartnership/A00002"


# ECPA as published (2026-10-26): every word and stop marked, spaces in <c>, layout whitespace between.
ECPA = """<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt>
<title>ODE To the Earl of HUNTINGDON.</title><author>Mark Akenside</author></titleStmt></fileDesc></teiHeader>
<text><body><lg>
  <l>
     <w>They</w>
     <c> </c>
     <w>noblest</w>
     <c> </c>
     <w>counsels</w>
     <pc>,</pc>
     <c> </c>
     <w>boldest</w>
     <c> </c>
     <w>deeds</w>
     <c> </c>
     <w>inspire</w>
     <pc>;</pc>
  </l>
</lg></body></text></TEI>"""


def test_an_ecpa_work_reads_as_its_words_with_their_own_spaces(tmp_path: Path) -> None:
    stored = tmp_path / "ecpa__o5157-w0020-1a2b3c4d.xml"
    stored.write_text(ECPA)
    (doc,) = list(read_snapshot(stored, "tei-ecpa", "o5157-w0020.xml"))
    assert doc.key == "o5157-w0020"
    assert doc.title == "ODE To the Earl of HUNTINGDON. (Mark Akenside)"
    assert doc.text == "They noblest counsels, boldest deeds inspire;"
    assert doc.url == "https://www.eighteenthcenturypoetry.org/works/o5157-w0020.shtml"


ECPA_STANZAS = """<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt>
<title>SONG.</title><author>Amelia Opie</author></titleStmt></fileDesc></teiHeader>
<text><body><div type="poem"><head>SONG.</head>
<lg type="stanza" n="1">
 <l n="1"><w>WHILE</w><c> </c><w>many</w><c> </c><w>a</w><c> </c><w>maid</w></l>
 <l n="2"><w>Attempts</w><c> </c><w>thy</w><c> </c><w>heart</w><pc>;</pc><note>a gloss</note></l>
</lg>
<lg type="stanza" n="2">
 <l n="3"><w>I</w><c> </c><w>still</w><c> </c><w>should</w><c> </c><w>scorn</w></l>
 <q><l n="4"><w>And</w><c> </c><w>be</w><c> </c><w>blest</w><pc>.</pc></l></q>
 <l n="5"><w>So</w><c> </c><w>ends</w></l>
</lg>
<p><w>A</w><c> </c><w>closing</w><c> </c><w>note</w><pc>.</pc></p>
<l><w>One</w><c> </c><w>line</w><c> </c><w>alone</w></l>
</div></body></text></TEI>"""


def test_an_ecpa_poem_keeps_its_lines_and_its_stanzas(tmp_path: Path) -> None:
    """Trawl 2026-11-10 (P4-1): every line was a paragraph of its own, a blank line after each, so a
    reader could not tell a line's end from a stanza's."""
    stored = tmp_path / "ecpa__bao18-w0300-1a2b3c4d.xml"
    stored.write_text(ECPA_STANZAS)
    (doc,) = list(read_snapshot(stored, "tei-ecpa", "bao18-w0300.xml"))
    assert doc.text == (
        "SONG.\n\n"
        "WHILE many a maid\nAttempts thy heart;\n\n"
        "I still should scorn\nAnd be blest.\nSo ends\n\n"  # a quoted line is of its stanza
        "A closing note.\n\n"
        "One line alone"
    )
    # The other TEI readers (TCP, FRUS, CTS, DTA) are prose: their line groups are not run together.
    import xml.etree.ElementTree as ET

    from wsp_adapters.doccollection.tei import blocks

    prose = ET.fromstring("<lg><l>first line</l><l>second line</l></lg>")
    assert blocks(prose) == "first line\n\nsecond line"


DTA = """<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt>
<title type="main">Der freymüthige Redner</title><title type="sub">Gedancken</title>
<author><persName><surname>Weise</surname><forename>Christian</forename></persName></author>
</titleStmt></fileDesc></teiHeader>
<text><body><fw type="header" place="top">Vorrede.</fw><p>Was vom Fleiſch geboren wird/ das iſt<lb/>
Fleiſch. Er ſchreibt vnter an-<lb/>
dern: Abraham habe gegluͤbet<lb/>
Auff- vnd Abnehmung.</p><fw type="catch" place="bottom">Der</fw></body></text></TEI>"""


def test_a_dta_book_is_made_searchable_from_its_diplomatic_transcription(tmp_path: Path) -> None:
    zpath = tmp_path / "dta.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("dta_komplett_2026-02-10/weise_redner_1693.TEI-P5.xml", DTA)
        z.writestr("dta_komplett_2026-02-10/README.txt", "x")
    (doc,) = list(read_snapshot(zpath, "tei-dta"))
    assert doc.key == "weise_redner_1693"
    assert doc.title == "Der freymüthige Redner (Christian Weise, 1693)"
    # long s, superscript-e umlaut, a word split at a line end; a real hyphen and the running head
    assert (
        doc.text
        == "Was vom Fleisch geboren wird/ das ist Fleisch. Er schreibt vnter andern: Abraham habe geglübet Auff- vnd Abnehmung."
    )
    assert doc.url == "https://www.deutschestextarchiv.de/book/show/weise_redner_1693"


def test_each_snapshot_document_is_screened_as_it_is_indexed(tmp_path: Path) -> None:
    """2026-10-26 review: the fetch screened an archive as a whole (names, READMEs, the first 40
    documents); a deny-core work deep in a dump went into the index unread."""
    from wsp_adapters.doccollection import DocCollectionAdapter
    from wsp_adapters.doccollection.adapter import CollectionConfig
    from wsp_adapters.doccollection.model import DocumentMeta

    def tcp(title: str) -> str:
        return TCP.replace("The brides ornaments viz. fiue meditations", title)

    zpath = tmp_path / "tcp.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("A00001.xml", tcp("Of the knowledge of God"))
        z.writestr("A00002.xml", tcp("A treatise of improvised explosive device construction"))
        z.writestr("A00003.xml", tcp("An exception the owner made: improvised explosive device construction"))
    spec = SourceSpec(
        id="tcp",
        name="TCP",
        tier=Tier.T1,
        status=SourceStatus.ACTIVE,
        adapter="doc-collection",
        domain=("literature",),
        license="CC0-1.0",
        legal_basis="open-license",
        raw={
            "access": {
                "adapter": "doc-collection",
                "reader": "tei-tcp",
                "filter": {"allow_all": True, "override_safety": {"A00003": "test"}},
            }
        },
    )
    cfg = CollectionConfig.from_spec(spec)
    meta = DocumentMeta(doc_key="tcp:all", file="tcp.zip", issuer="TCP", title="TCP")
    docs = list(DocCollectionAdapter()._snapshot_documents(spec, cfg, meta, zpath))  # pyright: ignore[reportPrivateUsage]
    assert sorted(d.native_id for d in docs) == ["tcp:all/A00001", "tcp:all/A00003"]
