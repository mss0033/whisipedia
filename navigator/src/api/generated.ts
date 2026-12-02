/**
 * Whisipedia API v1.4.0: types generated from docs/api/openapi.json
 * by scripts/gen-api.mjs. Do not edit; run `npm run gen:api`.
 */

export const API_VERSION = '1.4.0';

/** Marks a `text/event-stream` response; `T` is the JSON in each `data:` line. */
export type EventStream<T> = { readonly __events: T };

export interface AlertInfo {
  key: string;
  severity: string;
  message: string;
  raised_at: string;
}

/** A folder of a stored archive and the files directly in it. */
export interface ArchiveFolder {
  /** Folder path with a trailing "/"; "" is the top of the archive. */
  path: string;
  /** Files directly in the folder. */
  count: number;
  /** Their unpacked size. */
  bytes: number;
  /** Files in the folder and every folder under it. */
  total_count: number;
  total_bytes: number;
  /** The files directly in it, by name; fewer than `count` when the listing is cut short. */
  files: Array<ArchiveMember>;
}

/** What a stored zip archive holds, read from its central directory (nothing is unpacked). */
export interface ArchiveListing {
  /** The archive's file name. */
  name: string;
  /** The folder listed (`folder=`); "" for the whole archive. */
  folder: string;
  /** Files in the listed folder and under it. */
  members: number;
  /** Their unpacked size. */
  bytes: number;
  /** Their size as stored. */
  packed: number;
  /** Every folder in path order, each with its files. */
  folders: Array<ArchiveFolder>;
  /** True when some folders or files were left out: ask for `next`, or list one folder with `folder=`. */
  truncated: boolean;
  /** When `truncated`: pass it as `after=` (with the same `folder=`) for the next page, which starts where this one stopped. */
  next: string | null;
  /** Add `?path=<member>` to download one file, unpacked as it streams. */
  member_url: string;
  /** Add `?path=<member>` to read a text or metadata file here. */
  view_url: string;
}

/** One file inside a stored archive. */
export interface ArchiveMember {
  /** The member's full name in the archive: what `path=` takes. */
  path: string;
  /** The last part of `path`. */
  name: string;
  /** Bytes when unpacked. */
  size: number;
  /** Bytes as stored in the archive. */
  packed: number;
  /** `YYYY-MM-DDTHH:MM:SS` as the archive records it (no time zone). */
  modified: string | null;
  /** `text`: readable here (`/archive/view`); `metadata`: an XML file that is probably ISO 19115 or FGDC metadata. Null: download only. */
  view: 'text' | 'metadata' | null;
}

/** Geospatial metadata (ISO 19115, ISO 19139, ISO 19110 or FGDC CSDGM) read into sections. */
export interface ArchiveMetadata {
  /** e.g. "ISO 19115-3", "FGDC CSDGM". */
  standard: string;
  title: string | null;
  abstract: string | null;
  sections: Array<MetadataSection>;
  /** The tables and columns the data holds (a feature catalogue), if the metadata has one. */
  dictionary: Array<DictionaryEntity>;
  more_entities: number;
}

/** A text file inside a stored archive, or its metadata read into sections. */
export interface ArchiveView {
  path: string;
  name: string;
  size: number;
  /** The file's text (null when `metadata` is set). */
  text: string | null;
  /** True when `text` is only the start of the file. */
  truncated: boolean;
  metadata: ArchiveMetadata | null;
}

/** The plan's phase-5 exit (PLAN §14): 30 days unattended, every SLO met, no manual repairs. */
export interface AutonomyStatus {
  goal_days: number;
  /** Days since the streak began (0 while a critical alert is open). */
  days: number;
  /** When the streak began. */
  since: string | null;
  /** What began it: the newest critical alert or owner intervention. */
  reset_by: string;
  /** Critical alerts open now (the streak cannot grow). */
  critical_open: number;
  /** Sources behind their freshness SLO now. */
  slo_failing: number;
}

/** How a piece of data is available: the same three kinds everywhere (``docs/components/weather.md``). */
export interface Availability {
  kind: 'offline' | 'kept' | 'live';
  label: string;
  /** What the data describes up to (a run time, a last day). */
  as_of?: string | null;
  /** When the library last copied it (kept data). */
  fetched_at?: string | null;
  /** Newer data should exist than this kept copy. */
  stale?: boolean;
  note?: string;
}

export interface BotRun {
  name: string;
  at: string | null;
  ok: boolean | null;
  candidates: number;
  error: string | null;
}

export interface Change {
  doc_id: string;
  kind: 'added' | 'modified' | 'removed' | 'renamed';
  generation_id: string;
  old_hash: string | null;
  new_hash: string | null;
  renamed_from: string | null;
  source_id: string;
  /** Document title, if the document is known. */
  title: string | null;
  address: string;
  /** When the edition holding this change was sealed into the library. */
  added_at: string | null;
}

export interface ChangePage {
  items: Array<Change>;
  /** Opaque. Pass as `since` to continue after these items. */
  cursor: string;
}

export interface Connection {
  /** None: never tried. */
  online?: boolean | null;
  last_ok?: string | null;
  last_error?: string | null;
  last_error_at?: string | null;
}

export interface DefinitionAnswer {
  type: 'definition';
  term: string;
  pronunciation: string | null;
  senses: Array<DefinitionSense>;
  doc_id: string;
  license: string;
}

export interface DefinitionSense {
  part_of_speech: string;
  definition: string;
  example: string | null;
}

/** One column of a table in a data dictionary (ISO 19110 or FGDC entity and attribute). */
export interface DictionaryAttribute {
  name: string;
  definition: string | null;
  type: string | null;
  unit: string | null;
  /** Allowed values, "label (code): definition". */
  values: Array<string>;
  more_values: number;
}

