"""A condition only the owner can end is one standing alert for its cause, not an alert, a dead-job
report and a traceback for every source every day.

2026-11-28, read from the live state: 255 of 347 open alerts were one cause ("no Kiwix checksum
saved ... on the owner's daily manual page": Kiwix's hosts are closed to crawlers and the owner saves
each checksum by hand), 254 jobs a day died of it, each with a traceback in the journal."""

import contextlib
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from wsp_core.errors import OwnerActionRequiredError, RobotsDisallowedError
from wsp_core.model import SourceSpec
from wsp_orchestrator.clock import ManualClock
from wsp_orchestrator.jobs import JobKind, JobStatus
from wsp_orchestrator.orchestrator import Orchestrator
from wsp_orchestrator.testing import FakeWorld, make_settings, make_spec

T0 = datetime(2026, 11, 28, tzinfo=UTC)
FILES = {"data.bin": b"x" * 64}
KEY = "owner-action:kiwix-checksum"
STANDING = "Kiwix is closed to crawlers; the owner saves the checksum by hand."


def waits(source: str) -> OwnerActionRequiredError:
    return OwnerActionRequiredError(
        f"{source}: no Kiwix checksum saved for any listed file of {source}_all; it is on the owner's"
        " daily manual page",
        cause="kiwix-checksum",
        standing=STANDING,
    )


def build(
    tmp_path: Path, clock: ManualClock, sources: list[SourceSpec], world: FakeWorld | None = None
) -> tuple[Orchestrator, FakeWorld]:
    world = world or FakeWorld.build(tmp_path, clock, sources)
    settings = make_settings(tmp_path, scrub_slices=1)
    return Orchestrator(settings, world.wiring(), clock=clock, check_local=False), world


def block(world: FakeWorld, *sources: str) -> None:
    for source in sources:
        world.adapters[source].failures["discover"] = [waits(source)] * 1000


def alert(orch: Orchestrator, key: str = KEY) -> dict[str, Any]:
    [row] = [dict(r) for r in orch.store.open_alerts() if r["key"] == key]
    return row


def a_day(orch: Orchestrator, clock: ManualClock, hours: int = 25) -> None:
    for _ in range(hours):
        clock.advance(timedelta(hours=1))
        orch.run_pending()
        orch.watchdog()


def test_owner_action_failures_share_one_alert_that_lists_its_sources(tmp_path: Path) -> None:
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a"), make_spec("kiwix-b"), make_spec("other")])
    block(world, "kiwix-a", "kiwix-b")
    world.adapters["other"].add_release("2026-10-01", FILES)
    orch.start()
    orch.run_pending()
    keys = orch.alerter.open_keys()
    assert [k for k in keys if k.startswith(("owner-action:", "job-dead:"))] == [KEY]
    row = alert(orch)
    assert row["severity"] == "warning"
    assert row["message"] == (
        f"2 source(s) wait for the owner (kiwix-checksum). {STANDING} Waiting: kiwix-a, kiwix-b."
    )
    data = json.loads(row["data_json"])
    assert data["sources"] == ["kiwix-a", "kiwix-b"]
    assert data["members"] == [
        "discover:kiwix-a",
        "discover:kiwix-b",
        "health_probe:kiwix-a",
        "health_probe:kiwix-b",
    ]
    assert world.sink.alert_keys().count(KEY) == 1, "delivered once, with its first member"
    # Day after day the same jobs die of it again: the same alert, not raised again, not rewritten.
    a_day(orch, clock)
    a_day(orch, clock)
    again = alert(orch)
    assert (again["raised_at"], again["message"]) == (row["raised_at"], row["message"])
    assert world.sink.alert_keys().count(KEY) == 1
    assert not [k for k in orch.alerter.open_keys() if k.startswith("job-dead:")]
    assert len(orch.queue.jobs(status=JobStatus.DEAD, kind=JobKind.DISCOVER)) == 6, "tried once a day each"


