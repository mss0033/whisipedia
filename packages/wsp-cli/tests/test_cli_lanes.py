"""tools/lanes/lane-run.sh against a scripted fake ``wsp`` (audit 2026-10-12 C1, H2, M5, M6).

The fake answers each ``collections fetch`` and ``ingest`` with the next exit code of its script and
records every call, so each test states which fetch and ingest outcomes make an item done.
"""

from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest
from test_cli_autonomy import ROOT

LANE = ROOT / "tools" / "lanes" / "lane-run.sh"

FAKE_WSP = """#!/bin/sh
# fake wsp: pops the next exit code for this command from $FAKE/<command>.codes
echo "$*" >> "$FAKE/calls"
case $1 in collections) kind=fetch ;; ingest) kind=ingest ;; *) exit 99 ;; esac
if [ "$2" = given-up ]; then cat "$FAKE/given-up" 2>/dev/null; exit 0; fi  # the refresh's due list
code=$(head -n 1 "$FAKE/$kind.codes")
tail -n +2 "$FAKE/$kind.codes" > "$FAKE/$kind.rest" && mv "$FAKE/$kind.rest" "$FAKE/$kind.codes"
if [ "$code" = hang ]; then
  trap 'echo "$kind got TERM" >> "$FAKE/calls"; exit 143' TERM
  echo started > "$FAKE/hanging"
  while :; do sleep 0.1; done
fi
case $code in *:*) echo "${code#*:}"; code=${code%%:*} ;; esac  # "CODE:LINE" also prints LINE
exit "${code:-98}"
"""

ING = "--max-seconds 3600 --wait 21600"  # every lane ingest: a time slice, then a queued wait for the lock


FAKE_ALERTS = """#!/bin/sh
# fake alert command: records `alerts raise|resolve ...` in $FAKE/alerts
printf '%s\\n' "$*" >> "$FAKE/alerts"
"""


class Lane:
    def __init__(self, tmp_path: Path) -> None:
        self.fake = tmp_path / "fake"
        self.fake.mkdir()
        self.state = tmp_path / "state"
        wsp = self.fake / "wsp"
        wsp.write_text(FAKE_WSP)
        wsp.chmod(0o755)
        alerts = self.fake / "alerts-cmd"
        alerts.write_text(FAKE_ALERTS)
        alerts.chmod(0o755)
        self.env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "FAKE": str(self.fake),
            "WSP": str(wsp),
            "LANE_ALERT_CMD": str(alerts),
            "WSP_LANE_STATE": str(self.state),
            "LANE_LISTING_WAIT": "0",
            "LANE_PARTIAL_WAIT": "0",
            "LANE_BUSY_WAIT": "0",
            "LANE_ROUNDS": "1",  # one pass, unless a test asks for more
            "LANE_ROUND_WAIT": "0",
        }

    def script(self, fetch: list[int | str], ingest: list[int | str]) -> None:
        (self.fake / "fetch.codes").write_text("".join(f"{c}\n" for c in fetch))
        (self.fake / "ingest.codes").write_text("".join(f"{c}\n" for c in ingest))

    def run(self, *items: str, source: str = "-", **env: str) -> int:
        argv = [str(LANE), "lane-t", source, *items]
        done = subprocess.run(argv, env={**self.env, **env}, capture_output=True, text=True, timeout=60)
        return done.returncode

    def calls(self) -> list[str]:
        path = self.fake / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def alerts(self) -> list[str]:
        path = self.fake / "alerts"
        return path.read_text().splitlines() if path.exists() else []

    def done(self) -> list[str]:
        return (self.state / "lane-t.done").read_text().split()

    def cycle(self, item: str) -> str:
        lines = [ln.split() for ln in (self.state / "lane-t.cycles").read_text().splitlines()]
        return [c for i, c in lines if i == item][-1]


@pytest.fixture
def lane(tmp_path: Path) -> Lane:
    return Lane(tmp_path)


def test_complete_fetch_and_ingest_of_this_cycle_is_done(lane: Lane) -> None:
    lane.script(fetch=[0], ingest=[0])
    assert lane.run("neets") == 0
    assert lane.done() == ["neets"]
    cyc = lane.cycle("neets")
    assert lane.calls() == [
        f"collections fetch --source neets --version {cyc}",
        # this cycle only, never the whole source
        f"ingest --max-seconds 3600 --wait 21600 --source neets --version {cyc}",
    ]
    lane.script(fetch=[], ingest=[])
    assert lane.run("neets") == 0  # done items are skipped
    assert len(lane.calls()) == 2


@pytest.mark.parametrize("code", [1, 2, 137, 143])
def test_a_crashed_refused_or_killed_fetch_is_never_done_nor_ingested(lane: Lane, code: int) -> None:
    lane.script(fetch=[code], ingest=[0])
    assert lane.run("borden-institute") == 1
    assert lane.done() == []
    assert [c.split()[0] for c in lane.calls()] == ["collections"], "nothing ingested"


def test_nothing_new_is_done_when_nothing_was_planned(lane: Lane) -> None:
    lane.script(fetch=[8], ingest=[8])
    assert lane.run("neets") == 0
    assert lane.done() == ["neets"]


def test_a_complete_fetch_whose_ingest_finds_no_plan_is_not_done(lane: Lane) -> None:
    lane.script(fetch=[0], ingest=[8])  # the fetch said it wrote a plan: where is it?
    assert lane.run("neets") == 1
    assert lane.done() == []


def test_a_partial_fetch_is_ingested_then_fetched_again_in_a_new_cycle(lane: Lane) -> None:
    lane.script(fetch=[6, 0], ingest=[0, 0])
    assert lane.run("b0001", source="cia-reading-room") == 0
    first = lane.calls()[0].split("--version ")[1]
    assert lane.calls() == [
        f"collections fetch --source cia-reading-room --partition b0001 --version {first}",
        f"ingest {ING} --source cia-reading-room --partition b0001 --version {first}",
        f"collections fetch --source cia-reading-room --partition b0001 --version {first}r2",
        f"ingest {ING} --source cia-reading-room --partition b0001 --version {first}r2",
    ]
    assert lane.done() == ["b0001"]
    assert lane.cycle("b0001") == f"{first}r2"