/** One table of a data dictionary. */
export interface DictionaryEntity {
  name: string;
  /** Its plain name (ISO alias, FGDC label). */
  label: string | null;
  definition: string | null;
  attributes: Array<DictionaryAttribute>;
  more_attributes: number;
}

export interface DidYouKnow {
  text: string;
  doc_id: string | null;
}

export interface DirectoryCategory {
  /** Pass as `path` to open it. */
  path: string;
  name: string;
  count: number;
  /** Listed under another category too (`@`). */
  crosslink: boolean;
}

export interface DirectoryCrumb {
  path: string;
  name: string;
}

export interface DirectoryEntry {
  title: string;
  address: string;
  source_id: string;
  /** Null when the entry is a whole site. */
  doc_id: string | null;
  description: string | null;
}

export interface DirectoryPage {
  /** Slash-separated slugs; `''` is Top. */
  path: string;
  name: string;
  /** Ancestors and this node, Top excluded. */
  trail: Array<DirectoryCrumb>;
  children: Array<DirectoryCategory>;
  entries: Array<DirectoryEntry>;
  /** Documents in this category when `entries` lists only the best known of them (the catalog keeps a bounded list per category); null when `entries` is complete. */
  total: number | null;
}

export interface DiskUsage {
  name: 'vault' | 'index' | 'state';
  total_bytes: number;
  free_bytes: number;
  used_bytes: number;
}

/** What kind of site a source is: drives result filters, badges and the start page (PLAN §10.3). */
export type DocKind = 'encyclopedia' | 'books' | 'papers' | 'law' | 'maps' | 'qa' | 'dictionary' | 'data' | 'medicine' | 'news' | 'video' | 'audio' | 'other';

export interface DocRef {
  doc_id: string;
  source_id: string;
  title: string;
  address: string;
}

export interface Document {
  /** Stable id `wsp:<source_id>/<native_id>` (PLAN §9.2). */
  doc_id: string;
  source_id: string;
  native_id: string;
  title: string;
  lang: string;
  license: string;
  /** Plain text. Null for an HTML page unless asked for with `fields=text`; always set when `format` is `text`. */
  text: string | null;
  /** BLAKE3 of the normalized text: the content-version id. */
  content_hash: string;
  revision: string | null;
  /** Upstream time of this revision. */
  timestamp: string | null;
  /** Upstream URL. Informational; never fetched. */
  url_native: string | null;
  html_ref: string | null;
  /** Wikidata QIDs. */
  entities: Array<string>;
  /** Outbound links and whether each is held locally. */
  links: Array<DocumentLink>;
  /** Navigator address, e.g. `wsp://rfc/9110`. */
  address: string;
  source_name: string;
  kind: DocKind;
  /** Generation that holds these bytes. */
  generation_id: string | null;
  /** `html` when the original HTML is available (then `html` is set). */
  format: 'html' | 'text';
  /** Original HTML with images rewritten to `/v1/assets/…` and internal links to `wsp://` addresses. Untrusted: clients must sanitize it. */
  html: string | null;
  vault: VaultLocation | null;
  /** True if the history has more than one version. */
  has_history: boolean;
  /** Edition status for document collections: current, superseded, historical, rescinded or withdrawn-from-index (PLAN D13). Absent for sources without editions. */
  currency: string | null;
  /** Reader warning to show above the document, e.g. 'Historical document — methods may be outdated or unsafe.' (PLAN D13). Absent when there is nothing to warn about. */
  banner: string | null;
  /** A document read in parts (a long PDF's chapters): the whole, every part in order, and this one's place. On the whole document, its parts. */
  parts: DocumentParts | null;
  /** Other copies of the same work (registry access.copies): an illustrated edition, a complete rendering of a page whose text here is partial. */
  copies: Array<OtherCopy>;
  /** Set when `html` is another source's page for this title; `vault` then describes that page's file. */
  rendition: Rendition | null;
  /** How the lines of `text` read (registry `text_layout`). `lines`: every line is a paragraph of its own (a drug label, an Act). `verse`: every line is a line of verse and a blank line ends a stanza. Absent: wrapped prose, where a single newline is only a line wrap. */
  text_layout: 'lines' | 'verse' | null;
  /** `dollars` when the page in `html` writes TeX between dollar signs (`$…$`, `$$…$$`) beside `\(…\)` (registry `math`: ProofWiki, the Stacks project, the mathematical Stack Exchange sites). Absent: a dollar sign on the page is a dollar sign. */
  math: 'dollars' | null;
  /** The stored original file, for documents refined from one (PDFs, maps). */
  original: OriginalFile | null;
  /** Id of the part of `html` this address stands for: the page is a redirect to a section of another page (served as that page). Clients scroll to it. */
  section: string | null;
}

export interface DocumentLink {
  /** The link as recorded by the Refinery (a doc id or a native URL). */
  href: string;
  /** Local doc id it resolves to, or null if not in the library. */
  target: string | null;
}

/** Where a part sits in the whole: the whole document, its parts in order, and this one's place. */
export interface DocumentParts {
  whole: PartRef;
  parts: Array<PartRef>;
  /** This document's place in `parts`; null when it is the whole. */
  index: number | null;
}

export interface DocumentVersion {
  generation_id: string;
  content_hash: string;
  revision: string | null;
  timestamp: string | null;
  kind: 'added' | 'modified';
}

export interface DomainBudget {
  domain: string;
  used_bytes: number;
  budget_bytes: number | null;
}

/** A bulk download lane (aria2 session) from the bootstrap downloads. */
export interface DownloadLane {
  name: string;
  state: 'active' | 'idle' | 'finished' | 'unknown';
  last_activity: string | null;
  /** Files reported complete in the lane's log. */
  completed: number;
  /** File name of the newest completion. */
  last_completed: string | null;
  /** Latest progress line, if the lane is running. */
  progress: string | null;
}

