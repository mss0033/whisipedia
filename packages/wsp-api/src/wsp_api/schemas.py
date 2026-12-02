"""Wire models for HTTP ``/v1`` (PLAN §11.1, §12.2).

This module is the source of truth for the public JSON shapes. It imports nothing but pydantic so it
can be read (and mirrored by ``wsp_sdk.models``) without pulling in the server stack. The exported
OpenAPI spec (``docs/api/openapi.json``) is generated from it, and the Navigator's TypeScript types are
generated from that spec. Adding an optional field is a minor change; removing or renaming one is
breaking and needs an ADR.

Response models mark every field as required in the serialization schema (it is always sent, possibly
as ``null``), so generated clients do not have to guess.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

API_VERSION = "1.4.0"


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, json_schema_serialization_defaults_required=True)


# --- Shared enums -------------------------------------------------------------------------------


class DocKind(StrEnum):
    """What kind of site a source is: drives result filters, badges and the start page (PLAN §10.3)."""

    ENCYCLOPEDIA = "encyclopedia"
    BOOKS = "books"
    PAPERS = "papers"
    LAW = "law"
    MAPS = "maps"
    QA = "qa"
    DICTIONARY = "dictionary"
    DATA = "data"
    MEDICINE = "medicine"
    NEWS = "news"
    VIDEO = "video"
    AUDIO = "audio"
    OTHER = "other"


class SourceHealth(StrEnum):
    """Status lamp: ``offline`` = nothing promoted, ``degraded`` = current generation failed scrub."""

    OK = "ok"
    STALE = "stale"
    DEGRADED = "degraded"
    OFFLINE = "offline"


class QueryIntent(StrEnum):
    """Router intents (PLAN §9.3)."""

    LOOKUP = "lookup"
    DEFINE = "define"
    HOW_TO = "how-to"
    NAVIGATE = "navigate"
    LOCATE = "locate"
    COMPARE = "compare"
    ASK = "ask"


# --- Errors ------------------------------------------------------------------------------------


class ErrorBody(_Wire):
    code: str = Field(description="Stable machine-readable error code, e.g. `document_not_found`.")
    message: str = Field(description="Human-readable explanation. Not stable; do not parse.")


class ErrorResponse(_Wire):
    """Every non-2xx response has this shape."""

    error: ErrorBody


# --- Health ------------------------------------------------------------------------------------


class Health(_Wire):
    status: Literal["ok"] = "ok"
    api_version: str = API_VERSION
    sources: int = Field(description="Number of sources in the registry.")
    storage: Literal["ok", "unreachable"] = Field(
        default="ok",
        description="Whether the library's storage answers. While it is unreachable the API stays up "
        "and answers 503 `storage_unavailable` (with Retry-After) for what it cannot read.",
    )


# --- Sources & generations ---------------------------------------------------------------------


class GenerationInfo(_Wire):
    source_id: str
    generation_id: str = Field(description="Snapshot handle, e.g. `2026-10-01`. Immutable once sealed.")
    status: Literal["staging", "sealed", "degraded", "pruned"]
    sealed_at: datetime | None = None
    artifact_count: int = 0
    total_bytes: int = 0
    current: bool = Field(default=False, description="True if this is the promoted generation.")


class SourceInfo(_Wire):
    id: str
    name: str
    tier: Literal["T1", "T2", "T3", "X"]
    status: Literal["candidate", "active", "paused", "retired", "excluded"] = Field(
        description="Registry lifecycle status. See `health` for the status lamp."
    )
    license: str
    legal_basis: str
    domain: list[str]
    adapter: str | None = None
    cadence: str | None = Field(default=None, description="ISO 8601 duration, e.g. `P1M`.")
    strategy: str | None = None
    irreplaceable: bool = False
    address: str = Field(description="Navigator address of the source's site, e.g. `wsp://rfc`.")
    current_generation: str | None = None
    publisher: str | None = None
    description: str | None = None
    kind: DocKind = Field(default=DocKind.OTHER, description="Derived from the first registry domain.")
    health: SourceHealth = SourceHealth.OFFLINE
    doc_count: int | None = Field(default=None, description="Live documents; null if unknown.")
    bytes: int | None = Field(default=None, description="Size of the current generation.")
    as_of: datetime | None = Field(default=None, description="When the current generation was sealed.")
    home_doc_id: str | None = Field(default=None, description="Landing document of the site, if any.")
    readable: bool = Field(
        default=False,
        description="The site has something to read (held, with documents or served from ZIM archives); "
        "planned sources and raw data are not linked as sites.",
    )
    related: list[str] = Field(
        default_factory=list[str], description="Source ids sharing a domain (webring bar)."
    )


class SourcePage(_Wire):
    items: list[SourceInfo]
    next_cursor: str | None = Field(default=None, description="Pass as `cursor` for the next page.")


class GenerationPage(_Wire):
    items: list[GenerationInfo]
    next_cursor: str | None = None


# --- Documents ---------------------------------------------------------------------------------


class OtherCopy(_Wire):
    """Another copy of the same work in the library, and why a reader might prefer it."""

    doc_id: str
    source_id: str
    address: str
    why: str = Field(
        description='e.g. "the illustrated edition", "the complete text as rendered by Wikisource".'
    )


class PartRef(_Wire):
    """One part of a document read in parts (a long PDF's chapter), or the whole of it."""

    doc_id: str
    address: str
    title: str
    first_page: int | None = Field(default=None, description="The page of the original it starts on.")


class DocumentParts(_Wire):
    """Where a part sits in the whole: the whole document, its parts in order, and this one's place."""

    whole: PartRef
    parts: list[PartRef] = Field(default_factory=list[PartRef])
    index: int | None = Field(
        default=None, description="This document's place in `parts`; null when it is the whole."
    )


class DocumentLink(_Wire):
    href: str = Field(description="The link as recorded by the Refinery (a doc id or a native URL).")
    target: str | None = Field(description="Local doc id it resolves to, or null if not in the library.")


class VaultLocation(_Wire):
    """Where the bytes live, for "View Source Data" and the direct route (PLAN §7, §10.2)."""

    generation_id: str
    path: str = Field(description="File (or generation directory) relative to the vault root.")
    manifest: str = Field(description="`MANIFEST.json` that covers the file, relative to the vault root.")
    entry: str | None = Field(default=None, description="Entry inside a container file, e.g. a ZIM path.")
    size: int | None = None
    sha256: str | None = Field(default=None, description="Manifest entry hash of the file.")
    blake3: str | None = Field(default=None, description="Manifest entry hash of the file.")


class OriginalFile(_Wire):
    """The stored file a collection document was refined from (a PDF, a scanned map, an archive)."""

    url: str = Field(description="`/v1/files/{doc_id}`: the bytes. Supports `Range`.")
    name: str = Field(description="File name as stored.")
    media_type: str
    inline: bool = Field(description="True if a browser shows it itself (PDF, JPEG, PNG); else it downloads.")
    preview_url: str | None = Field(
        default=None, description="A JPEG of an image or map scan (`/v1/files/{doc_id}/preview`)."
    )
    archive_url: str | None = Field(
        default=None,
        description="For a zip archive: its contents, listed without unpacking it "
        "(`/v1/files/{doc_id}/archive`).",
    )
    tiles_url: str | None = Field(
        default=None,
        description="For a map sheet: its tile pyramid, for zooming into its detail "
        "(`/v1/files/{doc_id}/tiles.json`). It answers 404 `no_tiles` when the file turns out not "
        "to be a one-page sheet.",
    )


class TilePyramid(_Wire):
    """A map sheet as tiles. Level `levels - 1` is the sheet at `width` by `height` pixels; each
    level below is half the one above, rounded up; level 0 fits one tile. Tile `x`, `y` of a level
    covers the pixels from `x * tile_size`, `y * tile_size`; the last column and row are narrower."""

    width: int = Field(description="Pixels of the largest level.")
    height: int
    tile_size: int
    levels: int = Field(description="Levels are numbered 0 to `levels - 1`.")
    dpi: float = Field(description="Pixels an inch of the sheet at the largest level.")
    url_template: str = Field(
        description="A tile's address: put the level, column and row in place of `{z}`, `{x}`, `{y}`."
    )


class ArchiveMember(_Wire):
    """One file inside a stored archive."""

    path: str = Field(description="The member's full name in the archive: what `path=` takes.")
    name: str = Field(description="The last part of `path`.")
    size: int = Field(description="Bytes when unpacked.")
    packed: int = Field(description="Bytes as stored in the archive.")
    modified: str | None = Field(
        default=None, description="`YYYY-MM-DDTHH:MM:SS` as the archive records it (no time zone)."
    )
    view: Literal["text", "metadata"] | None = Field(
        default=None,
        description="`text`: readable here (`/archive/view`); `metadata`: an XML file that is probably "
        "ISO 19115 or FGDC metadata. Null: download only.",
    )


class ArchiveFolder(_Wire):
    """A folder of a stored archive and the files directly in it."""

    path: str = Field(description='Folder path with a trailing "/"; "" is the top of the archive.')
    count: int = Field(description="Files directly in the folder.")
    bytes: int = Field(description="Their unpacked size.")
    total_count: int = Field(description="Files in the folder and every folder under it.")
    total_bytes: int
    files: list[ArchiveMember] = Field(
        default_factory=list[ArchiveMember],
        description="The files directly in it, by name; fewer than `count` when the listing is cut short.",
    )


class ArchiveListing(_Wire):
    """What a stored zip archive holds, read from its central directory (nothing is unpacked)."""

    name: str = Field(description="The archive's file name.")
    folder: str = Field(description='The folder listed (`folder=`); "" for the whole archive.')
    members: int = Field(description="Files in the listed folder and under it.")
    bytes: int = Field(description="Their unpacked size.")
    packed: int = Field(description="Their size as stored.")
    folders: list[ArchiveFolder] = Field(description="Every folder in path order, each with its files.")
    truncated: bool = Field(
        description="True when some folders or files were left out: ask for `next`, or list one folder "
        "with `folder=`."
    )
    next: str | None = Field(
        default=None,
        description="When `truncated`: pass it as `after=` (with the same `folder=`) for the next page, "
        "which starts where this one stopped.",
    )
    member_url: str = Field(description="Add `?path=<member>` to download one file, unpacked as it streams.")
    view_url: str = Field(description="Add `?path=<member>` to read a text or metadata file here.")


class MetadataField(_Wire):
    label: str = Field(description='e.g. "Citation \u203a Title"; "" when the section heading says it all.')
    value: str


class MetadataSection(_Wire):
    heading: str
    fields: list[MetadataField]
    more: int = Field(default=0, description="Fields left out (the section was too long).")


class DictionaryAttribute(_Wire):
    """One column of a table in a data dictionary (ISO 19110 or FGDC entity and attribute)."""

    name: str
    definition: str | None = None
    type: str | None = None
    unit: str | None = None
    values: list[str] = Field(
        default_factory=list[str], description='Allowed values, "label (code): definition".'
    )
    more_values: int = 0


class DictionaryEntity(_Wire):
    """One table of a data dictionary."""

    name: str
    label: str | None = Field(default=None, description="Its plain name (ISO alias, FGDC label).")
    definition: str | None = None
    attributes: list[DictionaryAttribute] = Field(default_factory=list[DictionaryAttribute])
    more_attributes: int = 0


class ArchiveMetadata(_Wire):
    """Geospatial metadata (ISO 19115, ISO 19139, ISO 19110 or FGDC CSDGM) read into sections."""

    standard: str = Field(description='e.g. "ISO 19115-3", "FGDC CSDGM".')
    title: str | None = None
    abstract: str | None = None
    sections: list[MetadataSection]
    dictionary: list[DictionaryEntity] = Field(
        default_factory=list[DictionaryEntity],
        description="The tables and columns the data holds (a feature catalogue), if the metadata has one.",
    )
    more_entities: int = 0


class ArchiveView(_Wire):
    """A text file inside a stored archive, or its metadata read into sections."""

    path: str
    name: str
    size: int
    text: str | None = Field(description="The file's text (null when `metadata` is set).")
    truncated: bool = Field(description="True when `text` is only the start of the file.")
    metadata: ArchiveMetadata | None = None


class Rendition(_Wire):
    """Where the HTML on screen comes from when another source renders this document (e.g. the
    Wikipedia dump's text shown with the Kiwix ZIM's page)."""

    source_id: str
    generation_id: str
    doc_id: str = Field(description="The page in that source, `wsp:<source_id>/<native_id>`.")


class Document(_Wire):
    doc_id: str = Field(description="Stable id `wsp:<source_id>/<native_id>` (PLAN §9.2).")
    source_id: str
    native_id: str
    title: str
    lang: str
    license: str
    text: str | None = Field(
        description="Plain text. Null for an HTML page unless asked for with `fields=text`; always set "
        "when `format` is `text`."
    )
    content_hash: str = Field(description="BLAKE3 of the normalized text: the content-version id.")
    revision: str | None = None
    timestamp: datetime | None = Field(default=None, description="Upstream time of this revision.")
    url_native: str | None = Field(default=None, description="Upstream URL. Informational; never fetched.")
    html_ref: str | None = None
    entities: list[str] = Field(default_factory=list[str], description="Wikidata QIDs.")
    links: list[DocumentLink] = Field(
        default_factory=list[DocumentLink], description="Outbound links and whether each is held locally."
    )
    address: str = Field(description="Navigator address, e.g. `wsp://rfc/9110`.")
    source_name: str
    kind: DocKind
    generation_id: str | None = Field(default=None, description="Generation that holds these bytes.")
    format: Literal["html", "text"] = Field(
        default="text", description="`html` when the original HTML is available (then `html` is set)."
    )
    html: str | None = Field(
        default=None,
        description="Original HTML with images rewritten to `/v1/assets/…` and internal links to "
        "`wsp://` addresses. Untrusted: clients must sanitize it.",
    )
    vault: VaultLocation | None = None
    has_history: bool = Field(default=False, description="True if the history has more than one version.")
    currency: str | None = Field(
        default=None,
        description="Edition status for document collections: current, superseded, historical, rescinded or "
        "withdrawn-from-index (PLAN D13). Absent for sources without editions.",
    )
    banner: str | None = Field(
        default=None,
        description="Reader warning to show above the document, e.g. 'Historical document — methods may be "
        "outdated or unsafe.' (PLAN D13). Absent when there is nothing to warn about.",
    )
    parts: DocumentParts | None = Field(
        default=None,
        description="A document read in parts (a long PDF's chapters): the whole, every part in order, "
        "and this one's place. On the whole document, its parts.",
    )
    copies: list[OtherCopy] = Field(
        default_factory=list[OtherCopy],
        description="Other copies of the same work (registry access.copies): an illustrated edition, a "
        "complete rendering of a page whose text here is partial.",
    )
    rendition: Rendition | None = Field(
        default=None,
        description="Set when `html` is another source's page for this title; `vault` then describes "
        "that page's file.",
    )
    text_layout: Literal["lines", "verse"] | None = Field(
        default=None,
        description="How the lines of `text` read (registry `text_layout`). `lines`: every line is a "
        "paragraph of its own (a drug label, an Act). `verse`: every line is a line of verse and a blank "
        "line ends a stanza. Absent: wrapped prose, where a single newline is only a line wrap.",
    )
    math: Literal["dollars"] | None = Field(
        default=None,
        description="`dollars` when the page in `html` writes TeX between dollar signs (`$…$`, `$$…$$`) "
        "beside `\\(…\\)` (registry `math`: ProofWiki, the Stacks project, the mathematical Stack "
        "Exchange sites). Absent: a dollar sign on the page is a dollar sign.",
    )
    original: OriginalFile | None = Field(
        default=None, description="The stored original file, for documents refined from one (PDFs, maps)."
    )
    section: str | None = Field(
        default=None,
        description="Id of the part of `html` this address stands for: the page is a redirect to a section "
        "of another page (served as that page). Clients scroll to it.",
    )


class DocumentVersion(_Wire):
    generation_id: str
    content_hash: str
    revision: str | None = None
    timestamp: datetime | None = None
    kind: Literal["added", "modified"] = "modified"


class HistoryPage(_Wire):
    doc_id: str
    items: list[DocumentVersion] = Field(description="Oldest first.")
    next_cursor: str | None = None


# --- Search ------------------------------------------------------------------------------------


class Hit(_Wire):
    doc_id: str
    score: float
    title: str
    snippet: str = Field(default="", description="Plain text, never HTML.")
    source_id: str = ""
    address: str
    source_name: str = ""
    kind: DocKind = DocKind.OTHER
    license: str | None = None
    as_of: datetime | None = None
    lang: str | None = None
    url_native: str | None = None
    highlights: list[tuple[int, int]] = Field(
        default_factory=list[tuple[int, int]],
        description="`[start, end)` ranges into `snippet`, in Unicode code points.",
    )


class KindFacet(_Wire):
    kind: DocKind
    count: int


class DefinitionSense(_Wire):
    part_of_speech: str
    definition: str
    example: str | None = None


class DefinitionAnswer(_Wire):
    type: Literal["definition"] = "definition"
    term: str
    pronunciation: str | None = None
    senses: list[DefinitionSense]
    doc_id: str
    license: str


class Fact(_Wire):
    label: str
    value: str
    doc_id: str | None = None


class FactAnswer(_Wire):
    type: Literal["fact"] = "fact"
    qid: str
    label: str
    description: str
    facts: list[Fact]
    doc_id: str
    license: str


class MapAnswer(_Wire):
    type: Literal["map"] = "map"
    place: str
    lat: float
    lon: float
    zoom: int
    description: str | None = None
    doc_id: str
    license: str


InstantAnswer = Annotated[DefinitionAnswer | FactAnswer | MapAnswer, Field(discriminator="type")]


class SearchScope(_Wire):
    site: str = Field(description="The site named in the query, as typed (`rfc` in `rfc 9110`).")
    sources: list[str] = Field(description="Source ids that site names.")
    fallback: bool = Field(
        default=False,
        description="True when those sources had nothing for the query and the whole library was searched.",
    )


class SearchResults(_Wire):
    query: str
    offset: int
    limit: int
    hits: list[Hit]
    next_offset: int | None = Field(default=None, description="Offset of the next page, if any.")
    kind: DocKind | None = Field(default=None, description="The `kind` filter that was applied.")
    total: int = Field(
        default=0,
        description="Results for the query (and `kind`), counted in the same ranked list the page comes "
        "from (at most 200; a lower bound if `total_is_estimate`).",
    )
    total_is_estimate: bool = False
    took_ms: float = 0.0
    timings_ms: dict[str, float] = Field(
        default_factory=dict[str, float],
        description="Diagnostics: milliseconds per stage. `oracle.*` are the ranking pipeline's own, from "
        "the run that produced the results (a cached result repeats them). Not a contract; stages may "
        "change.",
    )
    intent: QueryIntent = QueryIntent.LOOKUP
    facets: list[KindFacet] = Field(
        default_factory=list[KindFacet],
        description="Results per kind in the same ranked list, ignoring the `kind` filter: filtering by "
        "a kind shows exactly its count. Kinds with no results are left out.",
    )
    navigate_to: str | None = Field(
        default=None,
        description="Doc id when the query names one page (`rfc 9110`, `wikipedia Alan Turing`).",
    )
    instant: InstantAnswer | None = Field(
        default=None, description="Instant-answer box (definition, fact, map). Reserved: not produced yet."
    )
    did_you_mean: str | None = Field(
        default=None,
        description="A spelling correction from the library's vocabulary, offered when results are sparse "
        "or a query word is unknown.",
    )
    scope: SearchScope | None = Field(
        default=None,
        description="Set when the query named a site (`rfc 9110`): totals and facets count that scope.",
    )
    low_confidence: bool = Field(default=False, description="True when retrieval found little or nothing.")
    scope_note: str | None = Field(
        default=None,
        description="Set when a requested source is not searched itself but through another copy "
        "(e.g. the Wikipedia ZIM through the indexed dump of the same articles).",
    )


class SuggestionItem(_Wire):
    text: str = Field(
        description="What matched what was typed: the title, or an alias (a redirect, a label)."
    )
    title: str = Field(description="The document's own title.")
    doc_id: str | None = Field(description="The document it opens; null from an index that cannot say.")
    address: str | None = Field(description="Navigator address of the document; null with `doc_id`.")


class Suggestions(_Wire):
    query: str
    suggestions: list[str] = Field(description="The `text` of each of `items`.")
    items: list[SuggestionItem] = Field(default_factory=list[SuggestionItem])


# --- Change feed -------------------------------------------------------------------------------


class Change(_Wire):
    doc_id: str
    kind: Literal["added", "modified", "removed", "renamed"]
    generation_id: str
    old_hash: str | None = None
    new_hash: str | None = None
    renamed_from: str | None = None
    source_id: str = ""
    title: str | None = Field(default=None, description="Document title, if the document is known.")
    address: str = ""
    added_at: datetime | None = Field(
        default=None, description="When the edition holding this change was sealed into the library."
    )


class ChangePage(_Wire):
    items: list[Change]
    cursor: str = Field(description="Opaque. Pass as `since` to continue after these items.")


class RecentChanges(_Wire):
    items: list[Change] = Field(description="Newest first.")
    cursor: str | None = Field(
        description="Change-feed cursor these items are current to: follow `/v1/changes/stream?since=` "
        "from here for live updates. Null if the feed is empty."
    )


# --- Navigator: portal, directory, random --------------------------------------------------------


class DocRef(_Wire):
    doc_id: str
    source_id: str
    title: str
    address: str


class FeaturedDoc(_Wire):
    doc_id: str
    title: str
    address: str
    blurb: str


class OnThisDay(_Wire):
    year: int
    text: str
    doc_id: str | None = None


class DidYouKnow(_Wire):
    text: str
    doc_id: str | None = None


class Portal(_Wire):
    """Start page content (`wsp://home`, PLAN §10.2)."""

    date: date
    featured: FeaturedDoc | None = Field(description="Deterministic for the day.")
    on_this_day: list[OnThisDay] = Field(default_factory=list[OnThisDay])
    did_you_know: list[DidYouKnow] = Field(default_factory=list[DidYouKnow])
    newest: list[Change] = Field(description="Newest changes first.")
    random: DocRef | None = Field(description="A random page to try.")
    random_sources: list[str] = Field(description="Sources that have pages to pick at random.")
    sites: list[SourceInfo]


class DirectoryCrumb(_Wire):
    path: str
    name: str


class DirectoryCategory(_Wire):
    path: str = Field(description="Pass as `path` to open it.")
    name: str
    count: int
    crosslink: bool = Field(default=False, description="Listed under another category too (`@`).")


class DirectoryEntry(_Wire):
    title: str
    address: str
    source_id: str
    doc_id: str | None = Field(default=None, description="Null when the entry is a whole site.")
    description: str | None = None


class DirectoryPage(_Wire):
    path: str = Field(description="Slash-separated slugs; `''` is Top.")
    name: str
    trail: list[DirectoryCrumb] = Field(description="Ancestors and this node, Top excluded.")
    children: list[DirectoryCategory]
    entries: list[DirectoryEntry]
    total: int | None = Field(
        default=None,
        description="Documents in this category when `entries` lists only the best known of them "
        "(the catalog keeps a bounded list per category); null when `entries` is complete.",
    )


# --- System Monitor ----------------------------------------------------------------------------


class SourceFreshness(_Wire):
    source_id: str
    name: str
    status: str
    cadence: str | None = None
    current_generation: str | None = None
    sealed_at: datetime | None = None
    age_seconds: float | None = None
    stale: bool = Field(description="True if older than the cadence, or active with nothing promoted.")
    health: SourceHealth = SourceHealth.OFFLINE


class LedgerEntry(_Wire):
    seq: int
    at: datetime
    kind: str
    subject: str
    data: dict[str, JsonValue]
    hash: str


class SourceSlo(_Wire):
    """Freshness against the source's SLO (PLAN §6.6)."""

    source_id: str
    slo_class: Literal["wikimedia", "zim", "scholarly", "law", "default"]
    target_days: float = Field(description="Allowed lag behind upstream.")
    lag_days: float | None = Field(
        default=None, description="How long upstream has had a newer release than ours; 0 if current."
    )
    within_slo: bool | None = Field(default=None, description="Null when upstream was never observed.")
    upstream_newest: str | None = Field(default=None, description="Newest version upstream offered.")
    paused: bool = False
    pause_reasons: list[str] = Field(default_factory=list[str])


class ScrubStatus(_Wire):
    files_known: int
    verified_in_cycle: int
    failing: int
    fraction: float = Field(description="Share of known files verified within the scrub cycle.")
    cycle_days: int
    oldest_check: datetime | None = None


class ParityStatus(_Wire):
    scope: str = Field(description="`all` or `irreplaceable` (vault.parity_scope).")
    available: bool = Field(description="False when par2 is not installed or parity is off.")
    generations: int
    covered: int
    bytes_total: int
    bytes_covered: int
    fraction: float
    states: dict[str, int] = Field(description="Generations per parity state (none, partial, sidecar, ...).")
    last_run: dict[str, JsonValue] | None = None


class DiskUsage(_Wire):
    name: Literal["vault", "index", "state"]
    total_bytes: int
    free_bytes: int
    used_bytes: int


class DomainBudget(_Wire):
    domain: str
    used_bytes: int
    budget_bytes: int | None = None


class DownloadLane(_Wire):
    """A bulk download lane (aria2 session) from the bootstrap downloads."""

    name: str
    state: Literal["active", "idle", "finished", "unknown"]
    last_activity: datetime | None = None
    completed: int = Field(default=0, description="Files reported complete in the lane's log.")
    last_completed: str | None = Field(default=None, description="File name of the newest completion.")
    progress: str | None = Field(default=None, description="Latest progress line, if the lane is running.")


class QueueDepth(_Wire):
    kind: str
    status: Literal["pending", "running"]
    count: int


class AlertInfo(_Wire):
    key: str
    severity: str
    message: str
    raised_at: datetime


class BotRun(_Wire):
    name: str
    at: datetime | None = None
    ok: bool | None = None
    candidates: int = 0
    error: str | None = None


class ProposalInfo(_Wire):
    id: int
    key: str
    title: str
    status: Literal["open", "applied", "accepted", "rejected"]
    decision: Literal["auto-promote", "review", "reject"]
    score: float | None = None
    kind: str
    found_by: str
    created_at: datetime | None = None
    decided_at: datetime | None = None
    body: str = Field(default="", description="Markdown: score breakdown and checks.")


class ProposalPage(_Wire):
    items: list[ProposalInfo] = Field(description="Newest first.")


class ProposalSummary(_Wire):
    open: int = 0
    applied: int = 0
    accepted: int = 0
    rejected: int = 0
    latest: list[ProposalInfo] = Field(default_factory=list[ProposalInfo], description="Newest open ones.")


class SourceIntegrity(_Wire):
    source_id: str
    channel: str = Field(
        description="Weakest checksum-channel status of the last checked release: `independent`,"
        " `same-origin`, `unavailable`, `mismatch` or `never checked` (ADR-0009)."
    )
    version: str | None = None
    verdict: str | None = Field(
        default=None, description="Strongest integrity action: info, alert, hold, quarantine."
    )
    checked_at: datetime | None = None


class HeldRelease(_Wire):
    source_id: str
    version: str
    state: str
    reason: str | None = None


class IntegrityStatus(_Wire):
    """Source integrity (ADR-0009): provenance, verification channels, holds and origin drift."""

    provenance_generations: int = Field(description="Sealed generations checked for PROVENANCE.json.")
    provenance_covered: int
    provenance_fraction: float
    provenance_invalid: list[str] = Field(
        description="Generations whose PROVENANCE.json fails its signature."
    )
    channels: list[SourceIntegrity]
    held: list[HeldRelease] = Field(description="Releases held for `wsp approve` / `wsp reject`.")
    quarantined: list[HeldRelease] = Field(description="Releases quarantined as possibly compromised.")
    drift_alerts: list[AlertInfo] = Field(description="Open origin-drift and integrity alerts.")
    pinned_hosts: int = 0


class AutonomyStatus(_Wire):
    """The plan's phase-5 exit (PLAN §14): 30 days unattended, every SLO met, no manual repairs."""

    goal_days: int = 30
    days: float = Field(description="Days since the streak began (0 while a critical alert is open).")
    since: datetime | None = Field(default=None, description="When the streak began.")
    reset_by: str = Field(description="What began it: the newest critical alert or owner intervention.")
    critical_open: int = Field(description="Critical alerts open now (the streak cannot grow).")
    slo_failing: int = Field(description="Sources behind their freshness SLO now.")


class TrawlProblem(_Wire):
    at: datetime
    address: str
    source_id: str
    problem: str = Field(description="The first problem found on the page.")


class TrawlerStatus(_Wire):
    """What the trawler (navigator/scripts/trawl.mjs) found opening pages nobody had opened yet."""

    pages: int = Field(description="Pages checked so far.")
    failed: int = Field(description="Pages with at least one problem, in all.")
    failed_last_week: int
    with_defects: int = Field(
        default=0, description="Pages that work but have a missing image or a link into nothing."
    )
    sources_checked: int
    catalog_without_link: int = Field(description="Catalog cards that do not link their book directly.")
    updated: datetime | None = None
    recent: list[TrawlProblem] = Field(description="The latest problems, newest first (at most 20).")


class OpsStatus(_Wire):
    """Operations data for the System Monitor (PLAN §12.6); every part tolerates missing state."""

    slo: list[SourceSlo]
    scrub: ScrubStatus | None = None
    parity: ParityStatus | None = None
    disk: list[DiskUsage]
    budgets: list[DomainBudget]
    lanes: list[DownloadLane]
    queue: list[QueueDepth]
    alerts: list[AlertInfo]
    bots: list[BotRun]
    proposals: ProposalSummary
    orchestrator_state: bool = Field(description="False until the orchestrator has created its state DB.")
    integrity: IntegrityStatus | None = Field(default=None, description="Source integrity (ADR-0009).")
    trawler: TrawlerStatus | None = Field(default=None, description="Null until the trawler has run.")
    autonomy: AutonomyStatus | None = Field(default=None, description="Null without orchestrator data.")


class SystemStatus(_Wire):
    generated_at: datetime
    freshness: list[SourceFreshness]
    degraded: list[GenerationInfo]
    ledger_tail: list[LedgerEntry] = Field(description="Most recent events, oldest first.")
    ledger_ok: bool | None = Field(
        description="Result of replaying the ledger hash chain; null until the first replay has finished."
    )
    api_version: str = API_VERSION
    uptime_seconds: float = 0.0
    ops: OpsStatus | None = Field(default=None, description="Null without orchestrator data.")


# --- Gaps --------------------------------------------------------------------------------------


class GapReport(_Wire):
    href: str = Field(min_length=1, max_length=2048, description="The link that is not in the library.")
    from_doc_id: str | None = Field(default=None, max_length=2048, description="Page the link was on.")


class LinkCheck(_Wire):
    addresses: list[str] = Field(
        max_length=500, description="`wsp://` addresses a page links to (at most 500 at a time)."
    )


class LinkCheckResult(_Wire):
    missing: list[str] = Field(
        description="Those of them the library holds no page for, in the order asked. An address it "
        "could not answer for just now (a busy archive) is not listed."
    )
    unchecked: list[str] = Field(
        default_factory=list[str],
        description="Those it had no time for (the answer comes within five seconds): ask again.",
    )


class OutsideCopy(_Wire):
    url: str = Field(description="The outside URL asked about.")
    address: str = Field(description="The library's copy of it, e.g. `wsp://wikipedia-en-zim/Alan_Turing`.")
    source_id: str


# --- Addresses ---------------------------------------------------------------------------------


class Resolution(_Wire):
    address: str = Field(description="Canonical form, e.g. `wsp://rfc/9110`.")
    kind: Literal[
        "home", "search", "directory", "system", "whatsnew", "random", "client", "source", "document"
    ] = Field(description="`client`: a page drawn entirely by the Navigator (history, hotlist, …).")
    href: str | None = Field(description="API resource to fetch; null for pages rendered client-side.")


# --- Machine translation (ADR-0013) -------------------------------------------------------------


class TranslationStatus(_Wire):
    """Whether translation into English can be asked for, and of which languages."""

    available: bool
    reason: str | None = None  # why not (switched off, model not installed)
    model: str | None = None  # the model every translation names in its banner
    state: str = "stopped"  # stopped | starting | ready: the on-demand server
    error: str | None = None  # the server's last failure
    languages: list[str] = Field(default_factory=list)


class TranslateRequest(_Wire):
    """Segments of one document, in its language: block texts, with ``<xN>…</xN>`` and ``⟦N⟧``
    placeholders standing for links, formatting and pictures."""

    lang: str = Field(min_length=2, max_length=8)
    segments: list[str] = Field(min_length=1, max_length=32)


class TranslatedSegment(_Wire):
    text: str | None = None  # English, or None when it failed a check (show the original)
    ok: bool
    reason: str | None = None  # why it is not shown translated
    cached: bool = False


class TranslateResponse(_Wire):
    model: str
    prompt_version: str
    segments: list[TranslatedSegment]
