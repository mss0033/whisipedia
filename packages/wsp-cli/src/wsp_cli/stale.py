"""``wsp index stale``: the sources whose refined copy was written under another rule than today's.

A fix to an adapter reaches a source only when the source is refined again, and nothing on disk said
which sources an older rule had refined: on 2026-11-10, 120 of 124 Kiwix sources predated the fixes of
11-05 and three in ten of Stack Exchange's 46.9 M documents were user profiles the rule of the day
would leave out (trawl 2026-11-10, data-quality 01 and 03). Since then a refine records the rule it
ran under in the seal of its copy (:func:`wsp_cli.indexer.refine_seal`), and this command compares it
with the adapter's stamp of today.

Read-only: it takes no lock, opens no index and writes nothing. It reads each listed source's seal
(one small file on the Refinery) and, with ``count``, the ``doc_id`` column of a stale copy, to say
how many of its documents today's rule leaves out: the same :class:`~wsp_core.listing.JunkRule` the
refine, search and Random ask.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from wsp_cli.indexer import refine_stamp
from wsp_core.listing import JunkRule, junk_rule
from wsp_core.memory import drop_file_cache
from wsp_core.model import Generation, SourceSpec, searchable
from wsp_core.ports import SourceAdapter
from wsp_index.refinery import (
    SUCCESS_FILE,
    RefineryReader,
    generation_dir,
    is_sealed,
    refine_rules,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class StaleSource:
    """A source to refine again: an unpartitioned, searchable source whose adapter names a rule."""

    source_id: str
    generation_id: str  # the vault's current generation: what a refine-again reads (the launcher needs it)
    sealed_under: str | None  # the stamp in the seal; None: sealed before the stamp existed
    current: str  # the adapter's stamp of today
    docs: int  # documents in the refined copy
    vault_bytes: int  # the current generation's own files: a bundle's books carried from earlier
    # generations are read by a refine too and are NOT counted (its documents say how large it is)
    junk: int | None = None  # documents of the copy today's rule leaves out; None: not counted

    def to_json(self) -> dict[str, object]:
        return {
            "source": self.source_id,
            "generation": self.generation_id,
            "sealed_under": self.sealed_under,
            "current": self.current,
            "docs": self.docs,
            "vault_bytes": self.vault_bytes,
            "junk": self.junk,
        }


def junk_count(reader: RefineryReader, rule: JunkRule, source_id: str) -> int:
    """How many documents of a sealed copy ``rule`` leaves out: one pass over its ``doc_id`` column
    (about 7 KB a row group; each part's page cache is given back as it is read)."""
    prefix = f"wsp:{source_id}/"
    n = 0
    for part, path in enumerate(reader.parts):
        try:
            table, _ = reader.part_table(part, ["doc_id"])
            n += sum(1 for d in table.column("doc_id").to_pylist() if rule.is_junk(str(d)[len(prefix) :]))
        finally:
            drop_file_cache(path)
    return n


def stale_sources(
    specs: Iterable[SourceSpec],
    adapters: Mapping[str, SourceAdapter],
    refinery: Path,
    current: Callable[[str], Generation | None],
    *,
    count: bool = False,
    only: Sequence[str] = (),
) -> list[StaleSource]:
    """Stale sources, smallest first: by documents, then by the bytes of the generation's own files
    (a bundle carries books from earlier generations, so its own bytes understate what a refine reads).

    Left out: a source whose adapter names no rule (everything but ZIM archives today), a partitioned
    or unsearchable one (``refine-again`` refuses both), one without a current generation, one whose
    current generation has no sealed refined copy yet (its first refine runs under today's rule; the
    older copy served meanwhile is replaced by it, and refine-again could not reach it), and one whose
    vault pointer cannot be read (``wsp status`` reports that; one bad source does not end the list)."""
    out: list[StaleSource] = []
    for spec in specs:
        if (only and spec.id not in only) or spec.partitioned or not searchable(spec):
            continue
        adapter = next(
            (adapters[k] for k in (spec.adapter, spec.id) if k is not None and k in adapters), None
        )
        today = None if adapter is None else refine_stamp(adapter, spec)
        if today is None:
            continue
        try:
            gen = current(spec.id)
        except Exception as exc:  # a dangling pointer: `wsp status` reports it; the list goes on
            log.warning("%s: no current generation to look at (%s)", spec.id, exc)
            continue
        if gen is None:
            continue
        gen_dir = generation_dir(refinery, spec.id, gen.generation_id)
        if not is_sealed(gen_dir):
            continue
        sealed = refine_rules(gen_dir)
        if sealed == today:
            continue
        docs = int(json.loads((gen_dir / SUCCESS_FILE).read_text(encoding="utf-8")).get("docs", 0))
        rule = junk_rule(spec)
        junk = (
            junk_count(RefineryReader(gen_dir, map_ids=False), rule, spec.id)
            if count and rule is not None
            else None
        )
        out.append(
            StaleSource(
                spec.id, gen.generation_id, sealed, today, docs, sum(a.size for a in gen.artifacts), junk
            )
        )
    return sorted(out, key=lambda s: (s.docs, s.vault_bytes, s.source_id))


def write_table(found: Sequence[StaleSource], out: TextIO) -> None:
    """The listing a person reads. "own GB" is the current generation's own files: a bundle's books
    carried from earlier generations are not in it."""
    if not found:
        out.write("stale: no source was refined under an older rule\n")
        return
    out.write(
        f"{'source':<44} {'generation':<22} {'sealed under':<16} {'docs':>11} {'own GB':>8}  left out now\n"
    )
    for s in found:
        junk = "-" if s.junk is None else f"{s.junk:,}"
        out.write(
            f"{s.source_id:<44} {s.generation_id:<22} {s.sealed_under or 'no stamp':<16} {s.docs:>11,} "
            f"{s.vault_bytes / 1e9:>8.2f}  {junk}\n"
        )
    out.write(
        f"stale: {len(found)} source(s) refined under another rule than today's "
        f"({found[0].current} for the first); `wsp index build --refine-again --source ID` refines one\n"
    )
