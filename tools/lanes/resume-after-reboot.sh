#!/bin/sh
# whisipedia-resume.service (tools/lanes/whisipedia-resume.service), on every start of the user
# manager: wait for the NAS, then (re)start the long background jobs. Each job skips what it has
# finished (its .done list); a job already running is left alone (tools/wsp-bg refuses a second unit
# with the same name).
#
# Jobs are listed in $WSP_STATE (default $XDG_STATE_HOME/whisipedia):
#   lanes.conf          one lane per line: UNIT LANE SOURCE|- ITEM...  ('#' starts a comment), e.g.
#                         collections-cia lane-cia cia-reading-room b0001 b0002 b0003
#                         collections-small lane-small - neets cia-csi crs-reports
#                       run as: tools/wsp-bg --fetch UNIT -- tools/lanes/lane-run.sh LANE SOURCE ITEM...
#   jobs.conf           one job NAME per line ('#' starts a comment), started again as tools/wsp-bg
#                       last started it (jobs/NAME.cmd): the jobs that are not lanes (the ERA5
#                       backfill, the maps lane, bulk lanes), or lanes whose command lanes.conf
#                       cannot say. A job without its command is reported, not guessed.
#   index/rebuild.conf  the sources of a lexical rebuild, whitespace separated (a first word
#                       --enable-timer enables the nightly index timer at the end); resumed with
#                       tools/lanes/rebuild-resume.sh unless index/rebuild.paused exists. Memory:
#                       $REBUILD_MEMORY_MAX (default 6G: stop the lanes, see the slice's budget).
#
# A nightly index build that was cut short (a shutdown, a kill) is started again here, at most once
# in 20 hours: see "the nightly build" below. $WSP_INDEX_MARK names the build's mark (for tests).
# A rerun that never began (the heavy lock was held: the build exits at once) is tried again every
# $WSP_RERUN_RETRY_MIN minutes (default 30), $WSP_RERUN_TRIES times in all (default 8), by this script
# run as `resume-after-reboot.sh --index-rerun` from a transient timer: that mode does only that.
#
# The NAS is polled for up to $WSP_NAS_WAIT seconds (default 900). If it never mounts, the script logs
# a critical message to the journal and fails the unit (`systemctl --user --failed` shows it); start
# it again once the share is there: systemctl --user restart whisipedia-resume (audit 2026-10-12, M6).
# An item listed in two lanes is reported here; lane-run.sh's per-source lock keeps the two lanes from
# fetching it at the same time.
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
S=${WSP_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/whisipedia}
NAS=${WSP_NAS_MOUNT:-/mnt/z}
NAS_WAIT=${WSP_NAS_WAIT:-900}
NAS_POLL=${WSP_NAS_POLL:-15}
SETTLE=${WSP_RESUME_SETTLE:-60}  # after the mount: let the API and the orchestrator start first
cd "$REPO" || exit 1

