# Runbook: document collections (preparedness, defense, D14 sets)

Document collections (`access.adapter: doc-collection`, research doc
[§5](../research/PREPAREDNESS_AND_DEFENSE.md#5-tracking-design)) are fetched by `wsp collections fetch`,
not by aria2 lanes: every document is screened (distribution marking, safety lists) as it lands, and
requests are spaced to at most one per second per host (ten seconds for `www.cia.gov`, its
`robots.txt` crawl delay). Git-hosted sources in the same shelves (`frus`, `nist-oscal-content`) are
fetched the same way as one `git bundle`.

## 0. Once: API keys (GovInfo, Congress.gov)

Get a free key at <https://api.data.gov/signup/> and put it in `config/local.toml` (never in git):

```toml
[curator.api_keys]
govinfo_key = "<key>"
congress_key = "<key>"
```

## 1. Dry run (metadata only)

```sh
nice -n 19 wsp collections dry-run --top                      # research doc §6 top picks, sampled
nice -n 19 wsp collections dry-run --source army-pubs-public --max-pages 0   # whole listing
```

Per source it prints what is listed, the upstream total, allow/deny/review counts, known and
estimated sizes (`*` = extrapolated from a sample) and the requests it made, then the most frequent
rules and examples. The JSON report goes to `~/.local/state/whisipedia/collections/`.

## 2. Fetch, then ingest

```sh
nice -n 19 wsp collections fetch --source nga-nautical-pubs --version 2026-10-12   # <vault>/_incoming/<id>/<cycle>/
wsp ingest --source nga-nautical-pubs --version 2026-10-12 --dry-run              # check
wsp ingest --source nga-nautical-pubs --version 2026-10-12                        # adopt + seal + promote
wsp index build --source nga-nautical-pubs
```

`fetch` is resumable per cycle (`--version` names the cycle, default today in UTC; give the same one
to continue an earlier cycle); documents already held byte-identically are skipped. `--limit N`
fetches a first batch. It prints `ALERT` when an issuer listed a restricted document: the file was
deleted, nothing was kept. `wsp ingest --version` takes the same cycle label and works on that
version alone; without it, `wsp ingest --source` works on (and its exit code answers for) every
planned version of the source.

### Exit codes

Scripts and lanes decide by these codes, never by reading the output (audit 2026-10-12, C1).

`wsp collections fetch`:

| code | outcome | ingest? | item done? |
|---|---|---|---|
| 0 | complete: every listed document fetched, unchanged, rejected or held; plan written | yes | after the ingest succeeds |
| 1 | crashed (a traceback) | no | no |
| 2 | refused (excluded source, no legal basis, wrong or missing `--partition`) | no | no: fix the command |
| 4 | a listing was incomplete: nothing fetched | no | no: retry the **same** cycle later |
| 6 | partial: some or all downloads failed (or another fetch held the file); the rest is planned | yes, what came | no: fetch again later, in a **new** cycle |
| 7 | complete, with alerts (restricted documents listed and deleted) | yes | after the ingest succeeds |
| 8 | complete, nothing new: no plan | (nothing planned) | yes |
| 137, 143 | killed (OOM, SIGTERM) | no | no |

Failed for good: a document whose download failed the same permanent way on runs in a row (two for
HTTP 401, 403 or 451 for that file alone; three for a web page or error body in place of the file, or
no checksum published and a second download of other bytes), the first at least 2 hours before, no
longer makes the fetch partial: 0, 7 and 8 also cover it, and the lane marks the item done. A
timeout, a 429 (408, 425), a refused connection, a short read or a share that did not answer never
counts. A 5xx counts only as a "server error, persistent": the document's every download answered a
real HTTP 500-599 and nothing else (no `Retry-After`) on ten runs in a row, the first at least five days before, under
the same host proof as the rest and the same cap (below), counted apart from the other classes; a
host whose every document answers 5xx gives up none, however long. More such documents than the cap
(ITU: 284, of some 320 downloads tried on a later pass) keep their counts only while they are at most
10 % of the documents the run listed and the host shows on every run that it serves good files after
their latest failure; they are given up when that was shown on three separate days (`proved` in the
ledger). Above 10 %, or once held documents downloaded again fail too, the counts start over. Each run lists them (`failed for good ...: KEY: WHY`, and one line
`failed for good: N document(s), listed in <ledger>`; the ledger is
`<workdir>/collections/<source>/failed-for-good[-<partition>].json`, with each document's count and
first failure and when it was given up); the lane raises the info alert
`failed-for-good:<source>[:<partition>]` once the item is done, for the owner, and any lane resolves
it when the item is done again without any (a retry fetched them). Every later fetch of the source
tries them again; a lane's done item is not fetched again by that lane, so the weekly refresh (below)
takes every source whose documents were given up over 30 days ago and not retried since (`wsp
collections given-up`). Only single documents of a host that serves good files are given up: the host
must make a clean take (a document fetched, or held bytes downloaded again and found the same; never
a document the screen refused or held) strictly after the document's latest failure, within the hour.
A take before the failure proves nothing (a block may have begun between them). On a pass that
downloads only the failing documents (NTRS and CRS list no size: held documents are not downloaded
again), one held document of the host, two at most, is downloaded again through the same fetcher
(robots, pace, user agent), aborted past 32 MB. A probe that gets nothing good is a block (a WAF, a
challenge or rate-limit page): the host's counts start over; with nothing held to probe the count is
kept. More than 10 of them in one run (or 2% of the downloads tried) also start over. Wrong bodies and
clean takes count for the host that sent the bytes. A document given up stays given up while it fails
(a monthly retry that fails again only records the try).

`wsp ingest` (for every planned version; with `--source S --version V [--partition P]`, for that
version only):

| code | meaning |
|---|---|
| 0 | ingested, or already sealed |
| 1 | a version failed (verification, or the vault refused it) |
| 2 | usage (`--version` without `--source`, `--partition` on an unpartitioned source, ...) |
| 3 | another ingest runs (the `ingest` lock), or this one stopped after `--max-seconds` (lanes pass an hour, `LANE_INGEST_SLICE`) so others could run; retry, it goes on where it stopped |
| 4 | files still missing or downloading |
| 8 | `--version` only: no download plan names that version (nothing was fetched for it) |

A version sealed after a partial fetch (6) cannot take more files: the next fetch uses a new cycle
label (`2026-10-12-r2`, ...; ordered naturally, so `-r10` is newer than `-r4`). A re-fetch of a cycle
whose ingest was interrupted before the seal is fine: a staged file is replaced only by bytes that
verify against the newer plan's checksum (ledger event `vault.restaged`). Such a re-fetch downloads
nothing it already has: a document the cycle's ingest staged, or that the cycle's plan names and is
still in `_incoming` with the plan's SHA-256, is screened again from that copy (the fetch summary says
`reused N`); a staged copy is only read, never moved. A fetch killed before it wrote its plan (a lane
restart, SIGTERM, an OOM) keeps its whole downloads too: a file under a document's own name in
`_incoming/<source>/<cycle>/` (or the format the screen renamed it to, `x.docx` for `x.pdf`) is
screened in place when it has the listed size and MD5, or, where the listing gives neither, when it
is younger than 180 days. A `.partial` is never taken, nor a zipped PDF (ITU) that may not have been
unpacked; `--refetch KEY` downloads a document again regardless.

**A resumed ingest slice** costs what its new files cost. The ingest reads the staging record once a
run and lists each directory once (the version's folder in `_incoming` and the directories in it
that the plan has names in, such as `meta/`; the staging directories). It asks the share about a
file by name when it adopts it, when no listing shows it, and when a listing shows its name in
another form; and, as before, about every file of a version nothing of which is staged yet, of a
version folder named `latest` (its date is its newest file's), and under `--dry-run`. Until
2026-12-02 every slice asked about every planned file, two to five calls each, before its first new
file: text-creation-partnership `2026-11-10.a` (48,915 files, 5.1 hours of adoption in all) took 171
one-hour slices, 134 of which adopted nothing. What is checked where:

* A file counts as adopted by an earlier slice only when the staging record names it (the vault
  writes an entry after it has hashed, verified and published the file), the staging directory's
  listing has its name and no `.adopting` name beside it, it is not back in `_incoming`, and the
  record answers the plan's checksum. Any other file goes through the vault's own per-file checks: a
  file published but not yet recorded when a run was killed is hashed again.
* An adopted file removed from staging is not in the listing: the share is asked for that one name,
  the file is `missing`, the version is not complete (exit 4) and nothing is sealed.
* The seal, unchanged, refuses a staging directory that does not hold exactly the recorded files, or
  a recorded file whose size changed, and signs nothing then (exit 1).
  It makes both checks when it writes the manifest. A seal that signed and then stopped with the
  staging record still there (the share refused the record's removal) leaves a manifest the next
  seal takes as it is: in that state the ingest asks for the size of every file it took as adopted,
  one call each, before it seals (`size changed since ingest`, exit 1).
  **Left open, and older than this change:** a seal that signed, removed the staging record and was
  then refused the move to the library leaves a manifest and no record. The next run hashes every
  staged file again and records what it finds. A file cut short in between fails that run when the
  plan gives a checksum for it; a file with no checksum is recorded short, and a new manifest is
  signed over the short bytes (the old one, which gives the right size, is replaced).
* **Later than before:** a staged file cut short after it was adopted. Each slice used to ask for
  every recorded file's size and failed at once; a listing gives names, not sizes, and a size is one
  call per file. It is now found only by the seal, after the remaining slices have run: the version
  fails there (`size changed since ingest`), and nothing is signed. A staged file whose bytes changed
  at the same size was never found by a slice, before or now: the scrub re-hashes.
* A copy in `_incoming` whose name differs from the plan's only by case or Unicode form (the share
  answers to both) is asked for by name, as every file used to be.
* A version nothing of which is staged is checked whole (every file's size, and that it has settled)
  before anything is adopted. In a version already being adopted, a waiting file's size and settle
  time are checked when its turn comes: the files before it are adopted, the run stops at it (exit 4,
  `stopped at <name>: size-mismatch ...`) and the next run checks it again. `--dry-run` checks every
  waiting file. In `--json`, waiting files that no run has looked at yet are counted under
  `states.unchecked`, not `states.complete`.
* A run hands its first file to the vault whatever `--max-seconds` says (one file a run, not one a
  version): the first plan of a very large version (one call per file, on the slice's clock; about
  514,000 files an hour at 7 ms) would otherwise leave no time for a first file, in every slice.
  This is not a promise that every slice adopts something: a version that is not complete is not
  begun, and a run stops without adopting when the first waiting file is short, settling or being
  downloaded.
* The text report counts as `done` only files that are staged or were looked at; the others are
  named in the note (`N waiting, not looked at yet`), and `--json` leaves them out of `verifiable`.

What a resumed slice still pays that grows with the files already adopted, none of it a call per
file: reading the plan and the staging record (both whole), the listings (7.3 s for 48,914 names),
and each rewrite of the staging record by the vault (every 500 new files or 60 s), which reads and
writes the whole record and compares each new name with every recorded one.

### Lanes: `tools/lanes/lane-run.sh`

Long runs of many sources or partitions go through the lane runner, under `tools/wsp-bg`:

```sh
tools/wsp-bg --no-heavy-lock collections-small 2G -- tools/lanes/lane-run.sh lane-small - neets cia-csi
tools/wsp-bg --no-heavy-lock collections-cia 2G -- tools/lanes/lane-run.sh lane-cia cia-reading-room b0001 b0002
```

It marks an item done (`$WSP_LANE_STATE/<lane>.done`, by default
`~/.local/state/whisipedia/collections/<lane>.done`, next to the lane's log; skipped by every later
run) only when the fetch was complete (0, 7, 8) **and** `wsp ingest --version <cycle>` ingested that
cycle (0, or 8 after a fetch that found nothing new). An incomplete listing (4) is retried in the
same cycle; a partial fetch (6) is ingested, and the item is fetched again in a new cycle. An item
whose fetch completed but whose ingest was interrupted resumes at the ingest. A lane takes a lock per
source, so two lanes never fetch the same source at once. A lane over one source's partitions waits
for the other lane to let the source go between its items (`LANE_LOCK_WAIT`, 6 hours by default),
then leaves the item for its next run; a lane over many sources (`-`) leaves a busy one at once
(`LANE_LOCK_WAIT=0`).

Run sources one after another (or in separate shells per host); long ones belong in `tools/wsp-bg`:

```sh
tools/wsp-bg --no-heavy-lock fetch-cia-csi 2G -- .venv/bin/wsp collections fetch --source cia-csi
```

### Sources that keep publishing: the weekly refresh

A lane marks an item done for good, so a source that keeps publishing took nothing new once its lane
was done. `whisipedia-refresh.timer` (Sundays 13:00, installed by `wsp service install`) starts
`tools/lanes/refresh.sh`, which runs the lane `refresh` over `WSP_REFRESH_SOURCES` (the service's
default `crs-reports nist-csrc usmc-mcpel itu-recommendations etsi-deliverables`;
`~/.config/whisipedia/refresh.env` may set another list) as the
background job `whisipedia-job-collections-refresh` (`tools/wsp-bg --fetch`, its default size, two rounds). Each
run reopens the items the last refresh finished, on today's cycle; one it left undone resumes on its
cycle. A refresh still running when the timer fires is left alone. It also takes the sources (by partition, one lane `refresh-<source>`
each) whose documents failed for good over 30 days ago (`wsp collections given-up`; a fetch that tries them again records it, so a refresh that never
fetched them leaves them due next week). Its items
log to `refresh-<source>.log`, apart from the lanes' own logs.

* Cost: the fetch lists the source and downloads only documents the library does not hold (a held
  document the listing calls unchanged is skipped; one already downloaded this cycle is reused).
* Nothing new and an unchanged catalog: exit 8, no plan, nothing sealed. New documents or changed
  catalog metadata (a withdrawal): one new generation, as any fetch.
* A source another lane is fetching: the per-source lock (`<lane state>/locks/<source>.lock`) leaves
  it for the refresh's next round, or next week.
* Weekly: CRS publishes several reports a week, NIST CSRC drafts and finals most weeks; a listing pass
  is cheap (CSV, 283 documents). `usmc-mcpel` since 2026-11-10; `itu-recommendations` and
  `etsi-deliverables` since 2026-11-13 (a few new documents a month each; a listing pass of ITU
  takes about 4 hours at the host's polite rate even with nothing new, and the refresh job is one lane:
  the three quick sources come first, then these two one after the other). While documents of a
  source keep failing (exit 6), the refresh tries its fetch up to `LANE_PARTIAL_TRIES` (3) times in
  each of its two rounds: for ITU that is up to a day of listing a week until its failing documents
  are settled; `~/.config/whisipedia/refresh.env` can leave it out meanwhile. Not on it: OSTI (very large), and active sources the orchestrator
  schedules (`rfc`).

## 3. Owner review

Documents the rules do not clearly allow are never fetched into the library. Each fetch files one
proposal per batch (`wsp proposals list`), listing every held document with its rule; files held after
the front-matter screen wait in `<vault>/_incoming/_quarantine/<source>/`.

```sh
wsp proposals show 41
wsp proposals accept 41 --note "CBRN medical management: in scope"   # adds them to allow_documents
wsp proposals reject 42 --note "demolitions manual: out of scope"    # adds them to deny_documents
git diff registry/filters/ && git commit -am "chore(registry): owner review of <source>"
```

Accepting writes the publication numbers into `registry/filters/<source>.yaml`; the next fetch takes
them, from the quarantined copy when it still stands for the listing (its listed size and MD5, else
younger than 180 days), without downloading them again. A fetch of a later cycle screens every held
document again from its copy in the same way. Delete quarantined files of rejected documents (`_incoming/_quarantine/<source>/`).

## 4. The large D14 sets (partitioned sources)

Both are *partitioned* (`access.partitioned: true`, [ADR-0010](../adr/0010-partitioned-sources.md)):
fetched one partition at a time, so a cycle never holds the whole set in one plan. See research doc
§8 for sizes and timing.

```sh
# USGS Historical Topographic Map Collection: one state per run (GeoPDF and GeoTIFF of that state)
nice -n 19 wsp collections fetch --source usgs-historical-topo --partition hi --version 2026-10-12
wsp ingest --source usgs-historical-topo --partition hi --version 2026-10-12
wsp index build --source usgs-historical-topo
# CIA reading room (archive.org mirror of foia.cia.gov): batches of 10,000 items, b0001 … b0090
nice -n 19 wsp collections fetch --source cia-reading-room --partition b0001 --version 2026-10-12
wsp ingest --source cia-reading-room --partition b0001 --version 2026-10-12
wsp index build --source cia-reading-room
```

How partitions behave:

* Each run is the cycle `<YYYY-MM-DD>.<partition>` (`--version 2026-10-11` resumes that day's cycle
  of the partition; `--partition` is required, partition names are lowercase). The fetch carries over
  only that partition's catalog, so documents of other partitions are never relabelled.
* `wsp ingest` seals and promotes each partition into `library/<shelf>/<source>/<cycle>.<partition>/`
  and writes `CURRENT.d/<partition>.txt`; `CURRENT.txt` names the part promoted last. Partitions can
  be ingested in any order; only a newer generation *of the same partition* blocks a promotion.
* The source's content is the **current set** (the current generation of every partition).
  `wsp index build` refines each partition once and indexes their union as one set generation
  (`index/refinery/<source>/<newest>.setNNNNN/`, hard links to `_parts/<generation>/`), so search
  and documents cover every partition fetched so far.
* Retention runs per partition and keeps every generation a current catalog still points at; it
  never prunes one partition because another one is newer. Re-fetching a partition later (a new
  cycle) supersedes only that partition's earlier generation.
* The orchestrator does not schedule discovery for partitioned sources: acquisition stays with
  `wsp collections fetch`, one partition per run.

Check the current set by hand: `ls library/<shelf>/<source>/CURRENT.d/` and
`cat library/<shelf>/<source>/CURRENT.d/*.txt`.

## 5. Document policy in the orchestrator path

When a scheduled release of a `doc-collection` source contains a document the policy rejects
(restricted marking, safety list) or holds (needs review), the orchestrator drops that document and
promotes the rest. The rejected file is deleted at once, a held one waits in
`<orchestrator workdir>/_quarantine/<source>/`; the alert `withheld:<source>/<version>` lists both, the
ledger has a `release.withheld` event, and held documents get one review proposal per release
(`wsp proposals list`, decided as in §3). This never pauses the source. A release in which every
document is withheld ends quarantined (`wsp status`), again without pausing the source.

## FTP channels (owner decision D16)

The fetcher speaks anonymous FTP (`wsp_fetch.ftp`) for issuers whose bulk channel is an FTP service.
It logs in as `anonymous` with the password `anonymous@`, never an email address. It lists a
directory with MLSD and returns it in the HTML index form adapters read. Downloads resume with REST
and are checked against the issuer's MD5 sidecars. A doc-collection admits an FTP host only when its
`origins` name it as `ftp://HOST`; a bare host means HTTPS only.

The rules for a service are its `ftp://HOST/robots.txt` (RFC 9309 covers FTP), honoured like a web
host's. **NCBI's (`ftp.ncbi.nlm.nih.gov`) disallows every agent over FTP as over HTTPS.** D16 was
decided on the belief that FTP had no robots.txt, so `pubmed` and `pubchem` are paused until the
owner rules again (2026-10-24).

Limits:
* NCBI's server refuses `AUTH TLS`. The transfer is unencrypted, and the MD5 sidecars come over the same
  channel: they catch corruption, but not a tampering man in the middle.

## DSpace 7 repositories through their sitemaps (`dspace-sitemap`)

WHO IRIS, NPS Calhoun and the FAO Knowledge Repository run DSpace 7. Its stock robots.txt (read
2026-10-24 on all three) disallows the REST API (`/server/api/*`, search included), OAI-PMH
(`/server/oai/*`), `/search` and `/browse`, with `Crawl-delay: 10`; it allows the sitemaps, the item
pages (`/items/<uuid>`, `/entities/publication/<uuid>`, `/handle/...`) and the bitstream content
endpoint (`Allow: /server/api/core/bitstreams`). The `dspace-sitemap` discovery reads only those:

1. `<base>/sitemap_index.xml` and every sitemap it names: the item pages with their `<lastmod>`
   (`match` narrows them first: FAO's handle ends in the language, `ca8818en`).
2. Each item page. It is rendered on the server: the Highwire `citation_*` tags (title, date,
   language, keywords, one `citation_pdf_url`; no rights, no Dublin Core tags) and the REST answers
   the page was built from (`<script id="dspace-angular-state">`): the item's whole metadata record
   and its ORIGINAL bundle's files in order with sizes. Keys and URLs are those the old `dspace7`
   search made (`who:10665-102539`, `-1` for the second file; the content endpoint), so documents
   already held are recognised and not fetched again.
3. `topics` (the old search queries) select items on their title, subjects, abstract, series and
   descriptions; the search also matched full texts, so a topic now selects fewer items.

**Request budget.** Every item page costs a request at 10 s, and which items are on topic is only on
the page. A run reads at most `max_items` item pages (20,000 in the registry: 2.3 days), newest
`<lastmod>` first, and keeps every page it read in `<workdir>/<source>/dspace-items-*.sqlite`
(committed every 20 pages, so a killed run keeps its work). Later runs read only pages not read yet
and pages whose sitemap date moved; a page is read again after a year regardless. First passes:

| source | items in the sitemaps | pages read | first pass | runs of 20,000 |
|---|---|---|---|---|
| who-iris | ~277,000 (6 sitemaps) | all | ~32 days | 14 |
| fao-knowledge-repository | ~190,000 (4 sitemaps) | English only, ~95,000 | ~11 days | 5 |
| nps-calhoun | ~72,000 publications (2 sitemaps) | all | ~8.4 days | 4 |

A run that leaves pages unread is a *sample*: what it found is fetched, and nothing is inferred
withdrawn. A topical source's listing is always a sample (an item left out by `topics` is still
listed upstream), so held documents are never labelled withdrawn because a topic stopped matching.
A dry run (`--max-pages N`) reads N sitemaps and 5×N item pages, and keeps nothing.

Answers that are not failures: a page whose item request was refused (WHO lists items edited the day
before whose request answers 401) and a page that is gone (404) are remembered until their sitemap date
moves. Failures: a page without its item record. After ten failures with fewer successes the run
stops reading and the listing is incomplete, so nothing is fetched: **NPS Calhoun answers every item
page with an empty client-side shell (2026-10-24)**, so `nps-calhoun` stays paused until its pages
render on the server again (`wsp collections dry-run --source nps-calhoun --max-pages 1` shows it).

## When an issuer is blocked (403)

Never change the User-Agent or retry around a WAF. Record the official alternative (GovInfo, an
agency API or bucket, an agency's own archive.org collection) in the source's `access.mirrors`, or
"no official mirror found"; the research doc §5.6 table is the current state.