def test_an_owner_action_failure_logs_one_line_a_day_and_no_traceback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a"), make_spec("kiwix-b")])
    block(world, "kiwix-a", "kiwix-b")
    world.adapters["kiwix-b"].failures["discover"][:0] = [RobotsDisallowedError("https://x/: disallowed")]
    caplog.set_level(logging.DEBUG, logger="wsp.orchestrator")
    orch.start()
    orch.run_pending()

    def said(level: int, msg: str, key: str) -> list[logging.LogRecord]:
        return [
            r
            for r in caplog.records
            if r.levelno == level and r.getMessage() == msg and getattr(r, "fields", {}).get("key") == key
        ]

    # Both of kiwix-a's jobs (discover and its health probe) died of it: one line for the source.
    assert len(said(logging.INFO, "job waits for the owner", "kiwix-a")) == 1
    assert not said(logging.ERROR, "job failed", "kiwix-a")
    assert not [r for r in caplog.records if r.exc_info and getattr(r, "fields", {}).get("key") == "kiwix-a"]
    # Any other failure is an error with its traceback, as it was.
    [failed] = said(logging.ERROR, "job failed", "kiwix-b")
    assert failed.exc_info is not None
    a_day(orch, clock, hours=20)
    assert len(said(logging.INFO, "job waits for the owner", "kiwix-a")) == 1, "not twice within a day"
    a_day(orch, clock, hours=10)
    assert len(said(logging.INFO, "job waits for the owner", "kiwix-a")) == 2, "once more the next day"


def test_the_old_per_job_alert_is_resolved_when_the_grouped_one_takes_over(tmp_path: Path) -> None:
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a")])
    block(world, "kiwix-a")
    for kind in ("discover", "health_probe"):
        orch.store.open_alert(
            f"job-dead:{kind}:kiwix-a",
            "warning",
            f"{kind} kiwix-a failed permanently: no Kiwix checksum saved; not tried again before 2026-11-16",
            {},
            T0 - timedelta(days=13),
        )
    orch.start()
    orch.run_pending()
    assert [k for k in orch.alerter.open_keys() if k.startswith(("owner-action:", "job-dead:"))] == [KEY]


def test_a_job_that_succeeds_leaves_the_group_and_the_last_one_resolves_it(tmp_path: Path) -> None:
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a"), make_spec("kiwix-b")])
    block(world, "kiwix-a", "kiwix-b")
    orch.start()
    orch.run_pending()
    raised = alert(orch)["raised_at"]
    world.adapters["kiwix-a"].failures["discover"].clear()  # the owner saved kiwix-a's checksum
    world.adapters["kiwix-a"].add_release("2026-10-01", FILES)
    a_day(orch, clock)
    row = alert(orch)
    assert row["message"] == f"1 source(s) wait for the owner (kiwix-checksum). {STANDING} Waiting: kiwix-b."
    assert row["raised_at"] == raised, "the same alert, as old as the condition"
    assert world.vault.current("kiwix-a") is not None
    world.adapters["kiwix-b"].failures["discover"].clear()
    world.adapters["kiwix-b"].add_release("2026-10-01", FILES)
    a_day(orch, clock)
    assert KEY not in orch.alerter.open_keys()
    assert world.sink.alert_keys().count(KEY) == 1
    # The condition comes back for one source: a new alert, delivered again.
    block(world, "kiwix-b")
    for _ in range(40):
        a_day(orch, clock)
        if KEY in orch.alerter.open_keys():
            break
    assert alert(orch)["raised_at"] > raised
    assert world.sink.alert_keys().count(KEY) == 2


def test_another_failure_of_a_waiting_source_raises_its_own_alert(tmp_path: Path) -> None:
    """The standing condition must not swallow a new problem of one of its sources."""
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a"), make_spec("kiwix-b")])
    block(world, "kiwix-a", "kiwix-b")
    orch.start()
    orch.run_pending()
    refused = RobotsDisallowedError("https://mirror.example/kiwix-b: disallowed by mirror.example/robots.txt")
    world.adapters["kiwix-b"].failures["discover"] = [refused] * 1000
    a_day(orch, clock)
    keys = orch.alerter.open_keys()
    assert "job-dead:discover:kiwix-b" in keys
    assert "job-dead:health_probe:kiwix-b" in keys
    assert "disallowed by mirror.example/robots.txt" in alert(orch, "job-dead:discover:kiwix-b")["message"]
    assert alert(orch)["message"].endswith("Waiting: kiwix-a.")
    assert "job-dead:discover:kiwix-a" not in keys
    # Back to waiting for the owner: its own alert ends, and it is on the list again.
    block(world, "kiwix-b")
    a_day(orch, clock)
    assert not [k for k in orch.alerter.open_keys() if k.startswith("job-dead:")]
    assert alert(orch)["message"].endswith("Waiting: kiwix-a, kiwix-b.")