# The nightly build: cut short (a shutdown, a kill), it runs again now, not next night. 2026-11-10:
# killed at 04:59 by a shutdown, nothing built until 04:43 the next day (the timer's Persistent=true
# only replays a run that never started). The build keeps a mark (wsp_cli.ops.FULL_BUILD_MARK) with
# "started", and "ended" on every way out it sees itself; killed, it leaves no "ended".
#   - only a mark younger than 14 hours: later, the 04:30 timer is nearer, and a rerun would run
#     through it;
#   - only while the nightly timer is enabled (a lexical rebuild disables it) and no build runs;
#   - at most once in 20 hours (index/rerun.stamp): a build that dies every time it runs, or that
#     the owner stopped by hand, also leaves an open mark, and must not be started at every resume;
#   - one that tools/wsp-yield stopped for memory waits for its timer, as before: the stamp is
#     touched for it too, so it still waits after the list below is gone.
# A build that failed by itself has "ended" and is left to the next night (tools/wsp-stall raises
# index-missed when none finished cleanly for 36 hours).
# A rerun that never began: the build takes the machine's heavy lock or exits at once (exit 3, a
# success to its unit), and marks its start only once it has the lock. On 2026-11-16 and 11-17 the
# rerun lost the lock to an orchestrator step started seconds earlier, the stamp was spent all the
# same, and no build finished from 11-14 06:03 to 11-18 14:33. So a try is counted in index/rerun.pending
# (the number of tries; its date, the last one) and the stamp is spent only when the try is settled:
#   - the mark is newer than the try: the build began (and, the mark still open, was cut again);
#   - the mark is not: it never began. It is tried again, $WSP_RERUN_TRIES times in all, this script
#     run again $WSP_RERUN_RETRY_MIN minutes later by a transient timer (or by a resume, not sooner
#     than half that after a try), while the conditions above hold; then it is given up to its timer,
#     with a warning. The timer's run tries nothing while jobs are stopped for memory or the NAS is
#     not mounted: it looks again later.
MARK=${WSP_INDEX_MARK:-${XDG_DATA_HOME:-$HOME/.local/share}/whisipedia/state/index-full-build.json}
STAMP="$S/index/rerun.stamp"
PENDING="$S/index/rerun.pending"
RERUN_TRIES=${WSP_RERUN_TRIES:-8}
RERUN_RETRY_MIN=${WSP_RERUN_RETRY_MIN:-30}
case $RERUN_TRIES in '' | *[!0-9]*) RERUN_TRIES=8 ;; esac
case $RERUN_RETRY_MIN in '' | *[!0-9]*) RERUN_RETRY_MIN=30 ;; esac
[ "$RERUN_RETRY_MIN" -ge 2 ] || RERUN_RETRY_MIN=2  # half of it is the least time between two tries
MODE=${1:-}
# look_again NAME: this script, the rerun only, in $RERUN_RETRY_MIN minutes. One timer per NAME: a
# second one is refused while the first waits, so a resume cannot start a second chain of tries.
look_again() {
  systemd-run --user --collect --quiet --unit="whisipedia-index-rerun-$1" \
    --on-active="${RERUN_RETRY_MIN}min" /bin/sh "$REPO/tools/lanes/resume-after-reboot.sh" --index-rerun ||
    echo "no new timer for the index rerun (one is waiting already, or systemd-run failed: the next resume looks)"
}
# look_later: from the timer's own run, whose unit has the name of the try: a name of its own.
look_later() { look_again "$1-$(date +%s)"; }
# try_rerun N: the Nth try. Dated ten seconds back: the build marks its start seconds after this, and
# this machine's clock is stepped back by seconds many times a day (check-in 2026-11-26, finding A).
try_rerun() {
  if mkdir -p "$S/index" && echo "$1" >"$PENDING.tmp" && touch -d '10 seconds ago' "$PENDING.tmp" &&
     mv "$PENDING.tmp" "$PENDING"; then
    systemctl --user start --no-block whisipedia-index.service ||
      echo "<4>whisipedia-index.service not started" >&2
    look_again "$1"
  else
    echo "<4>$PENDING cannot be written: the interrupted index build is left to its timer" >&2
  fi
}
nightly_rerun() {
  # A try from before the 14 hours a mark is good for is nobody's any more (first: a build of the
  # next night must not settle it).
  [ -z "$(find "$PENDING" -mmin +840 2>/dev/null)" ] || rm -f "$PENDING"
  # A try the build answered: the rerun is spent, from the try's time.
  if [ -f "$PENDING" ] && [ -n "$(find "$MARK" -newer "$PENDING" 2>/dev/null)" ]; then
    touch -r "$PENDING" "$STAMP" && rm -f "$PENDING"
  fi
  if [ -f "$MARK" ] && ! grep -q '"ended"' "$MARK" &&
     [ -n "$(find "$MARK" -mmin -840 2>/dev/null)" ] &&
     systemctl --user is-enabled -q whisipedia-index.timer 2>/dev/null; then
    tries=$(cat "$PENDING" 2>/dev/null || true)
    case $tries in '' | *[!0-9]*) tries=0 ;; esac
    case $(systemctl --user is-active whisipedia-index.service 2>/dev/null) in
      active | activating | deactivating | reloading)
        echo "the nightly index build is running: left alone"
        # Running, and no mark yet (its doctor step, or the clock): the try is not settled.
        if [ -f "$PENDING" ] && [ "$MODE" = --index-rerun ]; then look_later "$tries"; fi ;;
      *)
        if grep -qx 'whisipedia-index.service' "$S/jobs/yield-stopped" 2>/dev/null; then
          mkdir -p "$S/index" && touch "$STAMP"
          rm -f "$PENDING"
          echo "the nightly index build was stopped for memory: it waits for its timer"
        elif [ -f "$PENDING" ] && [ "$MODE" = --index-rerun ] &&
             { [ -s "$S/jobs/yield-stopped" ] || ! mountpoint -q "$NAS"; }; then
          # Not a try: jobs are stopped for memory (the build takes 6G), or the build's own check of
          # the vault would fail. Looked at again; the 14 hours of the mark bound it.
          echo "the rerun of the nightly index build waits: jobs are stopped for memory, or $NAS is not mounted"
          look_later "$tries"
        elif [ -n "$(find "$PENDING" -mmin -$((RERUN_RETRY_MIN / 2)) 2>/dev/null)" ]; then
          # Not a try per resume (tools/wsp-yield runs one after every memory stop), and not a verdict
          # on a try seconds old. Half the interval: the timer's clock runs up to a tenth fast here.
          echo "the rerun of the nightly index build was tried less than $((RERUN_RETRY_MIN / 2)) minutes ago"
          # After a reboot the try's timer is gone: armed again under its name (refused if it waits).
          [ "$MODE" = --index-rerun ] || look_again "$tries"
        elif [ -f "$PENDING" ] && [ "$tries" -ge "$RERUN_TRIES" ]; then
          touch "$STAMP" && rm -f "$PENDING"
          echo "<4>the interrupted nightly index build did not begin in $tries tries" \
            "(the heavy lock was held each time?): it waits for its timer" >&2
        elif [ -f "$PENDING" ]; then
          echo "the rerun of the nightly index build did not begin (the heavy lock was held?):" \
            "try $((tries + 1)) of $RERUN_TRIES"
          try_rerun $((tries + 1))
        elif [ -n "$(find "$STAMP" -mmin -1200 2>/dev/null)" ]; then
          echo "the nightly index build was interrupted again within 20 hours of a rerun" \
            "(or was stopped for memory): it waits for its timer"
        else
          echo "the nightly index build was interrupted: starting it again"
          try_rerun 1
        fi ;;
    esac
  else
    rm -f "$PENDING"  # the build ended, its mark is too old, or the nightly timer is off: no rerun is owed
  fi
}
if [ "$MODE" = --index-rerun ]; then  # from look_again's timer: only this
  nightly_rerun
  exit 0