export interface ErrorBody {
  /** Stable machine-readable error code, e.g. `document_not_found`. */
  code: string;
  /** Human-readable explanation. Not stable; do not parse. */
  message: string;
}

/** Every non-2xx response has this shape. */
export interface ErrorResponse {
  error: ErrorBody;
}

export interface Fact {
  label: string;
  value: string;
  doc_id: string | null;
}

export interface FactAnswer {
  type: 'fact';
  qid: string;
  label: string;
  description: string;
  facts: Array<Fact>;
  doc_id: string;
  license: string;
}

export interface FeaturedDoc {
  doc_id: string;
  title: string;
  address: string;
  blurb: string;
}

export interface FeedState {
  last_attempt?: string | null;
  last_ok?: string | null;
  last_error?: string | null;
  last_error_at?: string | null;
}

export interface ForecastModel {
  id: string;
  name: string;
  attribution: string;
  /** The newest run held, YYYYMMDDHH (UTC). */
  run?: string | null;
  run_time?: string | null;
  steps?: Array<number>;
  variables?: Array<string>;
  availability: Availability;
  feed: FeedState;
}

export interface GapReport {
  /** The link that is not in the library. */
  href: string;
  /** Page the link was on. */
  from_doc_id?: string | null;
}

export interface GenerationInfo {
  source_id: string;
  /** Snapshot handle, e.g. `2026-10-01`. Immutable once sealed. */
  generation_id: string;
  status: 'staging' | 'sealed' | 'degraded' | 'pruned';
  sealed_at: string | null;
  artifact_count: number;
  total_bytes: number;
  /** True if this is the promoted generation. */
  current: boolean;
}

export interface GenerationPage {
  items: Array<GenerationInfo>;
  next_cursor: string | null;
}

export interface Health {
  status: 'ok';
  api_version: string;
  /** Number of sources in the registry. */
  sources: number;
  /** Whether the library's storage answers. While it is unreachable the API stays up and answers 503 `storage_unavailable` (with Retry-After) for what it cannot read. */
  storage: 'ok' | 'unreachable';
}

export interface HeldRelease {
  source_id: string;
  version: string;
  state: string;
  reason: string | null;
}

export interface HistoryPage {
  doc_id: string;
  /** Oldest first. */
  items: Array<DocumentVersion>;
  next_cursor: string | null;
}

export interface Hit {
  doc_id: string;
  score: number;
  title: string;
  /** Plain text, never HTML. */
  snippet: string;
  source_id: string;
  address: string;
  source_name: string;
  kind: DocKind;
  license: string | null;
  as_of: string | null;
  lang: string | null;
  url_native: string | null;
  /** `[start, end)` ranges into `snippet`, in Unicode code points. */
  highlights: Array<[number, number]>;
}

/** Source integrity (ADR-0009): provenance, verification channels, holds and origin drift. */
export interface IntegrityStatus {
  /** Sealed generations checked for PROVENANCE.json. */
  provenance_generations: number;
  provenance_covered: number;
  provenance_fraction: number;
  /** Generations whose PROVENANCE.json fails its signature. */
  provenance_invalid: Array<string>;
  channels: Array<SourceIntegrity>;
  /** Releases held for `wsp approve` / `wsp reject`. */
  held: Array<HeldRelease>;
  /** Releases quarantined as possibly compromised. */
  quarantined: Array<HeldRelease>;
  /** Open origin-drift and integrity alerts. */
  drift_alerts: Array<AlertInfo>;
  pinned_hosts: number;
}

export type JsonValue = unknown;

export interface KindFacet {
  kind: DocKind;
  count: number;
}

export interface LedgerEntry {
  seq: number;
  at: string;
  kind: string;
  subject: string;
  data: Record<string, JsonValue>;
  hash: string;
}

export interface LinkCheck {
  /** `wsp://` addresses a page links to (at most 500 at a time). */
  addresses: Array<string>;
}

export interface LinkCheckResult {
  /** Those of them the library holds no page for, in the order asked. An address it could not answer for just now (a busy archive) is not listed. */
  missing: Array<string>;
  /** Those it had no time for (the answer comes within five seconds): ask again. */
  unchecked: Array<string>;
}

export interface MapAnswer {
  type: 'map';
  place: string;
  lat: number;
  lon: number;
  zoom: number;
  description: string | null;
  doc_id: string;
  license: string;
}

export interface MetadataField {
  /** e.g. "Citation › Title"; "" when the section heading says it all. */
  label: string;
  value: string;
}

export interface MetadataSection {
  heading: string;
  fields: Array<MetadataField>;
  /** Fields left out (the section was too long). */
  more: number;
}

export interface OnThisDay {
  year: number;
  text: string;
  doc_id: string | null;
}

/** Operations data for the System Monitor (PLAN §12.6); every part tolerates missing state. */
export interface OpsStatus {
  slo: Array<SourceSlo>;
  scrub: ScrubStatus | null;
  parity: ParityStatus | null;
  disk: Array<DiskUsage>;
  budgets: Array<DomainBudget>;
  lanes: Array<DownloadLane>;
  queue: Array<QueueDepth>;
  alerts: Array<AlertInfo>;
  bots: Array<BotRun>;
  proposals: ProposalSummary;
  /** False until the orchestrator has created its state DB. */
  orchestrator_state: boolean;
  /** Source integrity (ADR-0009). */
  integrity: IntegrityStatus | null;
  /** Null until the trawler has run. */
  trawler: TrawlerStatus | null;
  /** Null without orchestrator data. */
  autonomy: AutonomyStatus | null;
}