def test_a_sealed_cycle_is_followed_to_the_one_the_fetch_used(lane: Lane) -> None:
    # The fetch moves off a sealed cycle by itself and says so; the ingest must name the version fetched.
    lane.script(
        fetch=["0:cia-reading-room: 2026-10-12.b0001 is already sealed; fetching as 2026-10-12r2.b0001"],
        ingest=[0],
    )
    assert lane.run("b0001", source="cia-reading-room") == 0
    assert lane.calls()[-1].endswith("--partition b0001 --version 2026-10-12r2")
    assert lane.cycle("b0001") == "2026-10-12r2"
    assert lane.done() == ["b0001"]


def test_an_earlier_fetch_awaiting_ingest_is_ingested_by_name_first(lane: Lane) -> None:
    waiting = (
        "cia-reading-room: fetched but not ingested yet: 2026-10-01.b0001; "
        "run `wsp ingest --source cia-reading-room` first (nothing fetched)"
    )
    lane.script(fetch=[f"5:{waiting}", 0], ingest=[0, 0])
    assert lane.run("b0001", source="cia-reading-room") == 0
    calls = lane.calls()
    assert calls[1] == f"ingest {ING} --source cia-reading-room --partition b0001 --version 2026-10-01"
    assert calls[2].startswith("collections fetch --source cia-reading-room --partition b0001")
    assert lane.done() == ["b0001"]


def test_downloads_that_keep_failing_leave_the_item_for_later(lane: Lane) -> None:
    lane.script(fetch=[6, 6, 6], ingest=[0, 8, 8])
    assert lane.run("uk-resilience-guidance", LANE_PARTIAL_TRIES="3") == 1
    assert lane.done() == []
    cycles = [c.split("--version ")[1] for c in lane.calls() if c.startswith("collections")]
    base = cycles[0]
    assert cycles == [base, f"{base}r2", f"{base}r2"], "a new cycle only after one was sealed"


GIVEN_UP = "failed for good: 2 document(s), listed in /w/usmc-mcpel/failed-for-good.json"


def test_a_cycle_whose_only_failures_failed_for_good_is_done_and_the_owner_told(lane: Lane) -> None:
    """2026-11-09: USMC MCPEL (two archive.org files refused, 401 and 403, on every run) sealed r2,
    r3, ... and was never done. The fetch's second partial with the same failures is complete (exit 8,
    `failed for good`); the item is done, and an info alert names the documents' ledger."""
    lane.script(fetch=[6, f"8:{GIVEN_UP}"], ingest=[0, 8])
    assert lane.run("usmc-mcpel") == 0
    assert lane.done() == ["usmc-mcpel"]
    cycles = [c.split("--version ")[1] for c in lane.calls() if c.startswith("collections")]
    assert cycles == [cycles[0], f"{cycles[0]}r2"]  # no r3
    alerts = lane.alerts()
    assert "alerts resolve --key lane:lane-t:usmc-mcpel" in alerts
    info = [a for a in alerts if a.startswith("alerts raise --key failed-for-good:usmc-mcpel ")]
    assert len(info) == 1
    assert "--severity info" in info[0]
    assert "2 document(s), listed in /w/usmc-mcpel/failed-for-good.json" in info[0]
    log = (lane.state / "lane-t.log").read_text()
    assert f"usmc-mcpel: {GIVEN_UP}" in log


def test_failed_for_good_reaches_the_owner_when_a_later_run_finishes_the_ingest(lane: Lane) -> None:
    """The ingest waited past the lane's patience (exit 3); the next run ingests without fetching."""
    lane.script(fetch=[f"8:{GIVEN_UP}"], ingest=[3])
    assert lane.run("usmc-mcpel", LANE_BUSY_TRIES="1") == 1
    assert not [a for a in lane.alerts() if "raise --key failed-for-good" in a]
    lane.script(fetch=[], ingest=[8])
    assert lane.run("usmc-mcpel") == 0
    assert lane.done() == ["usmc-mcpel"]
    info = [a for a in lane.alerts() if a.startswith("alerts raise --key failed-for-good:usmc-mcpel ")]
    assert len(info) == 1
    assert "2 document(s), listed in /w/usmc-mcpel/failed-for-good.json" in info[0]


def test_failed_for_good_beside_other_failures_is_still_partial_and_tells_no_one(lane: Lane) -> None:
    lane.script(fetch=[f"6:{GIVEN_UP}", 6], ingest=[0, 8])
    assert lane.run("crs-reports", LANE_PARTIAL_TRIES="2") == 1
    assert lane.done() == []
    assert not [a for a in lane.alerts() if "raise --key failed-for-good" in a]
    lane.script(fetch=[0], ingest=[0])  # a later run: complete, nothing failed for good any more
    assert lane.run("crs-reports") == 0
    assert not [a for a in lane.alerts() if "raise --key failed-for-good" in a]


def test_an_incomplete_listing_is_retried_in_the_same_cycle(lane: Lane) -> None:
    lane.script(fetch=[4, 4, 0], ingest=[0])
    assert lane.run("osti-doe-reports") == 0
    cycles = {c.split("--version ")[1] for c in lane.calls()}
    assert len(cycles) == 1


def test_an_interrupted_ingest_resumes_without_fetching_again(lane: Lane) -> None:
    lane.script(fetch=[0], ingest=[3])  # another ingest holds the lock past the lane's patience
    assert lane.run("faa-handbooks", LANE_BUSY_TRIES="1") == 1
    assert lane.done() == []
    lane.script(fetch=[], ingest=[0])
    assert lane.run("faa-handbooks") == 0
    assert [c.split()[0] for c in lane.calls()] == ["collections", "ingest", "ingest"]
    assert lane.done() == ["faa-handbooks"]


def test_a_failed_ingest_fetches_the_cycle_again_next_time(lane: Lane) -> None:
    lane.script(fetch=[0], ingest=[1])
    assert lane.run("who-iris") == 1
    lane.script(fetch=[0], ingest=[0])
    assert lane.run("who-iris") == 0
    kinds = [c.split()[0] for c in lane.calls()]
    assert kinds == ["collections", "ingest", "collections", "ingest"]
    assert len({c.split("--version ")[1] for c in lane.calls()}) == 1, "same cycle: re-staging is safe (H2)"