fi

rm -f "$S/halted"  # tools/wsp-shutdown's, before the reboot: the library runs again

waited=0
until mountpoint -q "$NAS"; do
  if [ "$waited" -ge "$NAS_WAIT" ]; then
    echo "<2>CRITICAL: $NAS is not mounted after ${waited}s: no lane and no rebuild was resumed." \
      "Mount the share, then: systemctl --user restart whisipedia-resume" >&2
    exit 1
  fi
  sleep "$NAS_POLL"
  waited=$((waited + NAS_POLL))
done
echo "$NAS mounted (waited ${waited}s)"
sleep "$SETTLE"

status=0
if [ -f "$S/index/rebuild.conf" ] && [ ! -e "$S/index/rebuild.paused" ]; then
  # shellcheck disable=SC2046  # the words of rebuild.conf: [--enable-timer] SOURCE...
  # The done list belongs to this rebuild.conf: a new one starts over (and so reruns rank and spell);
  # a fixed path skipped the builds a new conf repeated (2026-10-26 review).
  conf_id=$(sed 's/#.*//' "$S/index/rebuild.conf" | tr -s ' \t\n' ' ' | cksum | cut -d' ' -f1)
  tools/wsp-bg --wait index-rebuild "${REBUILD_MEMORY_MAX:-6G}" -- \
    tools/lanes/rebuild-resume.sh "$S/index/rebuild.done.$conf_id" $(sed 's/#.*//' "$S/index/rebuild.conf") ||
    { echo "<3>index-rebuild not started (already running, or refused)" >&2; status=1; }
