# API, SDK and CLI

Whisipedia has three public surfaces (PLAN §12.2). All three depend only on the ports in
`wsp_core.ports`.

| Package | Module | What it is |
|---|---|---|
| `packages/wsp-api` | `wsp_api` | FastAPI app factory `create_app(services, settings)` |
| `packages/wsp-sdk` | `wsp_sdk` | `WspClient` / `AsyncWspClient` (httpx) |
| `packages/wsp-cli` | `wsp_cli` | the `wsp` console script and the composition root `bootstrap.py` |

## Dependency injection

`wsp_api.Services` is a dataclass of ports: `LexicalIndex`, `DocumentStore`, `ChangeFeed`, `Vault`,
`Ledger`, and the registry `SourceSpec`s. Routes never import an implementation.

`wsp_cli.bootstrap.build_services(cfg, layout)` is the single place where implementations are
chosen. With `[api] backend = "real"` (or `"auto"` and an existing `vault.root`) it builds `FileVault`,
`JsonlLedger`, `TantivyIndex`, `ParquetDocumentStore`, `SqliteChangeFeed`, `RefineryCatalog`,
`ZimAssetStore`, `JsonlGapLog(<index.root>/gaps.jsonl)`, `JsonlQueryLog(<index.root>/queries.jsonl)`
and the System Monitor provider `wsp_cli.monitor.LibraryMonitor`; otherwise the in-memory fakes from
`wsp_api.testing.fakes`, seeded with a small sample library. The browsing ports (`Catalog`,
`AssetStore`, `GapLog`) live in `wsp_core.ports` since port revision v0.2 (ADR-0005).

The fakes are meant to be reused by other packages' tests. `sample_services()` returns a fully wired
`Services`.

Three more read seams live in `wsp_api.seams` until they move to `wsp_core.ports` (TODO(port)). Each
has a default, so `Services` works without wiring them:

| Seam | Purpose | Default when `None` |
|---|---|---|
| `Catalog` | random pages, doc counts, newest changes, per-source categories | `wsp_api.catalog.FeedCatalog` (replays the change feed); the real backend uses `wsp_index.catalog.RefineryCatalog` (precomputed at index time, also `PortalSource`: featured article and On this day) |
| `OpsProvider` | `/v1/system` `ops` block and `/v1/proposals` | none: `ops` is null, proposals empty |
| `QueryLog` | local search log for the gap miner | none: searches are not logged |
| `AssetStore` | original HTML and images inside sealed containers | `wsp_api.zim.ZimAssetStore` (libzim, over the vault) |
| `GapLog` | "not in library" reports for the gap miner | none: `POST /v1/gaps` answers 501; `wsp_api.gaps.JsonlGapLog(<index root>/gaps.jsonl)` is the reference |

In-memory versions are in `wsp_api.testing.browse`; `browse_services()` adds them, an HTML document with
an image and a few categories to the sample library.

## HTTP endpoints (v1)

| Method and path | Purpose |
|---|---|
| `GET /v1/health` | Liveness check, API version, source count |
| `GET /v1/sources`, `/v1/sources/{id}`, `/v1/sources/{id}/generations` | Registry plus the vault's generations (snapshot handles) |
| `GET /v1/documents/{doc_id}` (`?at=<generation>`), `/v1/documents/{doc_id}/history` | Documents (text, original HTML when available, link table, vault location) and their versions; document collections add `currency` (current, superseded, historical, rescinded, withdrawn-from-index) and `banner`, the reader warning such as "Historical document — methods may be outdated or unsafe." (PLAN D13, `wsp_core.banners`) |
| `GET /v1/search?q=&sources=&kind=&limit=&offset=`, `GET /v1/suggest?q=` | Search (facets, code-point highlights, `navigate_to` for navigational queries) and title autocomplete |
| `GET /v1/changes?since=`, `GET /v1/changes/stream` (SSE), `GET /v1/changes/recent` | Change feed; `recent` is newest first with the cursor to follow live |
| `GET /v1/system` | System Monitor data: freshness and health, degraded generations, ledger tail and its integrity; `ops`: SLO lag, scrub progress, parity coverage, disks and domain budgets, download lanes, queue, alerts, bot runs, proposals |
| `GET /v1/proposals?status=` | Curator proposals, newest first (deciding them is `wsp proposals accept/reject`) |
| `GET /v1/portal` | Start page: featured page of the day, newest changes, a random page, every site |
| `GET /v1/directory?path=` | Directory: Top › registry domain › site › category |
| `GET /v1/random?source=&seed=` | A random page |
| `GET /v1/assets/{source}/{generation}/{path}` | An image inside a sealed ZIM. Images only, immutable cache, sandboxed CSP |
| `POST /v1/gaps` | Record a "not in library" link (loopback clients only, `204`) |
| `GET /go/{address}` | Resolves a `wsp://` address (see [addresses](../api/addresses.md)) |
| `GET /v1/openapi.json` | The live spec |
| `/` | The Navigator bundle (`navigator/dist`, configurable), or a placeholder page if it is not built |

