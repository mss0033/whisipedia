# Alerts: reading them, setting one aside

Alerts live in the orchestrator's state database. Three views show them:

| Command | Shows |
|---|---|
| `wsp alerts digest` | The morning report (also a Windows notification): new alerts, then everything still open. |
| `wsp alerts list` | Every open alert, oldest first, with its age in days. `--all` adds the acknowledged ones. |
| `wsp doctor` | "Orchestrator state": FAIL with any critical alert, WARN with a warning nobody acknowledged, else OK. |

An alert stays in the digest every day until it is resolved. Critical alerts and alerts whose
acknowledgement ended are listed first and are never cut from the report.

## Setting a known alert aside

```
wsp alerts ack KEY --until 2027-01-15 --note "why"
wsp alerts ack --prefix no-checksums: --until 2027-01-15 --note "why"
wsp alerts unack KEY
```

An acknowledged alert leaves the counts and the lines of the digest and no longer sets `wsp doctor`
to WARN. It is still open, `wsp alerts list --all` shows it, and the digest says how many there are.

What an acknowledgement can never do:

- **Hide a critical alert.** A critical alert cannot be acknowledged, and an acknowledged alert
  that becomes critical is shown again at once.
- **Hide a change.** You acknowledge the alert as it reads at that moment. It is shown again when
  its text changes, when it becomes more severe, or when it is resolved and raised again (a
  problem that was fixed and came back).
- **Last.** At most 90 days; `--until` is required. When the date passes the alert is back.

When an acknowledgement ends, the digest names the alert under `[ack ended: ...]` every day until
you resolve it or acknowledge it again.

A prefix must name a whole kind of key, with its `:` (`lane:`, `lane:lane-govinfo:`). The command
prints each alert it acknowledged with its text; read that list.

## One alert for one cause: `owner-action:<cause>`

Some conditions only the owner can end, and the same one holds up many sources. They are one
alert for the cause, listing every source that waits, kept up to date in place. Its age is the age
of the condition. Today there is one such cause:

- `owner-action:kiwix-checksum`: Kiwix's own hosts are closed to crawlers by robots.txt, so a ZIM
  is taken from an official mirror only against Kiwix's own `.sha256`, which you save by hand from
  the daily manual page ([Downloading by hand](manual-downloads.md)). A source leaves the list when
  its checksum is saved and its next discovery goes through.

One acknowledgement of this alert covers every source on its list. Because the list is in the
alert's text, the acknowledgement ends when a source joins or leaves, and the alert is shown again
with the new list.

A source on the list that fails for another reason (the mirror refuses, a file is missing) gets
its own `job-dead:` alert as any source does, and leaves the list until it waits for you again.

In the journal such a job is one line a source a day, `job waits for the owner`, with no
traceback. The job still ends as `dead` in the queue: that row is what keeps it from being tried
again before the next day.