/** The stored file a collection document was refined from (a PDF, a scanned map, an archive). */
export interface OriginalFile {
  /** `/v1/files/{doc_id}`: the bytes. Supports `Range`. */
  url: string;
  /** File name as stored. */
  name: string;
  media_type: string;
  /** True if a browser shows it itself (PDF, JPEG, PNG); else it downloads. */
  inline: boolean;
  /** A JPEG of an image or map scan (`/v1/files/{doc_id}/preview`). */
  preview_url: string | null;
  /** For a zip archive: its contents, listed without unpacking it (`/v1/files/{doc_id}/archive`). */
  archive_url: string | null;
  /** For a map sheet: its tile pyramid, for zooming into its detail (`/v1/files/{doc_id}/tiles.json`). It answers 404 `no_tiles` when the file turns out not to be a one-page sheet. */
  tiles_url: string | null;
}

/** Another copy of the same work in the library, and why a reader might prefer it. */
export interface OtherCopy {
  doc_id: string;
  source_id: string;
  address: string;
  /** e.g. "the illustrated edition", "the complete text as rendered by Wikisource". */
  why: string;
}

export interface OutsideCopy {
  /** The outside URL asked about. */
  url: string;
  /** The library's copy of it, e.g. `wsp://wikipedia-en-zim/Alan_Turing`. */
  address: string;
  source_id: string;
}

export interface ParityStatus {
  /** `all` or `irreplaceable` (vault.parity_scope). */
  scope: string;
  /** False when par2 is not installed or parity is off. */
  available: boolean;
  generations: number;
  covered: number;
  bytes_total: number;
  bytes_covered: number;
  fraction: number;
  /** Generations per parity state (none, partial, sidecar, ...). */
  states: Record<string, number>;
  last_run: Record<string, JsonValue> | null;
}

/** One part of a document read in parts (a long PDF's chapter), or the whole of it. */
export interface PartRef {
  doc_id: string;
  address: string;
  title: string;
  /** The page of the original it starts on. */
  first_page: number | null;
}

export interface PastInfo {
  years: Array<number>;
  first_day: string | null;
  last_day: string | null;
  variables: Array<string>;
  attribution: string;
  availability: Availability;
}

export interface PastSeries {
  lat: number;
  lon: number;
  grid_lat: number;
  grid_lon: number;
  days: Array<string>;
  values: Record<string, Array<number | null>>;
  /** The 1991-2020 mean of each day of the year, when those years are held. */
  normals?: Record<string, Array<number | null>>;
  normal_years?: Array<number>;
  availability: Availability;
}

export interface PlaceHit {
  name: string;
  /** `place=city`, `natural=peak`, ... */
  kind: string;
  lat: number;
  lon: number;
  population: number | null;
  wikidata: string | null;
  /** OpenStreetMap's `wikipedia` tag, "en:Interlaken". */
  wikipedia: string | null;
  /** `node/123` */
  osm: string;
  /** From the point asked about (nearby only). */
  distance_m: number | null;
}

export interface Places {
  places: Array<PlaceHit>;
}

export interface PointForecast {
  lat: number;
  lon: number;
  grid_lat: number;
  grid_lon: number;
  models: Array<PointModel>;
  availability: Availability;
}

export interface PointModel {
  model: string;
  run: string;
  times: Array<string>;
  values: Record<string, Array<number | null>>;
}

/** Start page content (`wsp://home`, PLAN §10.2). */
export interface Portal {
  date: string;
  /** Deterministic for the day. */
  featured: FeaturedDoc | null;
  on_this_day: Array<OnThisDay>;
  did_you_know: Array<DidYouKnow>;
  /** Newest changes first. */
  newest: Array<Change>;
  /** A random page to try. */
  random: DocRef | null;
  /** Sources that have pages to pick at random. */
  random_sources: Array<string>;
  sites: Array<SourceInfo>;
}

export interface ProposalInfo {
  id: number;
  key: string;
  title: string;
  status: 'open' | 'applied' | 'accepted' | 'rejected';
  decision: 'auto-promote' | 'review' | 'reject';
  score: number | null;
  kind: string;
  found_by: string;
  created_at: string | null;
  decided_at: string | null;
  /** Markdown: score breakdown and checks. */
  body: string;
}

export interface ProposalPage {
  /** Newest first. */
  items: Array<ProposalInfo>;
}

export interface ProposalSummary {
  open: number;
  applied: number;
  accepted: number;
  rejected: number;
  /** Newest open ones. */
  latest: Array<ProposalInfo>;
}

/** Router intents (PLAN §9.3). */
export type QueryIntent = 'lookup' | 'define' | 'how-to' | 'navigate' | 'locate' | 'compare' | 'ask';

export interface QueueDepth {
  kind: string;
  status: 'pending' | 'running';
  count: number;
}

export interface RecentChanges {
  /** Newest first. */
  items: Array<Change>;
  /** Change-feed cursor these items are current to: follow `/v1/changes/stream?since=` from here for live updates. Null if the feed is empty. */
  cursor: string | null;
}

export interface Refresh {
  started: boolean;
  message: string;
  availability: Availability;
}

/**
 * Where the HTML on screen comes from when another source renders this document (e.g. the
 * Wikipedia dump's text shown with the Kiwix ZIM's page).
 */
export interface Rendition {
  source_id: string;
  generation_id: string;
  /** The page in that source, `wsp:<source_id>/<native_id>`. */
  doc_id: string;
}

export interface Resolution {
  /** Canonical form, e.g. `wsp://rfc/9110`. */
  address: string;
  /** `client`: a page drawn entirely by the Navigator (history, hotlist, …). */
  kind: 'home' | 'search' | 'directory' | 'system' | 'whatsnew' | 'random' | 'client' | 'source' | 'document';
  /** API resource to fetch; null for pages rendered client-side. */
  href: string | null;
}

export interface ScrubStatus {
  files_known: number;
  verified_in_cycle: number;
  failing: number;
  /** Share of known files verified within the scrub cycle. */
  fraction: number;
  cycle_days: number;
  oldest_check: string | null;
}