The contract is [`docs/api/openapi.json`](../api/openapi.json) (OpenAPI 3.1). Regenerate it with
`uv run python -m wsp_api.openapi_export`. A test fails while the committed copy is stale, so every
API change shows up as a diff to that file. Removing or renaming anything in it is a breaking change
and needs an ADR.

### Conventions

- **Errors.** Every non-2xx response has the shape `{"error": {"code", "message"}}`, including 404s
  from routing, 422 validation errors, 405s and 500s. The 500 message never contains internal
  details. `code` is stable; `message` is not.
- **Pagination.** List endpoints take `cursor`/`limit` and return `next_cursor`. Cursors are opaque.
  Search uses `limit`/`offset` and returns `next_offset`.
- **Change feed.** `since` is the feed's own opaque cursor. On the SSE stream, the last event of each
  batch carries `id: <cursor>`, so `Last-Event-ID` resumes the stream. Delivery is at-least-once.
  `?max_seconds=` closes the stream after that many seconds, for proxies and tests.
- **Document ids** contain `/` (`wsp:wikipedia-en-zim/A/Alan_Turing`). In a URL path a doc id is ONE
  percent-encoded segment (`encodeURIComponent`: `/v1/documents/wsp%3Arfc%2F9110`). The server routes
  on the raw path, so native ids ending in `/history` do not collide (ADR-0006,
  [addresses](../api/addresses.md)).
- **Did you mean.** `did_you_mean` is set only on the first page, only when the results are sparse
  (fewer than 5) or a query word matches no document. A correction that is a page's title is offered
  as it is (and when the commonest correction of one word makes no title, a rarer one that does is
  preferred: "alan turring" is "alan turing", not "alan turning"); any other only if at least 5
  documents (or as many as the query found, if fewer) hold every word of it. The corrector is the `SpellingCorrector` seam (`Services.speller`;
  `wsp_index.spelling.ReloadingSpeller` in the real backend).
- **Site scope.** When the index routes a query to a named site (`rfc 9110`), `scope` reports it
  and `total`/`facets` count the same scope as `hits`. `scope.fallback` means the site had nothing
  and the whole library was searched.
- **Search** is navigational when the query names one page (`rfc 9110`, `wikipedia Alan Turing`,
  `wsp://rfc/9110`): exact native id or exact title within a named site, no fuzzy matching
  (`wsp_api.search`). `highlights` are `[start, end)` code-point ranges into `snippet`.
- **Document HTML** is the original (ZIM) HTML with relative images rewritten to `/v1/assets/…` and
  relative links to `wsp://` addresses. It is untrusted: clients sanitize it.