fi

if [ -f "$S/lanes.conf" ]; then
  dup=$(sed 's/#.*//' "$S/lanes.conf" | awk 'NF >= 4 { for (i = 4; i <= NF; i++) { k = ($3 == "-" ? $i : $3 "/" $i); n[k]++ } }
    END { for (k in n) if (n[k] > 1) printf "%s ", k }')
  [ -z "$dup" ] || echo "<4>warning: listed in more than one lane (they take turns, per-source lock): $dup" >&2
  sed 's/#.*//' "$S/lanes.conf" | while read -r unit lane src items; do
    [ -n "$unit" ] || continue
    if [ -z "${lane:-}" ] || [ -z "${src:-}" ] || [ -z "${items:-}" ]; then
      echo "<3>lanes.conf: '$unit $lane $src': needs UNIT LANE SOURCE|- ITEM..." >&2
      continue
    fi
    # shellcheck disable=SC2086  # the items, one word each
    tools/wsp-bg --fetch "$unit" -- tools/lanes/lane-run.sh "$lane" "$src" $items </dev/null ||
      echo "<4>$unit not started (already running?)" >&2
  done
fi
# A job started again as tools/wsp-bg last started it (jobs/NAME.cmd); one still running, or without
# its command, is left alone.
start_saved() {
  unit="whisipedia-job-$1.service"
  if systemctl --user is-active -q "$unit" 2>/dev/null; then
    return 0
  fi
  if [ -f "$S/jobs/$1.cmd" ]; then
    if sh "$S/jobs/$1.cmd" </dev/null; then
      echo "restarted $unit"
    else
      echo "<4>$unit not restarted (sh $S/jobs/$1.cmd failed)" >&2
      return 1
    fi
  else
    echo "<4>$unit: how it was started is not known ($S/jobs/$1.cmd); start it by hand" >&2
    return 1
  fi
}
if [ -f "$S/jobs.conf" ]; then
  sed 's/#.*//' "$S/jobs.conf" | while read -r name _; do
    [ -z "$name" ] || start_saved "$name"
  done
fi
# The nightly build, cut short: see nightly_rerun above.
nightly_rerun
# Jobs tools/wsp-yield stopped when the machine ran short of memory.
# Those that could not be started stay listed for the next resume (removed with the rest, the list
# lost them: 2026-10-26 review).
if [ -f "$S/jobs/yield-stopped" ]; then
  mv "$S/jobs/yield-stopped" "$S/jobs/yield-stopped.resuming"
  sort -u "$S/jobs/yield-stopped.resuming" | while read -r unit; do
    case $unit in
      whisipedia-job-*.service) ;;
      *) continue ;;  # not a tools/wsp-bg job (the index waits for its timer: see the nightly build above)
    esac
    name=${unit#whisipedia-job-}
    name=${name%.service}
    start_saved "$name" || echo "$unit" >>"$S/jobs/yield-stopped"
  done
  rm -f "$S/jobs/yield-stopped.resuming"
fi
echo "resumed $(date -Is)"
exit "$status"