export interface SearchResults {
  query: string;
  offset: number;
  limit: number;
  hits: Array<Hit>;
  /** Offset of the next page, if any. */
  next_offset: number | null;
  /** The `kind` filter that was applied. */
  kind: DocKind | null;
  /** Results for the query (and `kind`), counted in the same ranked list the page comes from (at most 200; a lower bound if `total_is_estimate`). */
  total: number;
  total_is_estimate: boolean;
  took_ms: number;
  /** Diagnostics: milliseconds per stage. `oracle.*` are the ranking pipeline's own, from the run that produced the results (a cached result repeats them). Not a contract; stages may change. */
  timings_ms: Record<string, number>;
  intent: QueryIntent;
  /** Results per kind in the same ranked list, ignoring the `kind` filter: filtering by a kind shows exactly its count. Kinds with no results are left out. */
  facets: Array<KindFacet>;
  /** Doc id when the query names one page (`rfc 9110`, `wikipedia Alan Turing`). */
  navigate_to: string | null;
  /** Instant-answer box (definition, fact, map). Reserved: not produced yet. */
  instant: DefinitionAnswer | FactAnswer | MapAnswer | null;
  /** A spelling correction from the library's vocabulary, offered when results are sparse or a query word is unknown. */
  did_you_mean: string | null;
  /** Set when the query named a site (`rfc 9110`): totals and facets count that scope. */
  scope: SearchScope | null;
  /** True when retrieval found little or nothing. */
  low_confidence: boolean;
  /** Set when a requested source is not searched itself but through another copy (e.g. the Wikipedia ZIM through the indexed dump of the same articles). */
  scope_note: string | null;
}

export interface SearchScope {
  /** The site named in the query, as typed (`rfc` in `rfc 9110`). */
  site: string;
  /** Source ids that site names. */
  sources: Array<string>;
  /** True when those sources had nothing for the query and the whole library was searched. */
  fallback: boolean;
}

export interface SourceFreshness {
  source_id: string;
  name: string;
  status: string;
  cadence: string | null;
  current_generation: string | null;
  sealed_at: string | null;
  age_seconds: number | null;
  /** True if older than the cadence, or active with nothing promoted. */
  stale: boolean;
  health: SourceHealth;
}

/** Status lamp: ``offline`` = nothing promoted, ``degraded`` = current generation failed scrub. */
export type SourceHealth = 'ok' | 'stale' | 'degraded' | 'offline';

export interface SourceInfo {
  id: string;
  name: string;
  tier: 'T1' | 'T2' | 'T3' | 'X';
  /** Registry lifecycle status. See `health` for the status lamp. */
  status: 'candidate' | 'active' | 'paused' | 'retired' | 'excluded';
  license: string;
  legal_basis: string;
  domain: Array<string>;
  adapter: string | null;
  /** ISO 8601 duration, e.g. `P1M`. */
  cadence: string | null;
  strategy: string | null;
  irreplaceable: boolean;
  /** Navigator address of the source's site, e.g. `wsp://rfc`. */
  address: string;
  current_generation: string | null;
  publisher: string | null;
  description: string | null;
  /** Derived from the first registry domain. */
  kind: DocKind;
  health: SourceHealth;
  /** Live documents; null if unknown. */
  doc_count: number | null;
  /** Size of the current generation. */
  bytes: number | null;
  /** When the current generation was sealed. */
  as_of: string | null;
  /** Landing document of the site, if any. */
  home_doc_id: string | null;
  /** The site has something to read (held, with documents or served from ZIM archives); planned sources and raw data are not linked as sites. */
  readable: boolean;
  /** Source ids sharing a domain (webring bar). */
  related: Array<string>;
}

export interface SourceIntegrity {
  source_id: string;
  /** Weakest checksum-channel status of the last checked release: `independent`, `same-origin`, `unavailable`, `mismatch` or `never checked` (ADR-0009). */
  channel: string;
  version: string | null;
  /** Strongest integrity action: info, alert, hold, quarantine. */
  verdict: string | null;
  checked_at: string | null;
}

export interface SourcePage {
  items: Array<SourceInfo>;
  /** Pass as `cursor` for the next page. */
  next_cursor: string | null;
}

/** Freshness against the source's SLO (PLAN §6.6). */
export interface SourceSlo {
  source_id: string;
  slo_class: 'wikimedia' | 'zim' | 'scholarly' | 'law' | 'default';
  /** Allowed lag behind upstream. */
  target_days: number;
  /** How long upstream has had a newer release than ours; 0 if current. */
  lag_days: number | null;
  /** Null when upstream was never observed. */
  within_slo: boolean | null;
  /** Newest version upstream offered. */
  upstream_newest: string | null;
  paused: boolean;
  pause_reasons: Array<string>;
}

export interface Station {
  id: string;
  name: string;
  country: string;
  lat: number;
  lon: number;
  elevation: number | null;
  first_year: number | null;
  last_year: number | null;
  elements: Array<string>;
  distance_km?: number | null;
}

export interface StationSeries {
  station: Station;
  days: Array<string>;
  values: Record<string, Array<number | null>>;
  units: Record<string, string>;
  availability: Availability;
}

export interface Stations {
  stations: Array<Station>;
  availability: Availability;
}

export interface StationsInfo {
  stations: number;
  built_at: string | null;
  attribution: string;
  availability: Availability;
}

export interface SuggestionItem {
  /** What matched what was typed: the title, or an alias (a redirect, a label). */
  text: string;
  /** The document's own title. */
  title: string;
  /** The document it opens; null from an index that cannot say. */
  doc_id: string | null;
  /** Navigator address of the document; null with `doc_id`. */
  address: string | null;
}

export interface Suggestions {
  query: string;
  /** The `text` of each of `items`. */
  suggestions: Array<string>;
  items: Array<SuggestionItem>;
}