def test_a_dead_jobs_alert_says_what_it_died_of_last(tmp_path: Path) -> None:
    """A raise on an open key changed nothing: 126 alerts read "not tried again before 2026-11-16"
    on 11-28, and an alert kept the error of the first day whatever the job died of since."""
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("src")])
    world.adapters["src"].failures["discover"] = [
        RobotsDisallowedError("https://x/a: disallowed by robots")
    ] * 2
    world.adapters["src"].failures["discover"] += [RobotsDisallowedError("https://x/b: host moved")] * 1000
    orch.start()
    orch.run_pending()
    first = alert(orch, "job-dead:discover:src")
    assert first["message"] == (
        "discover src failed permanently: https://x/a: disallowed by robots; it is tried again every 24 h"
    )
    a_day(orch, clock)
    a_day(orch, clock)
    later = alert(orch, "job-dead:discover:src")
    assert "https://x/b: host moved" in later["message"]
    assert later["raised_at"] == first["raised_at"]


def test_the_group_survives_a_restart_and_forgets_a_source_that_is_no_longer_tried(tmp_path: Path) -> None:
    clock = ManualClock(T0)
    specs = [make_spec("kiwix-a"), make_spec("kiwix-b"), make_spec("kiwix-gone")]
    orch, world = build(tmp_path, clock, specs)
    block(world, "kiwix-a", "kiwix-b", "kiwix-gone")
    orch.start()
    orch.run_pending()
    assert alert(orch)["message"].endswith("Waiting: kiwix-a, kiwix-b, kiwix-gone.")
    orch.close()
    # A new daemon, and kiwix-gone has left the registry: nothing runs for it any more.
    world2 = FakeWorld.build(tmp_path, clock, specs[:2])
    block(world2, "kiwix-b")
    world2.adapters["kiwix-a"].add_release("2026-10-01", FILES)
    again, _ = build(tmp_path, clock, specs[:2], world2)
    again.start()
    assert alert(again)["message"].endswith("Waiting: kiwix-a, kiwix-b, kiwix-gone."), "read back at start"
    a_day(again, clock)
    assert alert(again)["message"].endswith("Waiting: kiwix-b, kiwix-gone."), "kiwix-a went through"
    for _ in range(3):
        a_day(again, clock)
    assert alert(again)["message"].endswith("Waiting: kiwix-b."), "not tried for three days: off the list"


def test_the_dead_row_still_holds_the_job_for_a_day(tmp_path: Path) -> None:
    """The hold of 2026-11-04 (no retry storm) is the dead row's: it stays."""
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a")])
    block(world, "kiwix-a")
    orch.start()
    orch.run_pending()
    for kind in (JobKind.DISCOVER, JobKind.HEALTH_PROBE):
        [dead] = orch.queue.jobs(status=JobStatus.DEAD, kind=kind)
        assert dead.attempts == 1
        assert orch.queue.held_until(kind, "kiwix-a") == T0 + timedelta(days=1)
    for _ in range(23):
        clock.advance(timedelta(hours=1))
        orch.run_pending()
    assert len(orch.queue.jobs(kind=JobKind.DISCOVER)) == 1
    assert len(orch.queue.jobs(kind=JobKind.HEALTH_PROBE)) == 1