def test_two_lanes_never_work_on_one_source_at_once(lane: Lane) -> None:
    lane.script(fetch=[0], ingest=[0])
    locks = lane.state / "locks"
    locks.mkdir(parents=True)
    fd = os.open(locks / "fema-building-science.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # the other lane
        assert lane.run("fema-building-science") == 1
        assert lane.calls() == []
    finally:
        os.close(fd)
    assert lane.run("fema-building-science") == 0


def test_a_partition_lane_waits_for_its_source_while_another_lane_holds_it(lane: Lane) -> None:
    """2026-11-05 deep dive: lane-accepted-dla left dla-assist at once whenever lane-dla held it, 128
    times in a week, and the owner's accepted documents were never taken. A lane over one source's
    partitions waits in the lock's queue and takes the source when the other lets it go."""
    import threading

    lane.script(fetch=[0], ingest=[0])
    locks = lane.state / "locks"
    locks.mkdir(parents=True)
    fd = os.open(locks / "dla-assist.lock", os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)  # the other lane, between two of its items in a second
    release = threading.Timer(1.0, os.close, (fd,))
    release.start()
    try:
        assert lane.run("i00", source="dla-assist") == 0
    finally:
        release.join()
    assert lane.done() == ["i00"]
    assert "waiting up to 21600 s" in (lane.state / "lane-t.log").read_text()
    # held past the wait: left for a later run, nothing fetched
    lane.script(fetch=[0], ingest=[0])
    fd = os.open(locks / "dla-assist.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert lane.run("i01", source="dla-assist", LANE_LOCK_WAIT="1") == 1
    finally:
        os.close(fd)
    assert [c for c in lane.calls() if "i01" in c] == []


def test_sigterm_reaches_the_running_fetch_and_stops_the_lane(lane: Lane) -> None:
    lane.script(fetch=["hang", 0], ingest=[0, 0])
    proc = subprocess.Popen([str(LANE), "lane-t", "-", "neets", "cia-csi"], env=lane.env)
    deadline = time.monotonic() + 30
    while not (lane.fake / "hanging").exists():
        assert time.monotonic() < deadline, "the fake fetch never started"
        time.sleep(0.05)
    proc.send_signal(signal.SIGTERM)  # what systemd sends the unit's main process
    assert proc.wait(timeout=30) == 143
    assert "fetch got TERM" in lane.calls()
    assert lane.done() == []
    assert not any("cia-csi" in c for c in lane.calls()), "the lane stopped instead of going on"


# --- tools/lanes/rebuild-resume.sh (audit M2) ------------------------------------------------------------

FAKE_INDEX_WSP = """#!/bin/sh
# fake wsp for the rebuild: exit code from $FAKE/codes/<source, rank or spell> (default 0)
echo "$*" >> "$FAKE/calls"
case $2 in build) key=${6:-} ;; *) key=$2 ;; esac
code=$(cat "$FAKE/codes/$key" 2>/dev/null)
exit "${code:-0}"
"""


def _rebuild(tmp_path: Path, codes: dict[str, int], *flags: str) -> tuple[int, str, list[str]]:
    fake = tmp_path / "fake"
    (fake / "codes").mkdir(parents=True, exist_ok=True)
    for path in (fake / "codes").iterdir():
        path.unlink()
    for key, code in codes.items():
        (fake / "codes" / key).write_text(str(code))
    wsp = fake / "wsp"
    wsp.write_text(FAKE_INDEX_WSP)
    wsp.chmod(0o755)
    systemctl = fake / "systemctl"  # never the real one: --enable-timer would enable the live timer
    systemctl.write_text('#!/bin/sh\necho "systemctl $*" >> "$FAKE/calls"\n')
    systemctl.chmod(0o755)
    env = {
        "PATH": f"{fake}:/usr/bin:/bin",
        "FAKE": str(fake),
        "WSP": str(wsp),
        "REBUILD_BUSY_WAIT": "0",
        "REBUILD_BUSY_TRIES": "3",
    }
    script = ROOT / "tools" / "lanes" / "rebuild-resume.sh"
    argv = [str(script), *flags, str(tmp_path / "rebuild.done"), "mdwiki", "courtlistener", "pubmed"]
    done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    calls = (fake / "calls").read_text().splitlines() if (fake / "calls").exists() else []
    (fake / "calls").unlink(missing_ok=True)
    return done.returncode, done.stdout, calls


def test_a_failed_build_step_stops_rank_and_spell(tmp_path: Path) -> None:
    code, out, calls = _rebuild(tmp_path, {"courtlistener": 137})  # OOM-killed
    assert code == 1
    assert "all done" not in out
    assert "build failed for: courtlistener" in out
    assert [c.split()[-1] for c in calls] == ["mdwiki", "courtlistener", "pubmed"], "no rank, no spell"
    done = (tmp_path / "rebuild.done").read_text().split()
    assert done == ["build:mdwiki", "build:pubmed"]
    code, out, calls = _rebuild(tmp_path, {})  # fixed: only the missing build, then rank and spell
    assert code == 0
    assert "all done" in out
    assert calls == [
        "index build --no-rank --no-spell --source courtlistener",
        "index rank",
        "index spell",
    ]


def test_a_busy_lock_is_waited_for_but_not_forever(tmp_path: Path) -> None:
    code, out, calls = _rebuild(tmp_path, {"rank": 3})
    assert code == 1
    assert "NOT done: rank failed" in out
    assert "all done" not in out
    assert calls.count("index rank") == 3, "retried while busy, then given up"
    assert "index spell" not in calls


# --- tools/lanes/resume-after-reboot.sh (audit M6) -------------------------------------------------------


def _resume(tmp_path: Path, mount: str, lanes: str) -> tuple[int, str, list[str]]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir(exist_ok=True)
    started = tmp_path / "started"
    fake = fakebin / "systemd-run"
    fake.write_text(f'#!/bin/sh\necho "$*" >> {started}\n')
    fake.chmod(0o755)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "lanes.conf").write_text(lanes)
    env = {
        "PATH": f"{fakebin}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "WSP_STATE": str(tmp_path / "state"),
        "WSP_NAS_MOUNT": mount,
        "WSP_NAS_WAIT": "2",
        "WSP_NAS_POLL": "1",
        "WSP_RESUME_SETTLE": "0",
        "WSP_BG_SLICE_HIGH": "7G",
    }
    script = ROOT / "tools" / "lanes" / "resume-after-reboot.sh"
    done = subprocess.run([str(script)], env=env, capture_output=True, text=True, timeout=60)
    lines = started.read_text().splitlines() if started.exists() else []
    return done.returncode, done.stderr, lines


def test_resume_waits_for_the_nas_and_fails_loudly_if_it_never_mounts(tmp_path: Path) -> None:
    code, err, started = _resume(tmp_path, str(tmp_path / "not-a-mount"), "u lane - neets\n")
    assert code == 1
    assert "<2>CRITICAL" in err
    assert "not mounted" in err
    assert started == [], "nothing resumed without the NAS"


def test_resume_starts_each_lane_in_the_fetch_budget(tmp_path: Path) -> None:
    lanes = (
        "# unit lane source items\n"
        "collections-cia lane-cia cia-reading-room b0001 b0002\n"
        "collections-retry lane-retry - fema-building-science borden-institute\n"
        "collections-refetch3 lane-refetch3 - fema-building-science  # listed twice\n"
    )
    code, err, started = _resume(tmp_path, "/", lanes)
    assert code == 0, err
    assert "fema-building-science" in err  # the duplicate is reported
    assert len(started) == 3
    assert all("--slice=whisipedia-background-fetch.slice" in s for s in started)
    assert started[0].endswith("tools/lanes/lane-run.sh lane-cia cia-reading-room b0001 b0002")


def test_the_timer_is_enabled_once_after_everything_is_done(tmp_path: Path) -> None:
    code, _, calls = _rebuild(tmp_path, {}, "--enable-timer")
    assert code == 0
    assert calls[-1] == "systemctl --user enable --now whisipedia-index.timer"
    code, _, calls = _rebuild(tmp_path, {}, "--enable-timer")
    assert code == 0
    assert calls == [], "every step, the timer included, was done already"


def test_a_failed_ingest_raises_a_critical_alert_and_success_resolves_it(tmp_path: Path) -> None:
    """2026-10-14: an ingest stopped on an interrupted adoption and nobody heard of it for hours."""
    lane = Lane(tmp_path)
    lane.script(fetch=[0], ingest=["1:VaultError: an interrupted adoption left x.adopting"])
    assert lane.run("osti") == 1
    raised = [a for a in lane.alerts() if a.startswith("alerts raise")]
    assert len(raised) == 1
    assert "--key lane:lane-t:osti --severity critical" in raised[0]
    assert "VaultError: an interrupted adoption left x.adopting" in raised[0]
    lane.script(fetch=[0], ingest=[0])
    assert lane.run("osti") == 0
    assert lane.alerts()[-1] == "alerts resolve --key lane:lane-t:osti"


def test_last_error_masks_api_keys(tmp_path: Path) -> None:
    """Trawl 2026-11-10 (core-correctness-04): an alert's message quotes the item log's last error
    line, and lines written before the fix hold the api.data.gov key in the URL."""
    lane = Lane(tmp_path)
    key = "ABCDEFGHIJKLMNOPQRSTUVWX"
    url = f"https://api.govinfo.gov/collections/BILLS/2020?pageSize=1000&api_key={key}&offsetMark=a"
    lane.script(fetch=[0], ingest=[f"1:api: RobotsDisallowedError: {url}: disallowed by robots.txt"])
    assert lane.run("govinfo") == 1
    (raised,) = [a for a in lane.alerts() if a.startswith("alerts raise")]
    assert "pageSize=1000&api_key=***&offsetMark=a: disallowed by robots.txt" in raised
    assert key not in raised


def test_downloads_that_keep_failing_raise_a_warning(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    lane.script(fetch=[6, 6, 6], ingest=[0, 0, 0])
    assert lane.run("usgs", LANE_PARTIAL_TRIES="3") == 1
    raised = [a for a in lane.alerts() if a.startswith("alerts raise")]
    assert len(raised) == 1
    assert "--severity warning" in raised[0]
    assert "downloads still failing after 3 tries" in raised[0]


def test_jobs_the_memory_guard_stopped_are_started_again_as_they_were(tmp_path: Path) -> None:
    """2026-10-20: tools/wsp-yield stopped every lane twice; with no lanes.conf the resume restarted
    none, and each stood still until started by hand."""
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    started = tmp_path / "started"
    (fakebin / "systemd-run").write_text(
        f'#!/bin/sh\nfor a in "$@"; do printf "[%s]" "$a"; done >> {started}\necho >> {started}\n'
    )
    (fakebin / "systemctl").write_text('#!/bin/sh\ncase "$*" in *is-active*) exit 3 ;; *) echo 7G ;; esac\n')
    for f in fakebin.iterdir():
        f.chmod(0o755)
    env = {
        "PATH": f"{fakebin}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "WSP_STATE": str(tmp_path / "state"),
        "WSP_NAS_MOUNT": "/",
        "WSP_RESUME_SETTLE": "0",
        "WSP_BG_SLICE_HIGH": "7G",
    }
    bg = ROOT / "tools" / "wsp-bg"
    job = [str(bg), "--fetch", "lane-x", "--", "tools/lanes/lane-run.sh", "lane-x", "-", "it's", "a b"]
    subprocess.run(job, env=env, check=True, timeout=60)
    first = started.read_text()
    cmd = tmp_path / "state" / "jobs" / "lane-x.cmd"
    assert cmd.is_file()
    jobs = tmp_path / "state" / "jobs"
    (jobs / "yield-stopped").write_text("whisipedia-job-lane-x.service\nwhisipedia-index.service\n")
    started.unlink()
    script = ROOT / "tools" / "lanes" / "resume-after-reboot.sh"
    done = subprocess.run([str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "restarted whisipedia-job-lane-x.service" in done.stdout
    assert started.read_text() == first  # the same unit, slice, limits and words
    assert first.rstrip().endswith("[tools/lanes/lane-run.sh][lane-x][-][it's][a b]")  # words kept
    assert not (jobs / "yield-stopped").exists()


def test_jobs_listed_by_name_are_started_after_a_reboot_as_they_last_were(tmp_path: Path) -> None:
    """Jobs that are not lanes (the ERA5 backfill, the maps lane) restart from the command
    tools/wsp-bg saved; one without a saved command is reported, not guessed."""
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    started = tmp_path / "started"
    (fakebin / "systemd-run").write_text(
        f'#!/bin/sh\nfor a in "$@"; do printf "[%s]" "$a"; done >> {started}\necho >> {started}\n'
    )
    (fakebin / "systemctl").write_text('#!/bin/sh\ncase "$*" in *is-active*) exit 3 ;; *) echo 7G ;; esac\n')
    for f in fakebin.iterdir():
        f.chmod(0o755)
    env = {
        "PATH": f"{fakebin}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "WSP_STATE": str(tmp_path / "state"),
        "WSP_NAS_MOUNT": "/",
        "WSP_RESUME_SETTLE": "0",
        "WSP_BG_SLICE_HIGH": "7G",
    }
    bg = ROOT / "tools" / "wsp-bg"
    subprocess.run(
        [str(bg), "--no-heavy-lock", "era5", "2G", "--", "tools/lanes/era5-lane.sh", "2025"],
        env=env,
        check=True,
        timeout=60,
    )
    first = started.read_text()
    started.unlink()
    (tmp_path / "state" / "jobs.conf").write_text("# the backfill\nera5\nnever-started  # no command\n")
    script = ROOT / "tools" / "lanes" / "resume-after-reboot.sh"
    done = subprocess.run([str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "restarted whisipedia-job-era5.service" in done.stdout
    assert started.read_text() == first
    assert "whisipedia-job-never-started.service: how it was started is not known" in done.stderr


def test_an_ingest_that_yields_its_slice_goes_on_and_is_not_counted_busy(lane: Lane) -> None:
    """2026-10-26 review #31: four one-hour slices of a 5-hour version counted as busy tries, and the
    lane dropped it halfway with a false 'waiting for another ingest' alert."""
    yielded = "3:ingest yielded (--max-seconds) so other ingests can run; run it again to continue"
    lane.script(fetch=[0], ingest=[yielded] * 5 + [0])
    assert lane.run("rg-21", source="nara") == 0
    assert lane.done() == ["rg-21"]
    assert sum(c.startswith("ingest") for c in lane.calls()) == 6
    assert not [a for a in lane.alerts() if "waiting for another ingest" in a]

    lane.script(fetch=[0], ingest=[yielded] * 3)
    assert lane.run("rg-22", source="nara", LANE_MAX_SLICES="3") == 1  # a bound all the same
    assert "rg-22" not in lane.done()
    (capped,) = [a for a in lane.alerts() if "not finished after 3" in a]
    # The ingest runs: a critical "ingest failed" from an earlier run is over (lane-tcp:a, 2026-11-18..26).
    assert capped.startswith("alerts raise --replace --key lane:")
    assert "--severity warning" in capped


def test_items_left_for_later_are_tried_again_in_a_later_round(lane: Lane) -> None:
    """2026-10-28: a lane that left a failed partition (NARA rg-23) simply ended; nothing tried it again
    until someone restarted the lane."""
    lane.script(fetch=[0, 0, 0], ingest=[1, 0, 0])  # rg-23's first ingest fails; rg-24's succeeds
    assert lane.run("rg-23", "rg-24", source="nara", LANE_ROUNDS="3") == 0
    assert sorted(lane.done()) == ["rg-23", "rg-24"]
    assert sum(c.startswith("collections") for c in lane.calls()) == 3  # rg-23 fetched again in round 2

    lane.script(fetch=[1, 1, 1], ingest=[])
    assert lane.run("rg-25", source="nara", LANE_ROUNDS="2") == 1  # still failing after its rounds
    assert sum("rg-25" in c for c in lane.calls()) == 2


REFRESH = ROOT / "tools" / "lanes" / "refresh.sh"
DEFAULT_REFRESH = "crs-reports nist-csrc usmc-mcpel itu-recommendations etsi-deliverables"


def test_the_weekly_refresh_reopens_a_done_source_and_seals_nothing_when_nothing_is_new(lane: Lane) -> None:
    """2026-11-09: a lane's done item is never fetched again, so CRS reports published after its lane
    finished never arrived. The refresh lane reopens what it finished last time on today's cycle; a
    fetch that finds nothing new (exit 8) writes no plan and opens no further cycle."""
    env = {**lane.env, "LANE_ROUNDS": "1", "LANE_PARTIAL_TRIES": "1"}

    def refresh() -> int:
        argv = [str(REFRESH), "--run", "crs-reports", "nist-csrc"]
        return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60).returncode

    lane.script(fetch=[0, 8], ingest=[0, 8])  # crs: new reports; nist: nothing new
    assert refresh() == 0
    done = (lane.state / "refresh.done").read_text().split()
    assert done == ["crs-reports", "nist-csrc"]
    today = time.strftime("%Y-%m-%d", time.gmtime())
    lane.script(fetch=[8, 8], ingest=[8, 8])  # a week on: nothing new anywhere
    assert refresh() == 0
    fetches = [c for c in lane.calls() if c.startswith("collections fetch")]
    assert fetches[2:] == [
        f"collections fetch --source crs-reports --version {today}",
        f"collections fetch --source nist-csrc --version {today}",
    ]
    assert "r2" not in " ".join(lane.calls())  # nothing sealed, no new cycle opened
    assert (lane.state / "refresh.done").read_text().split() == ["crs-reports", "nist-csrc"]
    lane.script(fetch=[6, 8], ingest=[0, 8])  # crs left partial: kept on its cycle for next week
    assert refresh() == 1
    assert (lane.state / "refresh.done").read_text().split() == ["nist-csrc"]
    cycles = (lane.state / "refresh.cycles").read_text().splitlines()
    assert cycles[-1] == f"crs-reports {today}r2"
    lane.script(fetch=[8, 8], ingest=[8, 8])
    assert refresh() == 0
    fetches = [c for c in lane.calls() if c.startswith("collections fetch")]
    assert fetches[-2:] == [
        f"collections fetch --source crs-reports --version {today}r2",  # resumed on its cycle
        f"collections fetch --source nist-csrc --version {today}",  # reopened
    ]


def test_the_refresh_fetches_usmc_mcpel_by_its_source_id(lane: Lane) -> None:
    """MCPEL publishes new manuals (2026-11-10); its own lane (collections-mirrors, lane-mirrors2) is
    done for good. The refresh lane's item is the source id, fetched whole on today's cycle."""
    env = {**lane.env, "LANE_ROUNDS": "1", "LANE_PARTIAL_TRIES": "1"}
    lane.script(fetch=[0], ingest=[0])
    argv = [str(REFRESH), "--run", "usmc-mcpel"]
    assert subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60).returncode == 0
    today = time.strftime("%Y-%m-%d", time.gmtime())
    assert [c for c in lane.calls() if c.startswith("collections fetch")] == [
        f"collections fetch --source usmc-mcpel --version {today}"
    ]
    assert (lane.state / "refresh.done").read_text().split() == ["usmc-mcpel"]


def test_the_refresh_fetches_the_itu_and_etsi_sets_in_the_order_given(lane: Lane) -> None:
    """ITU and ETSI publish every month and their lanes are done for good (2026-11-13). The refresh is
    one lane: each source by its id, whole, on today's cycle, one after the other.

    A guard (it holds before 2026-11-13 too: the script takes any source it is given); the default
    list is what changed, and the two tests below fail on the old list."""
    env = {**lane.env, "LANE_ROUNDS": "1", "LANE_PARTIAL_TRIES": "1"}
    lane.script(fetch=[0, 0], ingest=[0, 0])
    argv = [str(REFRESH), "--run", "itu-recommendations", "etsi-deliverables"]
    assert subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60).returncode == 0
    today = time.strftime("%Y-%m-%d", time.gmtime())
    assert [c for c in lane.calls() if c.startswith("collections fetch")] == [
        f"collections fetch --source itu-recommendations --version {today}",
        f"collections fetch --source etsi-deliverables --version {today}",
    ]
    assert (lane.state / "refresh.done").read_text().split() == ["itu-recommendations", "etsi-deliverables"]


def test_the_registry_knows_every_source_of_the_default_refresh_list() -> None:
    """A source id mistyped in the list would be fetched for nothing every week."""
    service = (ROOT / "deploy" / "systemd" / "whisipedia-refresh.service").read_text()
    (line,) = [ln for ln in service.splitlines() if ln.startswith('Environment="WSP_REFRESH_SOURCES=')]
    listed = line.split("=", 2)[2].rstrip('"').split()
    assert listed[-2:] == ["itu-recommendations", "etsi-deliverables"]
    registry = (ROOT / "registry" / "sources.yaml").read_text()
    for source in listed:
        assert f"\n  - id: {source}\n" in registry, source
    fallback = (ROOT / "tools" / "lanes" / "refresh.sh").read_text()
    assert "${WSP_REFRESH_SOURCES:-" + " ".join(listed) + "}" in fallback


def test_the_refresh_timer_starts_one_capped_background_job(tmp_path: Path) -> None:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    state = tmp_path / "active"
    (fakebin / "systemctl").write_text(f"#!/bin/sh\ncat {state} 2>/dev/null || echo inactive\n")
    (fakebin / "wsp-bg").write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {tmp_path}/started\n')
    for f in fakebin.iterdir():
        f.chmod(0o755)
    env = {
        "PATH": f"{fakebin}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "WSP_BG": str(fakebin / "wsp-bg"),
        "WSP_REFRESH_SOURCES": "crs-reports nist-csrc",
    }
    subprocess.run([str(REFRESH)], env=env, check=True, timeout=30)
    assert (tmp_path / "started").read_text().splitlines() == [
        f"--fetch collections-refresh -- {REFRESH} --run crs-reports nist-csrc"
    ]
    state.write_text("active\n")  # last week's refresh still runs: left to it, not a failure
    subprocess.run([str(REFRESH)], env=env, check=True, timeout=30)
    assert len((tmp_path / "started").read_text().splitlines()) == 1
    units = ROOT / "deploy" / "systemd"
    service = (units / "whisipedia-refresh.service").read_text()
    assert "ExecStart=@REPO@/tools/lanes/refresh.sh" in service
    assert (f'Environment="WSP_REFRESH_SOURCES={DEFAULT_REFRESH}"') in service
    # Without the service's list (run by hand): the same sources.
    (tmp_path / "started").unlink()
    state.unlink()
    del env["WSP_REFRESH_SOURCES"]
    subprocess.run([str(REFRESH)], env=env, check=True, timeout=30)
    assert (tmp_path / "started").read_text().splitlines() == [
        f"--fetch collections-refresh -- {REFRESH} --run " + DEFAULT_REFRESH
    ]
    assert "OnCalendar=Sun" in (units / "whisipedia-refresh.timer").read_text()


def test_a_later_done_item_without_failures_resolves_the_failed_for_good_alert(lane: Lane) -> None:
    lane.script(fetch=[f"8:{GIVEN_UP}"], ingest=[8])
    assert lane.run("usmc-mcpel") == 0
    assert not (lane.state / "lane-t.gaveup").read_text().strip()  # the done item's lines go with it
    (lane.state / "lane-t.done").write_text("")  # fetched again (as a refresh would)
    lane.script(fetch=[0], ingest=[0])  # the issuer fixed them: fetched
    assert lane.run("usmc-mcpel") == 0
    assert lane.alerts()[-2:] == [
        "alerts resolve --key failed-for-good:usmc-mcpel",
        "alerts resolve --key lane:lane-t:usmc-mcpel",
    ]
    assert not (lane.state / "lane-t.gaveup").read_text().strip()


def test_the_refresh_takes_sources_whose_documents_were_given_up_a_month_ago(lane: Lane) -> None:
    """A lane's done item is never fetched again: documents given up for good on any source get
    another try once a month with the weekly refresh, a partitioned source by its partitions."""
    (lane.fake / "given-up").write_text("usmc-mcpel\ncia-reading-room b0003\ncrs-reports\n")
    lane.script(fetch=[8, 8, 8], ingest=[8, 8, 8])
    env = {**lane.env, "LANE_ROUNDS": "1"}
    argv = [str(REFRESH), "--run", "crs-reports"]
    assert subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60).returncode == 0
    fetches = [c.split(" --version")[0] for c in lane.calls() if c.startswith("collections fetch")]
    assert fetches == [
        "collections fetch --source crs-reports",
        "collections fetch --source usmc-mcpel",
        "collections fetch --source cia-reading-room --partition b0003",
    ]
    assert "collections given-up" in lane.calls()
    assert (lane.state / "refresh-crs-reports.log").exists()  # its own log, not the lane's
    assert not (lane.state / "crs-reports.log").exists()


# --- a nightly index build cut short runs again at the resume (2026-11-10) -------------------------------
# Killed at 04:59 by a shutdown, the build did not run again until 04:43 the next day.

OPEN_MARK = '{"pid": 4242, "since": "2026-11-01T09:30:00Z", "started": "2026-11-10T09:33:00Z"}\n'
ENDED_MARK = OPEN_MARK.replace("}", ', "ended": "2026-11-10T09:59:00Z", "exit": 1}')
START_INDEX = "--user start --no-block whisipedia-index.service"


class _Resume:
    """resume-after-reboot.sh with nothing to resume but the nightly build, and a fake systemctl."""

    def __init__(self, tmp_path: Path, mark: str | None = OPEN_MARK) -> None:
        self.tmp = tmp_path
        self.state = tmp_path / "state"
        self.mark = tmp_path / "data" / "index-full-build.json"
        self.stamp = self.state / "index" / "rerun.stamp"
        self.pending = self.state / "index" / "rerun.pending"
        self.calls = tmp_path / "calls"
        self.timers = tmp_path / "timers"
        self.armed: list[str] = []
        (tmp_path / "bin").mkdir()
        (self.state / "jobs").mkdir(parents=True)
        self.mark.parent.mkdir()
        if mark is not None:
            self.mark.write_text(mark)
        self.systemctl()
        timer = tmp_path / "bin" / "systemd-run"  # never the real one: it would arm a timer on this machine
        timer.write_text(f'#!/bin/sh\necho "$*" >> {self.timers}\n')
        timer.chmod(0o755)

    def systemctl(self, *, timer_enabled: bool = True, index: str = "inactive") -> None:
        fake = self.tmp / "bin" / "systemctl"
        fake.write_text(
            f'#!/bin/sh\necho "$*" >> {self.calls}\ncase "$*" in\n'
            f'  *"is-enabled -q whisipedia-index.timer"*) exit {0 if timer_enabled else 1} ;;\n'
            f'  *"is-active whisipedia-index.service"*) echo {index}; [ {index} = active ] ;;\n'
            "esac\n"
        )
        fake.chmod(0o755)

    def age(self, path: Path, hours: float) -> None:
        then = time.time() - hours * 3600
        os.utime(path, (then, then))

    def run(self, *args: str, **more: str) -> tuple[str, bool]:
        """The script's output, and whether it started the index build."""
        self.calls.write_text("")
        self.timers.write_text("")
        env = {
            "PATH": f"{self.tmp / 'bin'}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "WSP_STATE": str(self.state),
            "WSP_INDEX_MARK": str(self.mark),
            "WSP_NAS_MOUNT": "/",
            "WSP_RESUME_SETTLE": "0",
            **more,
        }
        script = ROOT / "tools" / "lanes" / "resume-after-reboot.sh"
        done = subprocess.run([str(script), *args], env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        calls = self.calls.read_text().splitlines()
        assert not [c for c in calls if " start " in f" {c} " and c != START_INDEX], calls
        started = START_INDEX in calls
        # Every try arms one look at itself, by this script in its rerun-only mode, under the try's name
        # (a second timer of that name is refused: one chain of tries).
        again = f"--on-active=30min /bin/sh {script} --index-rerun"
        timers = self.timers.read_text().splitlines()
        assert all(t.endswith(again) for t in timers), timers
        self.armed = [t.split("--unit=whisipedia-index-rerun-")[1].split()[0] for t in timers]
        if started:
            assert self.armed == [self.pending.read_text().strip()], timers
        return done.stdout + done.stderr, started

    def lost_the_lock(self) -> tuple[str, bool]:
        """The timer's run after a try the build answered with "heavy lock held" (exit 3: it wrote no
        mark), half an hour later."""
        self.age(self.pending, 0.5)
        return self.run("--index-rerun")


def test_resume_starts_an_interrupted_nightly_build(tmp_path: Path) -> None:
    r = _Resume(tmp_path)
    r.age(r.mark, 5)  # cut at 04:59, the machine is back at 10:00
    out, started = r.run()
    assert started
    assert "the nightly index build was interrupted: starting it again" in out
    assert r.pending.read_text() == "1\n", "the try is counted"
    assert not r.stamp.exists(), "the rerun is spent when the build is seen to begin, not before"
    assert r.mark.read_text() == OPEN_MARK, "the mark is the build's to write"


def test_resume_starts_an_interrupted_build_at_most_once_in_20_hours(tmp_path: Path) -> None:
    """A build that is OOM-killed every time, or that the owner stopped by hand, leaves the same open
    mark as one cut by a shutdown, and every start writes a fresh one: without a bound each resume
    (wsp-yield starts one after every memory stop) would start it again."""
    r = _Resume(tmp_path)
    r.age(r.mark, 5)
    assert r.run()[1]
    r.mark.write_text(OPEN_MARK)  # the rerun started, and died the same way
    out, started = r.run()
    assert not started
    assert "it waits for its timer" in out
    r.age(r.stamp, 19)
    assert not r.run()[1]
    r.age(r.stamp, 21)
    assert r.run()[1]
    assert r.pending.exists(), "the new rerun is counted"
    r.mark.write_text(OPEN_MARK)  # it began too, and died
    assert not r.run()[1]
    assert time.time() - r.stamp.stat().st_mtime < 60, "and is stamped"


def test_a_rerun_that_lost_the_heavy_lock_is_tried_again_and_does_not_spend_the_rerun(tmp_path: Path) -> None:
    """Check-in 2026-11-26: on 11-16 and 11-17 the rerun found the heavy lock held by an orchestrator
    step started seconds earlier ("another 'heavy' is running", exit 3, a success to the unit), the
    one rerun in 20 hours was spent on it, and no build finished for four days."""
    r = _Resume(tmp_path)
    r.age(r.mark, 5)
    assert r.run()[1]
    out, started = r.lost_the_lock()
    assert started, out
    assert "did not begin" in out
    assert "try 2 of 8" in out
    assert r.pending.read_text() == "2\n"
    assert not r.stamp.exists(), "nothing is spent while the build has not begun"
    # A resume minutes later (wsp-yield runs one after every memory stop) is not one more try.
    out, started = r.run()
    assert not started
    assert "was tried less than 15 minutes ago" in out
    assert r.pending.read_text() == "2\n"
    assert r.armed == ["2"], "the try's timer, armed again in case a reboot took it (refused if it waits)"
    out, started = r.lost_the_lock()
    assert started
    assert "try 3 of 8" in out
    # The third try gets the lock: the build marks its start, and is cut again. That was the rerun.
    r.mark.write_text(OPEN_MARK)
    out, started = r.run("--index-rerun")
    assert not started
    assert "interrupted again within 20 hours of a rerun" in out
    assert r.stamp.exists()
    assert not r.pending.exists()
    assert not r.run()[1]


def test_a_rerun_that_never_gets_the_lock_is_given_up_after_its_tries(tmp_path: Path) -> None:
    r = _Resume(tmp_path)
    r.age(r.mark, 1)
    assert r.run()[1]
    tries = 1
    out, started = r.lost_the_lock()
    while started:
        tries += 1
        assert tries <= 8, "bounded"
        out, started = r.lost_the_lock()
    assert tries == 8
    assert "<4>the interrupted nightly index build did not begin in 8 tries" in out
    assert not r.pending.exists()
    assert time.time() - r.stamp.stat().st_mtime < 60, "given up: the rerun is spent"
    out, started = r.run()
    assert not started
    assert "it waits for its timer" in out


def test_a_rerun_that_began_is_spent_from_its_try_and_one_that_finished_is_left_alone(tmp_path: Path) -> None:
    r = _Resume(tmp_path)
    assert r.run()[1]
    r.mark.write_text(ENDED_MARK)  # the rerun got the lock and finished (or failed by itself)
    r.age(r.pending, 0.5)
    tried = r.pending.stat().st_mtime
    out, started = r.run("--index-rerun")
    assert not started
    assert not r.pending.exists()
    assert abs(r.stamp.stat().st_mtime - tried) < 2, "20 hours from the try"
    # The timer's run while the rerun is still building: left alone, and settled the same way.
    (tmp_path / "running").mkdir()
    r = _Resume(tmp_path / "running")
    assert r.run()[1]
    r.mark.write_text(OPEN_MARK)
    r.systemctl(index="activating")
    out, started = r.run("--index-rerun")
    assert not started
    assert "is running: left alone" in out
    assert r.stamp.exists()
    assert not r.pending.exists()


def test_the_rerun_only_mode_resumes_nothing_else_and_an_old_try_is_dropped(tmp_path: Path) -> None:
    r = _Resume(tmp_path)
    (r.state / "halted").write_text("")
    (r.state / "jobs.conf").write_text("some-job\n")
    (r.state / "jobs" / "yield-stopped").write_text("whisipedia-job-some-job.service\n")
    r.mark.write_text(ENDED_MARK)
    out, started = r.run("--index-rerun")
    assert not started
    assert out == "", "no NAS wait, no lanes, no jobs, no 'resumed' line"
    assert (r.state / "halted").exists()
    assert (r.state / "jobs" / "yield-stopped").exists()
    # A try nobody looked at for 14 hours is nobody's: the next night's build, cut, does not settle it
    # as "the rerun began" (that spent the rerun of the new interruption); the count starts over.
    (r.state / "halted").unlink()
    (r.state / "jobs" / "yield-stopped").unlink()
    (r.state / "jobs.conf").unlink()
    r.mark.write_text(OPEN_MARK)
    r.pending.parent.mkdir()
    r.pending.write_text("5\n")
    r.age(r.pending, 15)
    r.age(r.mark, 2)
    assert r.run()[1]
    assert r.pending.read_text() == "1\n"
    assert not r.stamp.exists()
    # A build that ended, or a mark too old, owes no rerun: the try is dropped, not kept for later.
    r.age(r.pending, 1)
    r.age(r.mark, 15)
    assert not r.run("--index-rerun")[1]
    assert not r.pending.exists()
    assert not r.stamp.exists()


def test_the_timers_look_tries_nothing_while_jobs_are_stopped_for_memory(tmp_path: Path) -> None:
    """tools/wsp-yield lists only the units that ran: with the lanes stopped and the index not among
    them, the timer's run would start a 6G build in the middle of the shortage."""
    r = _Resume(tmp_path)
    r.age(r.mark, 5)
    assert r.run()[1]
    (r.state / "jobs" / "yield-stopped").write_text("whisipedia-job-collections-cia.service\n")
    out, started = r.lost_the_lock()
    assert not started
    assert "waits: jobs are stopped for memory" in out
    assert r.pending.read_text() == "1\n", "not a try"
    assert len(r.armed) == 1, "looked at again"
    assert r.armed[0].startswith("1-")
    (r.state / "jobs" / "yield-stopped").unlink()
    assert r.lost_the_lock()[1]
    # Sizes that are not numbers are the defaults, not an unbounded loop.
    r.pending.write_text("8\n")
    out, started = r.run("--index-rerun", WSP_RERUN_TRIES="lots", WSP_RERUN_RETRY_MIN="")
    assert not started, out
    r.age(r.pending, 0.5)
    out, started = r.run("--index-rerun", WSP_RERUN_TRIES="lots", WSP_RERUN_RETRY_MIN="soon")
    assert not started
    assert "did not begin in 8 tries" in out


def test_resume_leaves_a_build_stopped_for_memory_to_its_timer(tmp_path: Path) -> None:
    r = _Resume(tmp_path)
    stopped = r.state / "jobs" / "yield-stopped"
    stopped.write_text("whisipedia-index.service\n")
    out, started = r.run()
    assert not started
    assert "stopped for memory: it waits for its timer" in out
    assert not stopped.exists(), "the list is used up by this resume"
    # ... and the next resume within 20 hours, with the list gone, still leaves it to the timer
    assert r.stamp.exists()
    assert not r.run()[1]


def test_resume_leaves_a_finished_or_failed_build_alone(tmp_path: Path) -> None:
    """A guard (it passes without the rerun too): a build that failed by itself must not loop."""
    r = _Resume(tmp_path, ENDED_MARK)
    assert not r.run()[1]
    assert not r.stamp.exists()
    r.mark.unlink()  # no nightly build has run since the deploy
    assert not r.run()[1]


def test_resume_leaves_an_old_interrupted_build_to_the_timer(tmp_path: Path) -> None:
    """A guard (it passes without the rerun too): after 14 hours the 04:30 timer is nearer."""
    r = _Resume(tmp_path)
    r.age(r.mark, 15)
    assert not r.run()[1]
    assert not r.stamp.exists()
    r.age(r.mark, 13)
    assert r.run()[1]


def test_resume_starts_no_build_while_the_timer_is_disabled_or_a_build_runs(tmp_path: Path) -> None:
    """A guard (it passes without the rerun too): a lexical rebuild disables the nightly timer; a
    running build's mark is open too."""
    r = _Resume(tmp_path)
    r.systemctl(timer_enabled=False)
    assert not r.run()[1]
    r.systemctl(index="activating")
    out, started = r.run()
    assert not started
    assert "is running: left alone" in out
    assert not r.stamp.exists(), "neither spends the one rerun"
    r.systemctl()
    assert r.run()[1]
