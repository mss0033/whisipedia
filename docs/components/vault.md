# Vault (`packages/wsp-vault`)

Write-once golden storage and its Warden: PLAN §7 (layout), §8 (integrity, scrub, repair, ledger, drills), ADR-0002 (NAS over `soft` SMB).

## Layout

```
<root>/
├── README.txt  CATALOG.html  CATALOG.csv      wsp_vault.docs.write_library_docs
├── library/<domain>/<source_id>/
│   ├── README.txt  CURRENT.txt                 CURRENT.txt = generation id + LF
│   └── <generation_id>/                        sealed, files chmod 0444
│       ├── upstream/…  parity/  (PARITY.json + .sig, set-00001/…)
│       ├── MANIFEST.json  MANIFEST.json.sig
│       ├── PROVENANCE.json(.sig)  PROMOTION.json(.sig)   signed attestations (ADR-0009)
│       └── DEGRADED.txt                        only if repair failed
├── staging/<domain>/<source_id>/<generation_id>/   being assembled; sealing = one dir rename
├── quarantine/…                                damaged files moved aside, never deleted
├── pruned/<domain>/<source_id>/<gen>.<ts>/     retired by retention (Warden.prune); owner empties it
├── parity-staging/<domain>/<source_id>/<gen>/  parity sets being created (renamed into the generation)
├── ledger/YYYY-MM-DD.jsonl                     hash-chained events, signed daily checkpoint
└── keys/<key_id>-<fingerprint>.pub             public keys only
```

`<domain>` comes from the registry (`domains_from_specs`); a source that already has a directory keeps it.

## Guarantees

- **Atomic, verified writes.** `*.partial` → fsync → drop page cache → read back and re-hash → rename. `EIO`/timeouts are retried with backoff. A rename never replaces an existing file, except pointer files (`CURRENT.txt`) and docs.
- **One read pass** computes size, SHA-256, BLAKE3 and any upstream algorithm hashlib supports (md5, sha1, …). Upstream checksums are checked during ingest.
- **Adoption.** `FileVault.adopt()` hashes a file that is already on the vault filesystem (e.g. `<root>/_incoming/`), checks it, then `rename`s it into staging. Nothing is copied.
- **Deterministic, signed manifests.** Every file has its path, size, sha256, blake3, role and upstream checksums. Signed with `SshSigner` (`ssh-keygen -Y`, namespace `whisipedia-manifest`) or `Ed25519Signer`.
- **Promotion** requires a valid signature and no `DEGRADED.txt`.
- **Ledger.** Supports a single writer only, with no locking. Appends are fsynced and read back. `verify()` replays the whole chain and checks every checkpoint signature.
- **Ports.** `FileVault` implements `Vault` (stage, ingest with `upstream`/`expected`, adopt, seal, promote) and the separate `Warden` port (`manifest`, `mark_degraded`, `prune`), ADR-0005. `<domain>` is `SourceSpec.vault_domain`.
- **Nothing is deleted.** The only exceptions are our own temporaries and the staging record.

## Parity after sealing (`ParityKeeper`, `paritymeta`)

The data manifest is never rewritten, so parity created after sealing (new generations and the
backfill of old ones) has its own signed sidecar `parity/PARITY.json` (+ `.sig`, same signer), bound
to the manifest by its BLAKE3. Data files are grouped into par2 recovery sets (`set-00001/…`, at most
`max_set_files` files or `max_set_bytes`; a bigger file is a set alone), each created with
`par2 create` at low priority (`nice`/`ionice`) into local scratch, then copied with verified atomic
writes into `parity-staging/`; progress is kept on local disk, so a crash loses one set. When all
sets exist, the sidecar is written and the directory is renamed into the generation in one step.
Data is verified against the manifest before encoding (skipped for files the scrub verified within
its cycle). The scrubber verifies every listed parity file and the sidecar signature; the repair
ladder's first rung repairs from the sets that hold a damaged file; damaged parity is never
"repaired" but quarantined (`ParityKeeper.invalidate`) and created again. Parity listed in
`MANIFEST.json` (made while sealing) keeps working as before.