def test_a_failed_alert_write_is_made_again_and_the_old_alert_stays_until_then(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list is kept in memory and written to the alert. A write that fails (the database busy)
    must not leave a waiting source in no alert at all: its own alert stays until the alert of the
    cause names it, and the watchdog writes what is still unsaid."""
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a"), make_spec("kiwix-b")])
    block(world, "kiwix-a")
    orch.start()
    orch.run_pending()
    assert alert(orch)["message"].endswith("Waiting: kiwix-a.")
    orch.store.open_alert("job-dead:discover:kiwix-b", "warning", "an older failure", {}, T0)
    block(world, "kiwix-b")
    refresh = orch.alerter.refresh
    broken = [True]

    def failing(*args: Any, **kwargs: Any) -> bool:
        if broken[0]:
            raise OSError("database is locked")
        return refresh(*args, **kwargs)

    execute = orch.execute

    def as_a_job_thread(job: Any) -> None:  # the daemon runs each job in a thread that logs what escapes
        with contextlib.suppress(OSError):
            execute(job)

    monkeypatch.setattr(orch.alerter, "refresh", failing)
    monkeypatch.setattr(orch, "execute", as_a_job_thread)
    for _ in range(25):
        clock.advance(timedelta(hours=1))
        orch.run_pending()
    assert alert(orch)["message"].endswith("Waiting: kiwix-a."), "the write failed"
    assert "job-dead:discover:kiwix-b" in orch.alerter.open_keys(), "so its own alert is still there"
    broken[0] = False
    orch.watchdog()
    assert alert(orch)["message"].endswith("Waiting: kiwix-a, kiwix-b.")
    a_day(orch, clock)
    a_day(orch, clock)
    assert not [k for k in orch.alerter.open_keys() if k.startswith("job-dead:")]


def test_a_source_still_scheduled_stays_on_the_list_however_long_nothing_runs(tmp_path: Path) -> None:
    """Time alone takes nobody off the list: with the queue standing still for days (the NAS away,
    every worker busy) each source still waits, and the alert must not close and open again."""
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a")])
    block(world, "kiwix-a")
    orch.start()
    orch.run_pending()
    raised = alert(orch)["raised_at"]
    for _ in range(10):  # ten days in which no job is run, only the watchdog
        clock.advance(timedelta(days=1))
        orch.watchdog()
    assert alert(orch)["raised_at"] == raised
    assert world.sink.alert_keys().count(KEY) == 1


def test_an_alert_whose_members_cannot_be_read_does_not_stop_the_start(tmp_path: Path) -> None:
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a")])
    for key, data in (
        ("owner-action:by-hand", {"members": "discover:kiwix-a"}),  # a string, not a list
        ("owner-action:odd", {"members": ["no-colon", 7, "discover:kiwix-a"]}),
        ("owner-action:none", {}),
    ):
        orch.store.open_alert(key, "warning", "written by hand", data, T0)
    block(world, "kiwix-a")
    orch.start()
    keys = orch.alerter.open_keys()
    assert "owner-action:by-hand" not in keys, "it names nobody: closed"
    assert "owner-action:none" not in keys
    assert "owner-action:odd" in keys, "its one readable member is kept"
    orch.run_pending()
    assert alert(orch)["message"].endswith("Waiting: kiwix-a.")


def test_an_acknowledgement_of_the_group_ends_when_a_source_joins(tmp_path: Path) -> None:
    """One acknowledgement covers every source on the list, and only that list."""
    from wsp_orchestrator.alerts import ack_state

    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a"), make_spec("kiwix-b")])
    world.adapters["kiwix-b"].add_release("2026-10-01", FILES)
    block(world, "kiwix-a")
    orch.start()
    orch.run_pending()
    now = clock.now()
    assert orch.store.ack_alerts(key=KEY, prefix=None, until=now + timedelta(days=60), note="known", now=now)
    a_day(orch, clock)
    assert ack_state(alert(orch), clock.now()) == "active", "the same list, day after day"
    block(world, "kiwix-b")
    for _ in range(40):
        a_day(orch, clock)
        if "kiwix-b" in alert(orch)["message"]:
            break
    assert alert(orch)["message"].endswith("Waiting: kiwix-a, kiwix-b.")
    assert ack_state(alert(orch), clock.now()) == "changed"


def test_a_source_that_waits_for_another_cause_leaves_the_first_list(tmp_path: Path) -> None:
    """Each cause has its own alert, and a source is on the list of what stops it now, not also on
    the list of what stopped it last week (it stayed there for as long as it was scheduled)."""
    clock = ManualClock(T0)
    orch, world = build(tmp_path, clock, [make_spec("kiwix-a"), make_spec("kiwix-b")])
    block(world, "kiwix-a", "kiwix-b")
    orch.start()
    orch.run_pending()
    assert alert(orch)["message"].endswith("Waiting: kiwix-a, kiwix-b.")
    by_hand = OwnerActionRequiredError(
        "kiwix-b: the file is to be fetched by hand", cause="manual-file", standing="A file to fetch."
    )
    world.adapters["kiwix-b"].failures["discover"] = [by_hand] * 1000
    a_day(orch, clock)
    assert alert(orch)["message"].endswith("Waiting: kiwix-a.")
    other = alert(orch, "owner-action:manual-file")
    assert (
        other["message"] == "1 source(s) wait for the owner (manual-file). A file to fetch. Waiting: kiwix-b."
    )
    assert world.sink.alert_keys().count("owner-action:manual-file") == 1, "a new cause is a new alert"
    assert not [k for k in orch.alerter.open_keys() if k.startswith("job-dead:")]
    # The last source of a cause that goes over to another one closes the first alert.
    world.adapters["kiwix-a"].failures["discover"] = [by_hand] * 1000
    a_day(orch, clock)
    assert KEY not in orch.alerter.open_keys()
    assert alert(orch, "owner-action:manual-file")["message"].endswith("Waiting: kiwix-a, kiwix-b.")