export interface SystemStatus {
  generated_at: string;
  freshness: Array<SourceFreshness>;
  degraded: Array<GenerationInfo>;
  /** Most recent events, oldest first. */
  ledger_tail: Array<LedgerEntry>;
  /** Result of replaying the ledger hash chain; null until the first replay has finished. */
  ledger_ok: boolean | null;
  api_version: string;
  uptime_seconds: number;
  /** Null without orchestrator data. */
  ops: OpsStatus | null;
}

/**
 * A map sheet as tiles. Level `levels - 1` is the sheet at `width` by `height` pixels; each
 * level below is half the one above, rounded up; level 0 fits one tile. Tile `x`, `y` of a level
 * covers the pixels from `x * tile_size`, `y * tile_size`; the last column and row are narrower.
 */
export interface TilePyramid {
  /** Pixels of the largest level. */
  width: number;
  height: number;
  tile_size: number;
  /** Levels are numbered 0 to `levels - 1`. */
  levels: number;
  /** Pixels an inch of the sheet at the largest level. */
  dpi: number;
  /** A tile's address: put the level, column and row in place of `{z}`, `{x}`, `{y}`. */
  url_template: string;
}

export interface Tileset {
  /** `basemap`, `terrain`, `imagery`, ... */
  id: string;
  /** `vector`, `raster` or `raster-dem`. */
  kind: string;
  /** `terrarium` or `mapbox` for raster-dem; empty otherwise. */
  encoding: string;
  /** `mvt`, `webp`, `png`, `jpeg`. */
  tile_type: string;
  /** Pixels per raster tile side (512 for Mapterhorn); 512 for vector. */
  tile_size: number;
  min_zoom: number;
  /** Highest zoom the API serves; the browser overzooms beyond. */
  max_zoom: number;
  /** Highest zoom any archive holds (somewhere). */
  held_max_zoom: number;
  /** min_lon, min_lat, max_lon, max_lat of everything held. */
  bounds: Array<number>;
  archives: number;
  attribution: string;
  /** URL template, `{z}/{x}/{y}`. */
  tiles: Array<string>;
}

export interface Tilesets {
  tilesets: Array<Tileset>;
  /** Glyph URL template, or null when no fonts are held. */
  glyphs: string | null;
  /** Sprite base URL (MapLibre appends .json/.png), or null. */
  sprite: string | null;
  /** Font stacks the glyphs cover. */
  fonts: Array<string>;
}

/**
 * Segments of one document, in its language: block texts, with ``<xN>…</xN>`` and ``⟦N⟧``
 * placeholders standing for links, formatting and pictures.
 */
export interface TranslateRequest {
  lang: string;
  segments: Array<string>;
}

export interface TranslateResponse {
  model: string;
  prompt_version: string;
  segments: Array<TranslatedSegment>;
}

export interface TranslatedSegment {
  text: string | null;
  ok: boolean;
  reason: string | null;
  cached: boolean;
}

/** Whether translation into English can be asked for, and of which languages. */
export interface TranslationStatus {
  available: boolean;
  reason: string | null;
  model: string | null;
  state: string;
  error: string | null;
  languages: Array<string>;
}

export interface TrawlProblem {
  at: string;
  address: string;
  source_id: string;
  /** The first problem found on the page. */
  problem: string;
}

/** What the trawler (navigator/scripts/trawl.mjs) found opening pages nobody had opened yet. */
export interface TrawlerStatus {
  /** Pages checked so far. */
  pages: number;
  /** Pages with at least one problem, in all. */
  failed: number;
  failed_last_week: number;
  /** Pages that work but have a missing image or a link into nothing. */
  with_defects: number;
  sources_checked: number;
  /** Catalog cards that do not link their book directly. */
  catalog_without_link: number;
  updated: string | null;
  /** The latest problems, newest first (at most 20). */
  recent: Array<TrawlProblem>;
}

export interface VariableInfo {
  id: string;
  name: string;
  unit: string;
  offset: number;
  scale: number;
  kind: string;
}

/** Where the bytes live, for "View Source Data" and the direct route (PLAN §7, §10.2). */
export interface VaultLocation {
  generation_id: string;
  /** File (or generation directory) relative to the vault root. */
  path: string;
  /** `MANIFEST.json` that covers the file, relative to the vault root. */
  manifest: string;
  /** Entry inside a container file, e.g. a ZIM path. */
  entry: string | null;
  size: number | null;
  /** Manifest entry hash of the file. */
  sha256: string | null;
  /** Manifest entry hash of the file. */
  blake3: string | null;
}

export interface WeatherStatus {
  forecast: Array<ForecastModel>;
  past: PastInfo;
  stations: StationsInfo;
  connection: Connection;
  variables: Array<VariableInfo>;
  /** URL templates of map fields; see docs/components/weather.md §3. */
  field_png: string;
  refresh: Availability;
}