`JsonlLedger.verify(recent_days=N)` checks only the newest day files, anchored on the signed
checkpoint before them (used by `wsp doctor`); the default is the full replay.

## Attestations (`wsp_vault.attest`, ADR-0009)

`PROVENANCE.json` (where every byte came from: URLs, redirects, TLS peers, mirrors and byte ranges,
checksum channels, origin verdicts) and `PROMOTION.json` (the pre-promotion report: checks, verdict,
the owner's decision) sit next to the manifest. Each is canonical JSON naming its generation, bound
to the manifest by BLAKE3 and signed by the vault signer, with its own `.sig`, like the parity
sidecar. `write_attestation` is idempotent; provenance is write-once, the promotion report may be
replaced (a held release the owner approves); every write is a `vault.attest` ledger event. The
names are reserved (nothing can be ingested over them). The scrub verifies their signatures and
reports a bad one as a finding; it is evidence and is never re-signed or "repaired".

## Being a good neighbour; stopping promptly

* The scrub and the parity keeper take `should_stop` (daemon shutdown: an `Interrupted` raised from
  inside the paced read ends a multi-GB hash within ~0.25 s; the file stays due) and `should_pause`
  (the API touched `<state_dir>/last-interactive` within `vault.yield_to_interactive_seconds`, 300:
  work waits between files and between parity sets).
* The scrub's memory does not follow the size of the vault: its inventory (the files of every
  generation and what each must hash to) is in `scrub.sqlite` (`inventory`, `inventories`,
  `known_extra`; about 320 MB a million files beside the 280 MB of the per-file history, 600 MB in
  all, local disk), one generation's manifest is in the process at a time, and the due files are read
  a page at a time. A new process reads again only the documents whose `(mtime, size)` changed, and
  asks the vault for the ids of the sealed generations only (`FileVault.sealed_ids`: `generations()`
  read every manifest for that list, 270 MB a run at a million files). Measured at 1,001,800 files in
  403 generations: a run that finds its inventory adds 5 MB to the process; the run that writes it
  (the first one, and each generation once a cycle) peaks 180 MB higher, most of it the vault's
  manifest cache (64 MB of manifest text), which stays. The state file is an unsigned copy: a file that does not
  match its row is compared with the signed manifest, read again, before a finding is reported. A
  shutdown also ends the inventory between two generations (2026-12-02: the inventory of 1,035,511
  files was 1.5 GB of objects in the orchestrator, which sat throttled over its `MemoryHigh`).
* `Par2Parity` runs par2 under `nice -n 19 ionice -c 3` with `-t<vault.parity_threads>` (default 2)
  and `-m<vault.parity_memory_mb>` (256), in its own process group that is killed on shutdown.

## Scrub, repair, drill

```python
from wsp_vault.scrub import Scrubber
from wsp_vault.repair import RepairLadder

scrub = Scrubber(vault, Path("/local/state/scrub.sqlite"), bytes_per_sec=200e6, ledger=ledger)
report = scrub.run(max_bytes=500 * 2**30)  # resumable; call repeatedly (e.g. nightly)
# each run logs one line, "scrub run" (logger wsp.vault.scrub: files, bytes, findings, complete, seconds)
RepairLadder(
    vault, ledger, parity=Par2Parity(), mirror_root=second_copy, refetch=adapter_refetch
).repair_findings(report.findings)
```

- **Scrub state** is kept in SQLite on local disk; the constructor refuses a path inside the vault. Files are due when never checked, when they failed last time, or after 30 days.
- **Repair ladder:** par2 → mirror (same layout under `mirror_root`) → re-fetch (must match the manifest) → `DEGRADED.txt`. If the degraded generation was current, `CURRENT.txt` is rolled back to the newest good generation. Every rung writes a ledger event. A bad manifest signature can only be restored from the mirror.
- **Drill:**
  ```python
  run_drill(vault, source_id, generation_id, workdir, DrillKind.BIT_FLIP, ledger=ledger)
  ```
  It copies the generation into `workdir`, injects the fault (bit flip, truncation, deletion, bad signature or interrupted promotion), and asserts that scrub detects it and the ladder repairs it. The real vault serves as the second copy. A `drill.result` event is recorded.