- **The first page of an archive after a restart.** A ZIM read waits `zim_timeout_seconds` (15) and
  a route that reads the share `nas_timeout_seconds` (20); past either the answer is 503
  (`zim_unavailable`, `timeout`) with `Retry-After: 5`, and the Navigator asks for the page again by
  itself after 8 s, up to 15 times. An archive is opened in its worker once and kept open. After a
  start every current archive is opened in the background: the snapshot refresher opens each
  single-archive source's archive in turn (sources other sources render with first, then registry
  order), and one more thread opens every archive of each generation it has passed, largest first;
  so two opens at a time at most (on 2026-12-02 a 35 GB archive was still not open 30 minutes after
  the start). That opener follows a snapshot build, and the first one after a start takes minutes
  (ten on 2026-12-03), so the archives other sources render with (at most 4: Wikipedia, Wiktionary,
  Wikisource) are also opened at once from the snapshot kept on disk, one at a time, in a thread
  nothing waits for; the log has a line for each, `opened <source>/<generation> after the start in
  N s` (a warning, so that it shows), or why not. An open takes longer than either deadline (that day: about 80 s for the 119 GB
  Wikipedia, 25 s for a 1 GB Wiktionary), so in `GET /v1/documents/{doc_id}` the read of the page
  itself (from the document's own archive, or the one it is rendered from) waits up to
  `zim_cold_timeout_seconds` (120) for an archive that is not open yet. The page after the open is
  part of that time: the request keeps it, and its place, while it builds the page, as long as its
  reads of the archive are answered; it is given up on `nas_timeout_seconds` after the last read
  that was, and never later than the time given. (On 2026-12-03 the first request after a restart
  waited 49 s for the Wikipedia archive and was answered 503 exactly 20 s later: the page takes 87
  entry lookups in an archive nothing has read yet, 12 s of them measured on a quiet share.) A page
  of an archive that is open but unread is given the same once half of `nas_timeout_seconds` is
  gone and its reads are still answered. Past the page (links, other copies, parts) the route has
  `nas_timeout_seconds` again. A request for a page another request is already
  building waits the same way. One such wait per request, and half of `nas_workers` requests in one
  at a time (4 of the default 8; 1 of 2 or 3; none with a single worker, where the longer wait is
  off). A request over that, a stand-in's lookup, a page's link checks, its images, a search and
  every other route keep the usual deadlines; a request whose reader left gives its place back
  within a second (the route asks the connection every second: the server does not cancel the
  request of a reader who closed it); and the open goes on in the worker for the retry
  (`wsp_api.zimpool`, `wsp_api.offload.wait_for`). No longer wait is given while `/v1/health` says
  `storage: "unreachable"`, and one already given ends within a second of that: a share that is
  away opens nothing, and the answer is 503 at the usual deadline (at once for a request that waited
  for another's build of the same page: its only deadline was the wait). A wait cut so is logged
  once, and so is a look at the share that took over 10 s (it counts as unreachable meanwhile).
  `[api] zim_cold_timeout_seconds = 0` turns the longer wait off.

### Automation must mark itself

The API takes every request for the owner reading, unless it is under a polling prefix
(`/v1/health`, `/v1/system`, `/v1/events`, `/v1/changes`, `/v1/openapi.json`, `/favicon`). It then
touches `<state>/last-interactive`, and `tools/wsp-yield` freezes the background jobs (downloads,
the nightly index build, the orchestrator's steps) while that mark is younger than five minutes. A
script that calls the API without saying what it is therefore stops the library's own work for as
long as it runs (`wsp_core.activity`). Any automated client must do one of:

- send the header `X-Whisipedia-Probe: <name>` (any value; `curl -H 'X-Whisipedia-Probe: verify'`);
- put `whisipedia-probe` in its `User-Agent` (any case), when it can set no other header;
- for `wsp ... --url` or `WSP_API_URL` from a script: set `WSP_API_PROBE=1` in that script's
  environment. Never set it in `whisipedia.env` or a shell profile: the owner typing `wsp search`
  is the owner.

An unknown client still counts as reading. So that an unmarked script can be found,
`<state>/last-interactive.client` holds the `User-Agent` (80 characters, no path, no query) of the
client whose request last set the mark, and the freeze and thaw lines of `whisipedia-yield` print it
(`the owner is reading (last client: curl/8.5.0)`). The mark is set at most once in 30 seconds, so
this names the client that started the pause, not every client that kept it going.

## Security and offline guarantees

- `wsp serve` binds `127.0.0.1:8737` and refuses any non-loopback address unless `--allow-remote`
  is given.
- Every response carries `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'; …`,
  plus `nosniff`, `no-referrer` and same-origin COOP/CORP headers.
- The server checks the `Host` header against an allow-list (loopback names by default). This blocks
  DNS-rebinding attacks.
- CORS is off: the server never sends `Access-Control-*` headers.
- Swagger and ReDoc are disabled because they load assets from CDNs.
- FastAPI's built-in OpenTelemetry is switched off explicitly. Since 0.143 it is on by default, and
  `FASTAPI_OTEL_AUTO_CONFIGURE` could otherwise turn on exporters.
- `packages/wsp-api/tests/test_api_offline.py` calls every endpoint while `socket.connect`, `connect_ex` and
  `getaddrinfo` are wrapped, and fails if any non-loopback connection is attempted. The tests use an
  in-process transport (`wsp_api.inprocess.InProcessTransport`), so they also pass under
  `unshare -n`, where even loopback is down.

## SDK

```python
from wsp_sdk import WspClient

with WspClient() as wsp:  # http://127.0.0.1:8737
    for hit in wsp.iter_search("rfc about http caching"):
        print(hit.title, hit.address)
    for page in wsp.iter_changes(since=saved_cursor):
        ...
        saved_cursor = page.cursor
```

The SDK mirrors every endpoint, with iterators for paginated results, change-feed draining, SSE
following (`stream_changes`) and the Navigator resources (`portal`,
`directory`, `random`, `recent_changes`, `report_gap`). Errors are typed: `WspApiError`, `NotFoundError`
and `NotConfiguredError`.

The models in `wsp_sdk.models` are a mirror of `wsp_api.schemas`. Installing the SDK
(for example in Living) therefore does not pull in FastAPI, Starlette or wsp-core.
`test_sdk_models.py` compares the JSON schemas of the two sets, so drift fails CI. The SDK ignores
unknown fields, so a newer server never breaks an older client.

## CLI

```
wsp serve [--host 127.0.0.1] [--port 8737] [--static-dir navigator/dist] [--allow-remote]
wsp search <words…> [--source ID]… [--limit N] [--offset N] [--json]
wsp doc <doc_id> [--at GENERATION] [--json]
wsp sources [--json]
wsp changes [--since CURSOR] [--limit N] [--follow --max-seconds S] [--json]
wsp registry validate [--registry PATH] [--schema PATH]
wsp config show                       # merged config with secret-looking keys shown as ***

# operator commands (real library from config/; see wsp_cli.ops)
wsp ingest [--source ID] [--dry-run] [--offline] [--allow-mirror] [--json]
wsp index build [--source ID]         # refine sealed generations -> Parquet -> Tantivy + suggest (local disk)
wsp scrub [--budget-gb N]             # re-hash due files, repair ladder on findings
wsp drill [--kind KIND] [--source ID] # chaos drill on a sandboxed copy
wsp approve|reject <source> [<version>] [--note TEXT]
wsp resume <source>
wsp status                            # sources, generations, degraded, orchestrator queue
wsp index catalog [--source ID]       # rebuild the portal/directory/random catalog only (full scan;
                                      # index build patches a catalog for small changes, rescans weekly)
wsp index rank [--damping D] [--mix M] # PageRank static rank, suggest priors, featured articles
wsp index spell                       # "did you mean" vocabulary from the indexed text
wsp parity status                     # parity coverage of sealed generations
wsp proposals list|show|accept|reject # Curator proposals; accept edits registry/sources.yaml
wsp service install|status|uninstall  # systemd user units from deploy/systemd
wsp doctor [--quiet] [--require NAME] # readiness report (config, vault, index, disk, tools, key, ledger)
```

`wsp ingest` adopts complete bulk downloads from `<vault.root>/_incoming/<source>/<version>/` using
`_incoming/_plans/targets.json`: a file is complete when no `<name>.aria2` control file exists, its
size matches and it has settled; expected checksums come from the plan (or the Kiwix `.zim.sha256`
via the adapter). Complete versions are adopted by rename, sealed, signed, logged and promoted (never
over a newer generation), then README/CATALOG are regenerated. It is idempotent, resumable and never
deletes. `--dry-run` only reads.

Read commands go through the SDK. They use `--url` or `$WSP_API_URL` when set. Otherwise they run
the API in-process, without opening a socket.

The CLI uses argparse rather than Typer. The surface is small, argparse adds no dependencies (which
keeps the offline audit simple), and it type-checks cleanly under pyright strict.