/** Every operation: `"METHOD /path"` → path params, query params, body and 200 response. */
export interface Routes {
  /** Health */
  'GET /v1/health': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: null;
    response: Health;
  };
  /** List Sources */
  'GET /v1/sources': {
    path: Record<string, never>;
    query: {
      /** Opaque cursor from a previous page's `next_cursor`. */
      cursor?: string | null | undefined;
      /** Page size. */
      limit?: number | undefined;
    };
    body: null;
    response: SourcePage;
  };
  /** Get Source */
  'GET /v1/sources/{source_id}': {
    path: {
      source_id: string;
    };
    query: Record<string, never>;
    body: null;
    response: SourceInfo;
  };
  /** List Generations */
  'GET /v1/sources/{source_id}/generations': {
    path: {
      source_id: string;
    };
    query: {
      /** Opaque cursor from a previous page's `next_cursor`. */
      cursor?: string | null | undefined;
      /** Page size. */
      limit?: number | undefined;
    };
    body: null;
    response: GenerationPage;
  };
  /** Document History */
  'GET /v1/documents/{doc_id}/history': {
    path: {
      /** `wsp:<source_id>/<native_id>`, percent-encoded as one segment (`/` → `%2F`). */
      doc_id: string;
    };
    query: {
      /** Opaque cursor from a previous page's `next_cursor`. */
      cursor?: string | null | undefined;
      /** Page size. */
      limit?: number | undefined;
    };
    body: null;
    response: HistoryPage;
  };
  /** Get Document */
  'GET /v1/documents/{doc_id}': {
    path: {
      /** `wsp:<source_id>/<native_id>`, percent-encoded as one segment (`/` → `%2F`). */
      doc_id: string;
    };
    query: {
      /** Generation id: the document as of that snapshot. */
      at?: string | null | undefined;
      /** Extra fields: `text` also sends the plain text of an HTML page. */
      fields?: Array<'text'> | null | undefined;
    };
    body: null;
    response: Document;
  };
  /** Run Search */
  'GET /v1/search': {
    path: Record<string, never>;
    query: {
      /** Plain-language query. */
      q: string;
      /** Restrict to these source ids (repeat or comma-separate). */
      sources?: Array<string> | null | undefined;
      /** Restrict to sources of this kind. */
      kind?: DocKind | null | undefined;
      limit?: number | undefined;
      /** Results are ranked 200 deep; pages end there. */
      offset?: number | undefined;
      /** The reader's language (BCP-47): when the query does not show its own language, pages in this one are preferred. */
      lang?: string | null | undefined;
    };
    body: null;
    response: SearchResults;
  };
  /** Suggest */
  'GET /v1/suggest': {
    path: Record<string, never>;
    query: {
      /** Text typed so far: titles with a word that starts with it. A trailing space asks for the next word ("alan " offers "Alan Turing", not "Alans"). */
      q: string;
      limit?: number | undefined;
      /** The reader's language (BCP-47): documents in it come first. Default: the library's language. `mul` prefers no language (the order across languages is by how well known a page is). */
      lang?: string | null | undefined;
    };
    body: null;
    response: Suggestions;
  };
  /** Changes */
  'GET /v1/changes': {
    path: Record<string, never>;
    query: {
      /** Cursor from a previous page; omit to start. */
      since?: string | null | undefined;
      limit?: number | undefined;
    };
    body: null;
    response: ChangePage;
  };
  /** Recent Changes */
  'GET /v1/changes/recent': {
    path: Record<string, never>;
    query: {
      limit?: number | undefined;
      /** Only changes of this source. */
      source?: string | null | undefined;
    };
    body: null;
    response: RecentChanges;
  };
  /** Changes Stream */
  'GET /v1/changes/stream': {
    path: Record<string, never>;
    query: {
      /** Start after this cursor. */
      since?: string | null | undefined;
      /** Close the stream after this long (then reconnect). */
      max_seconds?: number | null | undefined;
      /** Skip a backlog: when a whole batch is waiting, send one `skipped` event (its `id` is the feed head) and continue from the head. For readers of recent changes. */
      summarize?: boolean | undefined;
    };
    body: null;
    response: EventStream<Change>;
  };
  /** Proposals */
  'GET /v1/proposals': {
    path: Record<string, never>;
    query: {
      /** Filter by status. */
      status?: 'open' | 'applied' | 'accepted' | 'rejected' | null | undefined;
    };
    body: null;
    response: ProposalPage;
  };
  /** Translation Status */
  'GET /v1/translate': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: null;
    response: TranslationStatus;
  };
  /** Translate */
  'POST /v1/translate': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: TranslateRequest;
    response: TranslateResponse;
  };
  /** System Memory */
  'GET /v1/system/memory': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: null;
    response: Record<string, unknown>;
  };
  /** System Memory Trim */
  'POST /v1/system/memory/trim': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: null;
    response: Record<string, unknown>;
  };
  /** System */
  'GET /v1/system': {
    path: Record<string, never>;
    query: {
      ledger_tail?: number | undefined;
    };
    body: null;
    response: SystemStatus;
  };
  /** Original */
  'GET /v1/files/{doc_id}': {
    path: {
      /** `wsp:<source_id>/<native_id>`, percent-encoded as one segment. */
      doc_id: string;
    };
    query: Record<string, never>;
    body: null;
    response: null;
  };
  /** Preview */
  'GET /v1/files/{doc_id}/preview': {
    path: {
      /** `wsp:<source_id>/<native_id>`, percent-encoded as one segment. */
      doc_id: string;
    };
    query: Record<string, never>;
    body: null;
    response: null;
  };
  /** Tile Pyramid */
  'GET /v1/files/{doc_id}/tiles.json': {
    path: {
      /** `wsp:<source_id>/<native_id>`, percent-encoded as one segment. */
      doc_id: string;
    };
    query: Record<string, never>;
    body: null;
    response: TilePyramid;
  };
  /** Tile */
  'GET /v1/files/{doc_id}/tiles/{z}/{x}/{y}.jpg': {
    path: {
      /** `wsp:<source_id>/<native_id>`, percent-encoded as one segment. */
      doc_id: string;
      /** Level: 0 is the whole sheet in one tile. */
      z: string;
      /** Tile column or row. */
      x: string;
      /** Tile column or row. */
      y: string;
    };
    query: Record<string, never>;
    body: null;
    response: unknown;
  };
  /** Archive Listing */
  'GET /v1/files/{doc_id}/archive': {
    path: {
      /** `wsp:<source_id>/<native_id>`, percent-encoded as one segment. */
      doc_id: string;
    };
    query: {
      /** List only this folder and those under it ("a/b/"). */
      folder?: string | undefined;
      /** The `next` of the page before: list from where it stopped. */
      after?: string | null | undefined;
    };
    body: null;
    response: ArchiveListing;
  };
  /** Archive View */
  'GET /v1/files/{doc_id}/archive/view': {
    path: {
      /** `wsp:<source_id>/<native_id>`, percent-encoded as one segment. */
      doc_id: string;
    };
    query: {
      /** The member's `path`. */
      path: string;
    };
    body: null;
    response: ArchiveView;
  };
  /** Archive Member */
  'GET /v1/files/{doc_id}/archive/member': {
    path: {
      /** `wsp:<source_id>/<native_id>`, percent-encoded as one segment. */
      doc_id: string;
    };
    query: {
      /** The member's `path`. */
      path: string;
    };
    body: null;
    response: null;
  };
  /** Places */
  'GET /v1/maps/places': {
    path: Record<string, never>;
    query: {
      /** A place name; the last word is a prefix. */
      q: string;
      limit?: number | undefined;
      /** With lon: the point looked at. */
      lat?: number | null | undefined;
      /** With lat: matches near it first. */
      lon?: number | null | undefined;
    };
    body: null;
    response: Places;
  };
  /** Nearby */
  'GET /v1/maps/nearby': {
    path: Record<string, never>;
    query: {
      lat: number;
      lon: number;
      /** Metres. */
      radius?: number | undefined;
      limit?: number | undefined;
    };
    body: null;
    response: Places;
  };
  /** Tilesets */
  'GET /v1/maps/tilesets': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: null;
    response: Tilesets;
  };
  /** Tile */
  'GET /v1/maps/tiles/{tileset}/{z}/{x}/{y}': {
    path: {
      tileset: string;
      z: number;
      x: number;
      y: string;
    };
    query: Record<string, never>;
    body: null;
    response: unknown;
  };
  /** Glyphs */
  'GET /v1/maps/glyphs/{fontstack}/{range_}': {
    path: {
      fontstack: string;
      range_: string;
    };
    query: Record<string, never>;
    body: null;
    response: unknown;
  };
  /** Sprites */
  'GET /v1/maps/sprites/{version}/{name}': {
    path: {
      version: string;
      name: string;
    };
    query: Record<string, never>;
    body: null;
    response: unknown;
  };
  /** Weather Status */
  'GET /v1/weather': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: null;
    response: WeatherStatus;
  };
  /** Forecast Point */
  'GET /v1/weather/forecast/point': {
    path: Record<string, never>;
    query: {
      lat: number;
      lon: number;
    };
    body: null;
    response: PointForecast;
  };
  /** Forecast Field */
  'GET /v1/weather/forecast/{model}/{run}/{var}/{step}': {
    path: {
      model: string;
      run: string;
      var: string;
      step: string;
    };
    query: Record<string, never>;
    body: null;
    response: null;
  };
  /** Past Point */
  'GET /v1/weather/past/point': {
    path: Record<string, never>;
    query: {
      lat: number;
      lon: number;
      from?: string | null | undefined;
      to?: string | null | undefined;
      var?: Array<string> | null | undefined;
      normals?: boolean | undefined;
    };
    body: null;
    response: PastSeries;
  };
  /** Past Field */
  'GET /v1/weather/past/{var}/{day}': {
    path: {
      var: string;
      day: string;
    };
    query: Record<string, never>;
    body: null;
    response: null;
  };
  /** Stations Near */
  'GET /v1/weather/stations': {
    path: Record<string, never>;
    query: {
      lat: number;
      lon: number;
      limit?: number | undefined;
    };
    body: null;
    response: Stations;
  };
  /** Station Series */
  'GET /v1/weather/stations/{station_id}': {
    path: {
      station_id: string;
    };
    query: {
      from?: string | null | undefined;
      to?: string | null | undefined;
    };
    body: null;
    response: StationSeries;
  };
  /** Refresh */
  'POST /v1/weather/refresh': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: null;
    response: null;
  };
  /** Portal */
  'GET /v1/portal': {
    path: Record<string, never>;
    query: {
      /** The reader's language (BCP-47): the featured article is one in it. */
      lang?: string | undefined;
      /** The reader's own calendar date: the day's picks and anniversaries follow it. Used when within a day of the server's date (every time zone is); else the server's local date. */
      date?: string | null | undefined;
    };
    body: null;
    response: Portal;
  };
  /** Directory */
  'GET /v1/directory': {
    path: Record<string, never>;
    query: {
      /** `''` (Top), `<domain>`, `<domain>/<source>`, … */
      path?: string | undefined;
    };
    body: null;
    response: DirectoryPage;
  };
  /** Random Page */
  'GET /v1/random': {
    path: Record<string, never>;
    query: {
      /** Pick from this source only. */
      source?: string | null | undefined;
      /** Make the pick reproducible. */
      seed?: number | null | undefined;
    };
    body: null;
    response: DocRef;
  };
  /** Asset */
  'GET /v1/assets/{source_id}/{generation_id}/{path}': {
    path: {
      source_id: string;
      generation_id: string;
      path: string;
    };
    query: Record<string, never>;
    body: null;
    response: Blob;
  };
  /** Outside Copy */
  'GET /v1/outside': {
    path: Record<string, never>;
    query: {
      /** An outside (http/https) URL. */
      url: string;
    };
    body: null;
    response: OutsideCopy;
  };
  /** Missing Links */
  'POST /v1/links/missing': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: LinkCheck;
    response: LinkCheckResult;
  };
  /** Report Gap */
  'POST /v1/gaps': {
    path: Record<string, never>;
    query: Record<string, never>;
    body: GapReport;
    response: null;
  };
  /** Go */
  'GET /go/{address}': {
    path: {
      /** `wsp://…` address, with or without the scheme. */
      address: string;
    };
    query: {
      /** Answer 307 to the resource instead of JSON. */
      redirect?: boolean | undefined;
    };
    body: null;
    response: Resolution;
  };
}
