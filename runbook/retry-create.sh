#!/usr/bin/env bash
# Laptop only: retry the Launch create over the 11 D-27 zones until one has capacity, then hand the new VM to the
# idle guard and exit at once (L-19 to L-22). Run it with bash (macOS bash 3.2 is enough), with your own gcloud
# credentials, from the repo root, as a background task of the orchestrating session, under caffeinate:
#   caffeinate -is bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] [--guard MIN] [--new-go STAMP]
#   --in DIR       a fresh, empty, durable folder: the launch record goes there (it becomes the session's IN)
#   --every MIN    minutes between rounds (default 15)
#   --hours H      stop after H hours without capacity (default 8)
#   --guard MIN    the idle guard's window after CREATED (default 20)
#   --new-go STAMP the newest "Owner's go" heading's UTC time (YYYY-MM-DDTHH:MMZ), to run after an earlier go was used
#   (--watchdog-for PID is internal: the retry starts its own watchdog with it. Never run it by hand.)
#
# One session per go: the GO is always the newest stamp in an "Owner's go" heading of RUN-STATE, and --new-go must
# be that stamp, nothing else. Every "Owner's go" heading must carry its UTC time as YYYY-MM-DDTHH:MMZ, or it stops.
# It refuses to start while ~/.gcs-n51-created exists (written at CREATED, or as CREATED=MAYBE when a stop may have
# left a VM: ZONE, CREATED, GO, AT, WHY), unless --new-go is given and the newest stamp is newer than the file's GO
# (an older file's date-only GO needs a go on a later day).
#
# Before any create: no test-hook variable (GCS_*) is set unless GCS_TEST_HOOKS=1; no create of an earlier copy was
# left in flight (~/.gcs-n51-inflight, checked before the lock: it becomes the MAYBE gate and it stops, or, while
# that copy's watchdog still checks it, it stops and touches nothing); perl is there; the watchdog runs (started
# before the lock and the firewall check, so a kill at any later point leaves no stale lock); one copy at a time (the
# lock dir ~/.gcs-n51-retry.lock, with an owner file); and the firewall rule gcs-n51-ssh allows this laptop's public
# IPv4 (curl -4 ifconfig.me; neither address is printed). The watchdog is this script with --watchdog-for <the
# retry's pid>, started by a double fork (perl forks, the child calls setsid and execs, the parent exits at once)
# under caffeinate -is, so it is reparented to launchd at once and neither a process-group kill nor a walk of the
# retry's children by ppid reaches it. Its output goes to ~/gcs-n51-watchdog-<UTC stamp>.log. It waits while the
# retry's pid still runs retry-create.sh. When that pid is gone without its own exit (SIGKILL, the task killed), it
# takes over (WATCHDOG-TAKEOVER): with ~/.gcs-n51-inflight there it runs the 2-minute check below itself; after a
# create was sent and with none in flight it runs the hidden-VM check once; then it adopts a VM that landed (the
# guard, CREATED in its log) or writes the MAYBE gate, and removes the dead retry's lock. Killed at CREATED after the
# guard was launched (before GUARD-START, or during the firewall re-check), the guard has the VM: the watchdog waits
# for GUARD-START, checks the session file names the guard, checks the firewall again and prints the CREATED line in
# its own log (WATCHDOG-HANDOVER).
#
# Each round tries the D-27 zones in order with the README's create command unchanged (every cost-guard flag) and
# that region's subnet, each under a time-out (GCS_CREATE_TIMEOUT_S, 600). Before EVERY create it checks instances
# list (before the first create any gcs-n51 stops it; after it, one created since the first create began is
# CREATED-AFTER-ERROR and adopted), that no insert operation is pending, and that no other `compute instances
# [c]reate` runs (pgrep: 0 stop, 1 go on, else error). Each list is cut off after GCS_DESCRIBE_TIMEOUT_S (60). A
# stockout or resource-exhausted error (not a quota error) moves on to the next zone. Any other error, a time-out, or
# a TERM, HUP or INT while the create is in flight (the create is stopped; CREATE-INTERRUPTED if nothing landed): for
# up to 2 min it polls instances list and pending inserts; a gcs-n51 in that zone created after the try began is
# CREATED-AFTER-ERROR and taken as created, else it stops. Once a create has been sent, a TERM, HUP or INT at any
# other time (a check, between zones, between rounds) runs the hidden-VM check once: a gcs-n51 created since the first
# create is adopted, any other one or a pending insert writes the MAYBE gate, and with neither it stops with the go
# unused. The same check runs once more before NO-CAPACITY. Once a create has been sent, every stop that may have
# left a VM writes the MAYBE gate and prints MAYBE-GATE <zone>.
#
# At CREATED: ~/.gcs-n51-created, ~/gcs-n51-session.env (ZONE, VM, REGION, SUBNET, KEY_EXP, IN; then GUARD_PID and
# GUARD_LOG, and after GUARD-RELEASED the guard adds WATCH_PID and WATCH_LOG; any older file is overwritten), the
# creationTimestamp (up to 5 reads; else the one in launch-check.yaml; else the guard gets --created-before the time
# the create returned or the VM was seen), DIR/launch-check.yaml and LAUNCH-CHECK-OK or LAUNCH-CHECK-WRONG; after a
# CREATED-AFTER-ERROR, up to 3 min for the VM to be RUNNING with an external IP (VM-RUNNING or VM-NOT-RUNNING, no
# stop); and one `gcloud compute ssh ... --command=true` (KEY-PUSH or KEY-PUSH-FAILED): the session's key goes into
# the project metadata once, before the guard's first ssh and the orchestrator's first scp, so the two never push it
# at once. Then runbook/idle-guard.sh starts by the same double fork (nohup, perl, setsid, caffeinate -is; output in a
# fresh ~/gcs-n51-guard-<UTC stamp>.log, its name in the inflight file before the fork); the fork's parent appends
# GUARD_PID to the inflight file before the guard may exec, and the guard appends its own GUARD_PID and GUARD_LOG to
# the session file at GUARD-START. Once it has logged GUARD-START, this checks the firewall again (FIREWALL-WARNING if
# it no longer fits), prints
#   CREATED <zone> IN=<dir> GUARD-PID=<pid> GUARD-LOG=<file>
# and exits 0 at once: the background task's completion is the orchestrator's CREATED signal. ~/.gcs-n51-inflight
# is kept from CREATED until the CREATED line is printed, so a kill in that time is the watchdog's to finish.
#
# Exit: 0 CREATED (the guard runs on); 1 unexpected error (retry stopped; CREATED-UNGUARDED if the guard did not
# start); 2 usage (or a test hook in a real run); 3 stopped before a create, or by a signal with no create in flight
# (a VM exists, an insert is pending, another create or retry runs, the firewall does not fit, an earlier create was
# left in flight, or no go is left); 6 no capacity within --hours.
# Test hooks (seconds), refused unless GCS_TEST_HOOKS=1 and then named on stderr: GCS_MINUTE_S (one minute, 60),
# GCS_RETRY_PAUSE_S (10), GCS_GUARD_START_S (10), GCS_CREATE_TIMEOUT_S (600), GCS_DESCRIBE_TIMEOUT_S (60, each
# describe and list), GCS_SSH_TIMEOUT_S (90, the key push), GCS_WATCHDOG_POLL_S (1); the guard's own (GCS_CAP_S) in
# runbook/idle-guard.sh. GCS_RETRY_LOG (default ~/gcs-n51-retry.log), GCS_RUN_STATE (default
# specs/N5.1-realvm/RUN-STATE.md).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
VM=gcs-n51
FW_RULE=gcs-n51-ssh
ZONES="us-central1-a us-central1-b us-central1-c us-east4-a us-east4-c us-east1-b us-east1-c us-east1-d us-west1-a us-west1-b us-west1-c"
LAUNCH_FORMAT="yaml(creationTimestamp,machineType,zone,status,scheduling.automaticRestart,scheduling.instanceTerminationAction,scheduling.maxRunDuration,scheduling.onHostMaintenance,scheduling.provisioningModel,shieldedInstanceConfig.enableSecureBoot,resourceStatus.scheduling.terminationTimestamp)"
SESSION_FILE="$HOME/gcs-n51-session.env"
CREATED_FILE="$HOME/.gcs-n51-created"
INFLIGHT_FILE="$HOME/.gcs-n51-inflight"
LOG="${GCS_RETRY_LOG:-$HOME/gcs-n51-retry.log}"
LOCK="$HOME/.gcs-n51-retry.lock"
RUN_STATE="${GCS_RUN_STATE:-$HERE/../specs/N5.1-realvm/RUN-STATE.md}"
MIN_S="${GCS_MINUTE_S:-60}"
PAUSE_S="${GCS_RETRY_PAUSE_S:-10}"
GUARD_START_S="${GCS_GUARD_START_S:-10}"
CREATE_TIMEOUT_S="${GCS_CREATE_TIMEOUT_S:-600}"
DESCRIBE_TIMEOUT_S="${GCS_DESCRIBE_TIMEOUT_S:-60}"
SSH_TIMEOUT_S="${GCS_SSH_TIMEOUT_S:-90}"
WD_POLL_S="${GCS_WATCHDOG_POLL_S:-1}"
SLACK_S=60  # clock skew allowed when telling whether a VM was created after a try began
STAMP_RE='[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z'

usage() {
  echo "usage: bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] [--guard MIN] [--new-go YYYY-MM-DDTHH:MMZ]" >&2
  echo "  defaults: --every 15 --hours 8 --guard 20 (runbook/README.md, Retry for capacity)" >&2
  exit 2
}
bad() { echo "retry-create.sh: $*" >&2; usage; }
whole() { case "$2" in '' | *[!0-9]*) bad "$1 must be a whole number, got '$2'" ;; esac; [ "$2" -ge 1 ] || bad "$1 must be at least 1"; }
is_stamp() { case "$1" in [0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]Z) return 0 ;; esac; return 1; }
is_date() { case "$1" in [0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]) return 0 ;; esac; return 1; }

IN="" EVERY=15 HOURS=8 GUARD=20 NEW_GO="" WATCH_PID=""
while [ $# -gt 0 ]; do
  case "$1" in
    --in) [ $# -ge 2 ] || bad "--in needs a folder"; IN="$2"; shift ;;
    --every) [ $# -ge 2 ] || bad "--every needs minutes"; EVERY="$2"; shift ;;
    --hours) [ $# -ge 2 ] || bad "--hours needs hours"; HOURS="$2"; shift ;;
    --guard) [ $# -ge 2 ] || bad "--guard needs minutes"; GUARD="$2"; shift ;;
    --new-go) [ $# -ge 2 ] || bad "--new-go needs a UTC time"; NEW_GO="$2"; shift ;;
    --watchdog-for) [ $# -ge 2 ] || bad "--watchdog-for needs a pid"; WATCH_PID="$2"; shift ;;
    -h | --help) usage ;;
    *) bad "unknown argument: $1" ;;
  esac
  shift
done
# Test hooks shorten every wait and move every file: a real run takes none (they are named, never their values).
hooks=""
for v in $(compgen -e); do
  case "$v" in GCS_TEST_HOOKS) ;; GCS_*) hooks="$hooks $v" ;; esac
done
hooks="${hooks# }"
if [ -n "$hooks" ]; then
  if [ "${GCS_TEST_HOOKS:-}" = 1 ]; then
    echo "retry-create.sh: test hooks in use (GCS_TEST_HOOKS=1): $hooks" >&2
  else
    bad "test-hook variables are set ($hooks): a real run takes none, so unset them (only the test suite sets GCS_TEST_HOOKS=1)"
  fi
fi
[ -n "$IN" ] || bad "--in DIR is required"
whole --every "$EVERY"; whole --hours "$HOURS"; whole --guard "$GUARD"
[ -z "$NEW_GO" ] || is_stamp "$NEW_GO" || bad "--new-go must be the go's UTC time as YYYY-MM-DDTHH:MMZ, got '$NEW_GO'"
case "$WATCH_PID" in *[!0-9]*) bad "--watchdog-for needs a pid" ;; esac
case "$MIN_S" in '' | *[!0-9]*) bad "GCS_MINUTE_S must be whole seconds" ;; esac
whole GCS_CREATE_TIMEOUT_S "$CREATE_TIMEOUT_S"; whole GCS_DESCRIBE_TIMEOUT_S "$DESCRIBE_TIMEOUT_S"
whole GCS_SSH_TIMEOUT_S "$SSH_TIMEOUT_S"
for v in "$PAUSE_S" "$GUARD_START_S" "$WD_POLL_S"; do
  case "$v" in '' | *[!0-9.]*) bad "GCS_RETRY_PAUSE_S, GCS_GUARD_START_S and GCS_WATCHDOG_POLL_S must be seconds" ;; esac
done
[ -d "$IN" ] || bad "--in $IN is not a folder (make a fresh, empty one)"
[ -z "$(ls -A "$IN")" ] || bad "--in $IN is not empty: it would hold this launch's record (use a fresh folder)"
IN="$(cd "$IN" && pwd)"

say() { printf '==> %s\n' "$*"; }
utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
# The laptop's date is BSD's (macOS); a CI runner's is GNU's or uutils'. BSD_DATE=1 picks the BSD forms, which are what
# the laptop runs. The other forms give the same epoch for the same stamp and refuse what the BSD forms refuse: the
# stamp's exact shape is checked first, since `date -d ''` gives today's midnight, not an error (L-26).
BSD_DATE=0
if date -j -f %s 0 +%s > /dev/null 2>&1; then BSD_DATE=1; fi
# utc_epoch FMT TS: TS read as FMT ('%Y-%m-%dT%H:%M:%SZ' or '%Y-%m-%dT%H:%M:%S%z') in epoch seconds; empty if unreadable.
utc_epoch() {
  local shape='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}'
  case "$1" in
    '%Y-%m-%dT%H:%M:%SZ') shape="${shape}Z\$" ;;
    '%Y-%m-%dT%H:%M:%S%z') shape="${shape}[+-][0-9]{4}\$" ;;
    *) return 0 ;;
  esac
  if [ "$BSD_DATE" = 1 ]; then
    date -j -u -f "$1" "$2" +%s 2> /dev/null || true
    return 0
  fi
  [[ "$2" =~ $shape ]] || return 0
  date -u -d "$2" +%s 2> /dev/null || true
}
log_line() { printf '%s %s\n' "$(utc)" "$*" >> "$LOG"; }
stop() {  # stop CODE WHY
  printf 'STOPPED: %s\n' "$2" >&2
  log_line "STOPPED (exit $1): $2"
  exit "$1"
}
# field KEY FILE: the first KEY=value in FILE ('' if none).
field() { { sed -n "s/^$1=//p" "$2" 2> /dev/null || true; } | head -n 1; }
# runs PID PATTERN: 0 if PID is alive and its command line contains PATTERN (never a reused pid of another program).
runs() {
  if [ -z "$1" ] || ! kill -0 "$1" 2> /dev/null; then return 1; fi
  case "$(ps -p "$1" -o command= 2> /dev/null)" in *"$2"*) return 0 ;; esac
  return 1
}

LOCK_OURS=0 CREATED_ZONE="" GUARD_STARTED=0 GATE_DONE=0 INFLIGHT_OURS=0 MAYBE_WHY="" MAYBE_ZONE="" FIRST_TRY="" SEEN_AT=""
SIG="" STOP_ON_SIG=0 CHILD_PID="" LIMIT_HIT="" GO="" WD_PID="" AFTER_ERROR=0
# shellcheck disable=SC2329  # run by the EXIT trap
on_exit() {
  local rc=$?
  trap - TERM HUP INT
  if [ -n "$CHILD_PID" ]; then kill "$CHILD_PID" 2> /dev/null || true; fi
  if [ "$GATE_DONE" = 0 ] && { [ "$INFLIGHT_OURS" = 1 ] || [ -n "$MAYBE_WHY" ]; }; then
    printf 'ZONE=%s\nCREATED=MAYBE\nGO=%s\nAT=%s\nWHY=%s\n' "${MAYBE_ZONE:-unknown}" "$GO" "$(utc)" \
      "${MAYBE_WHY:-a create was sent and the retry ended (exit $rc) before its outcome was known}" > "$CREATED_FILE" || true
    echo "MAYBE-GATE ${MAYBE_ZONE:-unknown}: $CREATED_FILE written with CREATED=MAYBE: this stop uses the go. Run the three checks now (README, Retry for capacity) and delete any $VM by hand (README Step 7)"
    log_line "MAYBE-GATE zone=${MAYBE_ZONE:-unknown} exit=$rc: ${MAYBE_WHY:-create outcome unknown}" || true
  fi
  if [ "$INFLIGHT_OURS" = 1 ]; then rm -f "$INFLIGHT_FILE"; fi
  if [ "$LOCK_OURS" = 1 ]; then rm -f "$LOCK/owner"; rmdir "$LOCK" 2> /dev/null || true; fi
  if [ -n "$CREATED_ZONE" ] && [ "$GUARD_STARTED" = 0 ]; then
    echo "CREATED-UNGUARDED $CREATED_ZONE: the VM exists and no guard runs; delete it by hand (README Step 7)"
    log_line "CREATED-UNGUARDED zone=$CREATED_ZONE vm=$VM exit=$rc: delete it by hand (README Step 7)" || true
  fi
  if [ -n "$WATCH_PID" ]; then log_line "WATCHDOG-EXIT code=$rc" || true; fi
}
trap on_exit EXIT
# record_signals: from the moment a create is sent until the retry stops or hands over, a TERM, HUP or INT is noted
# and acted on (a create in flight is stopped, then checked; at any other time the hidden-VM check runs) instead of
# killing the retry with a create of unknown outcome.
record_signals() { trap 'SIG=TERM' TERM; trap 'SIG=HUP' HUP; trap 'SIG=INT' INT; }

# with_timeout SECS CMD...: run CMD, stopped after SECS seconds (returns 124, LIMIT_HIT=timeout) or, while
# STOP_ON_SIG=1, as soon as a signal was noted (returns 124, LIMIT_HIT=signal). CMD runs in the background of THIS
# shell, so a trap runs within 0.1 s. macOS has no timeout(1).
with_timeout() {
  local limit=$(($1 * 10)) waited=0 rc=0
  shift
  LIMIT_HIT=""
  "$@" &
  CHILD_PID=$!
  while kill -0 "$CHILD_PID" 2> /dev/null; do
    if [ "$STOP_ON_SIG" = 1 ] && [ -n "$SIG" ]; then LIMIT_HIT="signal"; fi
    if [ "$waited" -ge "$limit" ]; then LIMIT_HIT="timeout"; fi
    if [ -n "$LIMIT_HIT" ]; then
      kill "$CHILD_PID" 2> /dev/null || true
      wait "$CHILD_PID" 2> /dev/null || true
      CHILD_PID=""
      return 124
    fi
    sleep 0.1
    waited=$((waited + 1))
  done
  wait "$CHILD_PID" || rc=$?
  CHILD_PID=""
  if [ "$STOP_ON_SIG" = 1 ] && [ -n "$SIG" ]; then LIMIT_HIT="signal"; fi
  return "$rc"
}
# nap SECS: a sleep a noted TERM, HUP or INT cuts short (bash runs a trap only between commands; wait is one).
nap() {
  local p
  sleep "$1" &
  p=$!
  wait "$p" || true
  kill "$p" 2> /dev/null || true
}

# detach PIDFILE RECFILE RECKEY CMD...: run CMD in its own session, reparented to launchd at once (a double fork:
# perl forks, the child calls setsid and execs CMD, the parent writes the child's pid to PIDFILE and exits at once),
# so neither a kill of this script's process group nor a walk of its children by ppid reaches it (L-21, L-22). nohup
# for a hangup. With RECFILE (not ''), the parent also appends RECKEY=<pid> to it, and the child waits on a pipe for
# the parent's go before it execs: CMD runs only once its pid is recorded, so a kill at any point never leaves a CMD
# whose pid is not in RECFILE (the review of 4a3bce3, minor 1). Output and input: the caller's redirections.
detach() {
  local pf="$1" rec="$2" key="$3"
  shift 3
  # shellcheck disable=SC2016  # perl code in single quotes, not shell
  nohup perl -MPOSIX -e '
    my ($pf, $rec, $key) = splice(@ARGV, 0, 3);
    pipe(my $r, my $w) or die "pipe: $!\n";
    my $pid = fork();
    defined $pid or die "fork: $!\n";
    if ($pid) {
      close($r);
      open(my $fh, ">", $pf) or die "pid file: $!\n";
      print $fh "$pid\n";
      close($fh) or die "pid file: $!\n";
      if ($rec ne "") {
        open(my $rh, ">>", $rec) or die "record: $!\n";
        print $rh "$key=$pid\n";
        close($rh) or die "record: $!\n";
      }
      print $w "go\n";
      close($w) or die "go: $!\n";
      exit 0;
    }
    close($w);
    defined(POSIX::setsid()) or die "setsid: $!\n";
    my $go = <$r>;
    exit 1 unless defined($go) && $go eq "go\n";
    close($r);
    exec { $ARGV[0] } @ARGV or die "exec: $!\n";' -- "$pf" "$rec" "$key" "$@"
}

# fw_fits: 0 the firewall rule allows this laptop's public IPv4 as a /32, 1 it does not, 2 cannot tell. Neither the
# rule's ranges nor the address is printed or logged.
fw_fits() {
  local f ranges ip
  f="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-fw.XXXXXX")"
  if ! with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute firewall-rules describe "$FW_RULE" --format='value(sourceRanges)' > "$f" 2> /dev/null; then
    rm -f "$f"
    return 2
  fi
  ranges="$(tr ',' ';' < "$f" | tr -d ' \n')"
  rm -f "$f"
  ip="$(curl -4 -fsS --max-time 20 https://ifconfig.me 2> /dev/null)" || return 2
  case "$ip" in '' | *[!0-9.]*) return 2 ;; esac
  case ";$ranges;" in *";$ip/32;"*) return 0 ;; esac
  return 1
}

region_of() { echo "${1%-*}"; }
subnet_of() {
  if [ "$1" = us-central1 ]; then echo gcs-n51-subnet; else echo "gcs-n51-subnet-$1"; fi
}

# ts_epoch TS: a creationTimestamp (2026-12-09T05:10:00.000-08:00 or ...Z) as epoch seconds; empty if unreadable.
ts_epoch() {
  local t="$1" base off
  base="${t:0:19}"
  case "$t" in
    *Z) off="+0000" ;;
    *[+-][0-9][0-9]:[0-9][0-9]) off="${t: -6}"; off="${off%:*}${off#*:}" ;;
    *) return 0 ;;
  esac
  utc_epoch '%Y-%m-%dT%H:%M:%S%z' "$base$off"
}

# list_vms: VMS is what instances list shows for gcs-n51 (name, zone, creationTimestamp a line); returns 1 if the
# list failed or was cut off (after GCS_DESCRIBE_TIMEOUT_S, or by a noted signal while STOP_ON_SIG=1).
VMS=""
list_vms() {
  local f rc=0
  f="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-list.XXXXXX")"
  with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute instances list --filter="name=$VM" --format='value(name,zone.basename(),creationTimestamp)' > "$f" 2> /dev/null || rc=1
  VMS="$(cat "$f")"
  rm -f "$f"
  return "$rc"
}

# ops_check: 0 no insert is pending, 1 one is (OPS says which), 2 the operations list failed or was cut off.
OPS=""
ops_check() {
  local f rc=0
  f="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-ops.XXXXXX")"
  with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute operations list --filter='operationType=insert AND status!=DONE' --format='value(name,targetLink)' > "$f" 2> /dev/null || rc=2
  OPS="$(tr '\t\n' '  ' < "$f")"
  rm -f "$f"
  [ "$rc" -eq 0 ] || return 2
  [ -z "$OPS" ] || return 1
  return 0
}

# find_new_vm ZONE SINCE: sets FOUND to new (a gcs-n51 in ZONE, or in any D-27 zone if ZONE is empty, created at or
# after SINCE less the slack), other (a gcs-n51 that is not that), none, or unknown (the list failed); FOUND_ZONE,
# FOUND_LIST (what the list showed, one line). On new, SEEN_AT is the time it was seen.
FOUND="" FOUND_ZONE="" FOUND_LIST=""
find_new_vm() {
  local want="$1" since="$2" name z ts e
  FOUND=none FOUND_ZONE="" FOUND_LIST=""
  if ! list_vms; then
    FOUND=unknown
    return 0
  fi
  [ -n "$VMS" ] || return 0
  FOUND=other FOUND_LIST="$(printf '%s' "$VMS" | tr '\t\n' '  ')"
  while IFS="$(printf '\t')" read -r name z ts; do
    [ "$name" = "$VM" ] || continue
    case " $ZONES " in *" $z "*) ;; *) continue ;; esac
    [ -z "$want" ] || [ "$z" = "$want" ] || continue
    e="$(ts_epoch "$ts")"
    if [ -n "$e" ] && [ "$e" -ge $((since - SLACK_S)) ]; then
      FOUND=new FOUND_ZONE="$z" SEEN_AT="$(utc)"
      return 0
    fi
  done <<< "$VMS"
}

# hidden_check WHY: once a create has been sent and none is in flight, a stop (a noted signal, or the watchdog after
# a kill) first looks once for a VM a stockout reply hid: adopted if new since the first create, else the MAYBE gate
# if any gcs-n51 or a pending insert is seen, else it stops with the go unused.
hidden_check() {
  local why="$1" ops_rc=0
  STOP_ON_SIG=0
  say "$why, with no create in flight: one check that no $VM landed unseen"
  log_line "HIDDEN-CHECK: $why"
  find_new_vm "" "$FIRST_TRY"
  case "$FOUND" in
    new)
      log_line "CREATED-AFTER-ERROR zone=$FOUND_ZONE vm=$VM: found by the check after: $why"
      echo "CREATED-AFTER-ERROR $FOUND_ZONE"
      AFTER_ERROR=1
      on_created "$FOUND_ZONE"
      ;;
    other)
      MAYBE_WHY="a $VM VM is listed at the check after: $why ($FOUND_LIST)"
      stop 3 "$why; a $VM VM exists that this retry did not create ($FOUND_LIST), or whose time cannot be read: it may be UNGUARDED; check it by hand (README Step 7)"
      ;;
    unknown)
      MAYBE_WHY="instances list failed at the check after: $why"
      stop 1 "$why; gcloud compute instances list failed: cannot confirm no VM landed; a VM may be UNGUARDED. Check by hand (README Step 7)"
      ;;
  esac
  ops_check || ops_rc=$?
  if [ "$ops_rc" -ne 0 ]; then
    MAYBE_WHY="an insert is pending, or the operations list failed, at the check after: $why"
    stop 1 "$why; an insert is not DONE or the operations list failed (${OPS:-operations list failed}): a VM may still land UNGUARDED. Check by hand (README Step 7)"
  fi
  stop 3 "$why; no create was in flight, no $VM is listed and no insert is pending: the go is unused"
}
signal_stop() { hidden_check "stopped by SIG$SIG"; }

# The three checks before every create (README, Fallback region, step 0). Any doubt stops the retry; once a create
# has been sent, a doubt about a VM writes the MAYBE gate, and a noted signal cuts a check short (hidden_check).
precheck() {
  local rc=0 ops_rc=0
  if [ -z "$FIRST_TRY" ]; then
    list_vms || stop 1 "gcloud compute instances list failed or did not return within ${DESCRIBE_TIMEOUT_S} s: cannot tell whether a $VM VM exists"
    [ -z "$VMS" ] || stop 3 "a $VM instance exists ($(printf '%s' "$VMS" | tr '\t\n' '  ')) before this retry sent any create: it is not this retry's. Check it by hand (README Step 7)"
  else
    STOP_ON_SIG=1
    find_new_vm "" "$FIRST_TRY"
    [ "$LIMIT_HIT" != signal ] || signal_stop
    STOP_ON_SIG=0
    case "$FOUND" in
      new)
        log_line "CREATED-AFTER-ERROR zone=$FOUND_ZONE vm=$VM: found by the check before the next create"
        echo "CREATED-AFTER-ERROR $FOUND_ZONE"
        AFTER_ERROR=1
        on_created "$FOUND_ZONE"
        ;;
      other)
        MAYBE_WHY="a $VM VM is listed after a create was sent ($FOUND_LIST)"
        stop 3 "a $VM instance exists after this retry sent a create ($FOUND_LIST): it may be UNGUARDED. Check it by hand and delete it if it is ours (README Step 7)"
        ;;
      unknown)
        MAYBE_WHY="instances list failed after a create was sent"
        stop 1 "gcloud compute instances list failed or did not return within ${DESCRIBE_TIMEOUT_S} s after a create was sent: cannot tell whether a $VM VM exists; it may be UNGUARDED. Check by hand (README Step 7)"
        ;;
    esac
  fi
  [ -z "$FIRST_TRY" ] || STOP_ON_SIG=1
  ops_check || ops_rc=$?
  [ "$LIMIT_HIT" != signal ] || signal_stop
  STOP_ON_SIG=0
  case "$ops_rc" in
    2)
      [ -z "$FIRST_TRY" ] || MAYBE_WHY="operations list failed after a create was sent"
      stop 1 "gcloud compute operations list failed or did not return within ${DESCRIBE_TIMEOUT_S} s: cannot tell whether an insert is pending"
      ;;
    1)
      [ -z "$FIRST_TRY" ] || MAYBE_WHY="an insert is pending after a create was sent"
      stop 3 "an insert operation is not DONE ($OPS): a $VM VM may land UNGUARDED; wait for it, then check instances list"
      ;;
  esac
  pgrep -f 'compute instances [c]reate' > /dev/null 2>&1 || rc=$?
  case "$rc" in
    0) stop 3 "another 'gcloud compute instances create' is running (pgrep -fl 'compute instances [c]reate')" ;;
    1) ;;
    *) stop 1 "pgrep failed (exit $rc): cannot tell whether another create is running" ;;
  esac
}

# after_error ZONE SINCE RC HOW: the create failed with an error that is not a stockout (HOW=error), did not return
# in time (timeout), a signal stopped it (signal), or the retry was killed while it was in flight or being checked
# (killed: the watchdog). Poll for up to 2 min for a VM that landed anyway; returns if one landed in ZONE
# (CREATED-AFTER-ERROR), stops otherwise (the MAYBE gate is written on exit). Signals are only noted meanwhile.
after_error() {
  local zone="$1" since="$2" rc="$3" how="$4" until_t ops="" what ops_rc
  case "$how" in
    signal) what="the retry got SIG$SIG while the create in $zone was in flight (the create was stopped)" ;;
    timeout) what="the create in $zone did not return within ${CREATE_TIMEOUT_S} s (it was stopped)" ;;
    killed) what="the retry (pid $WATCH_PID) ended while its create in $zone was in flight or being checked" ;;
    *) what="the create in $zone failed (exit $rc), not a stockout" ;;
  esac
  MAYBE_WHY="$what"
  STOP_ON_SIG=0
  until_t=$(($(date +%s) + 2 * MIN_S))
  say "$what: checking for up to 2 min that no VM landed anyway"
  while :; do
    find_new_vm "$zone" "$since"
    case "$FOUND" in
      new)
        log_line "CREATED-AFTER-ERROR zone=$zone vm=$VM: $what, but the VM landed"
        echo "CREATED-AFTER-ERROR $zone"
        AFTER_ERROR=1
        return 0
        ;;
      other)
        [ "$how" != signal ] || echo "CREATE-INTERRUPTED $zone"
        stop 1 "$what, and a $VM VM exists that is not this try's ($FOUND_LIST): it is UNGUARDED; check it and delete it by hand if it is ours (README Step 7)"
        ;;
    esac
    ops_rc=0
    ops_check || ops_rc=$?
    case "$ops_rc" in 0) ops="" ;; 1) ops="$OPS" ;; *) ops="operations list failed" ;; esac
    [ "$(date +%s)" -le "$until_t" ] || break  # past it, not at it: whole seconds must never cut the 2 min short
    sleep "$PAUSE_S"
  done
  [ "$how" != signal ] || echo "CREATE-INTERRUPTED $zone"
  if [ -n "$ops" ] || [ "$FOUND" = unknown ]; then
    stop 1 "$what; after 2 min an insert is still not DONE or the checks fail (${ops:-instances list failed}): a VM may still land UNGUARDED. Check gcloud compute instances list --filter=name=$VM by hand and delete it (README Step 7)"
  fi
  stop 1 "$what; no $VM landed in 2 min (output above). The go counts as used (MAYBE gate)"
}

# inflight ZONE BEGAN [STAGE]: the record a kill leaves for the watchdog and for the next start.
inflight() {
  printf 'ZONE=%s\nGO=%s\nAT=%s\nPID=%s\nBEGAN=%s\nFIRST=%s\nWATCHDOG=%s\nSTAGE=%s\n' "$1" "$GO" "$(utc)" "$$" "$2" \
    "${FIRST_TRY:-$2}" "$WD_PID" "${3:-create}" > "$INFLIGHT_FILE"
  INFLIGHT_OURS=1
}

# try_create ZONE: sets RESULT to created or stockout; exits on any other outcome unless the VM landed anyway.
RESULT=""
try_create() {
  local zone="$1" region subnet out rc=0 began how=error
  region="$(region_of "$zone")"
  subnet="$(subnet_of "$region")"
  out="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-create.XXXXXX")"
  say "create $VM in $zone (subnet $subnet)"
  began="$(date +%s)"
  if [ -z "$FIRST_TRY" ]; then
    FIRST_TRY="$began"
    printf 'FIRST=%s\n' "$FIRST_TRY" >> "$LOCK/owner"  # the watchdog's hidden-VM check after a kill between creates
  fi
  record_signals  # from now on, for good: a signal is noted and handled at the next safe point
  inflight "$zone" "$began"
  MAYBE_ZONE="$zone"
  STOP_ON_SIG=1
  with_timeout "$CREATE_TIMEOUT_S" gcloud compute instances create "$VM" \
    --zone="$zone" \
    --machine-type=g2-standard-4 \
    --provisioning-model=STANDARD \
    --maintenance-policy=TERMINATE --no-restart-on-failure \
    --max-run-duration=4h --instance-termination-action=DELETE \
    --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
    --boot-disk-size=100GB --boot-disk-type=pd-balanced --boot-disk-auto-delete \
    --network=gcs-n51-net --subnet="$subnet" --tags=gcs-n51 \
    --no-service-account --no-scopes > "$out" 2>&1 || rc=$?
  STOP_ON_SIG=0
  SEEN_AT="$(utc)"  # the VM, if made, existed by now: the guard's bound if no creationTimestamp can be read
  case "$LIMIT_HIT" in signal | timeout) how="$LIMIT_HIT" ;; esac
  sed 's/^/    /' "$out"
  if [ "$how" = error ] && [ "$rc" -ne 0 ] \
    && ! grep -Eq 'QUOTA_EXCEEDED|[Qq]uota.*exceeded' "$out" \
    && grep -Eq 'ZONE_RESOURCE_POOL_EXHAUSTED|STOCKOUT|RESOURCE_EXHAUSTED|[Rr]esource pool exhausted|does not have enough resources available' "$out"; then
    rm -f "$out" "$INFLIGHT_FILE"
    INFLIGHT_OURS=0
    log_line "STOCKOUT zone=$zone"
    [ -z "$SIG" ] || signal_stop
    RESULT=stockout
    return 0
  fi
  rm -f "$out"
  if [ "$how" != error ] || [ "$rc" -ne 0 ]; then
    after_error "$zone" "$began" "$rc" "$how"
  fi
  RESULT=created
}

# GARG GVAL: the guard's --created (the creationTimestamp read at CREATED, else the one in launch-check.yaml) or,
# failing both, --created-before SEEN_AT.
GARG="" GVAL=""
# on_created ZONE: record the session, push the ssh key once, start the guard in its own session, print the CREATED
# line and exit 0.
on_created() {
  local zone="$1" region subnet stamp created_ts="" tries=0 guard_log pid check f pf
  record_signals  # a TERM now must not leave the VM without its guard: it is noted, the guard starts first
  STOP_ON_SIG=0
  CREATED_ZONE="$zone"
  stamp="$(utc)"
  printf 'ZONE=%s\nCREATED=pending\nGO=%s\nAT=%s\n' "$zone" "$GO" "$stamp" > "$CREATED_FILE"
  GATE_DONE=1
  inflight "$zone" "${FIRST_TRY:-0}" created  # a kill before the guard runs is the watchdog's to finish
  region="$(region_of "$zone")"
  subnet="$(subnet_of "$region")"
  if [ "$BSD_DATE" = 1 ]; then
    KEY_EXP="$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ)"
  else
    KEY_EXP="$(date -u -d "@$(($(date +%s) + 8 * 3600))" +%Y-%m-%dT%H:%M:%SZ)"
  fi
  printf 'ZONE=%s\nVM=%s\nREGION=%s\nSUBNET=%s\nKEY_EXP=%s\nIN=%s\n' "$zone" "$VM" "$region" "$subnet" "$KEY_EXP" "$IN" > "$SESSION_FILE"
  f="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-ts.XXXXXX")"
  while [ "$tries" -lt 5 ]; do
    tries=$((tries + 1))
    : > "$f"
    with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute instances describe "$VM" --zone="$zone" --format='value(creationTimestamp)' > "$f" 2> /dev/null || true
    created_ts="$(head -n 1 "$f")"
    [ -z "$created_ts" ] || break
    [ "$tries" -ge 5 ] || sleep "$PAUSE_S"
  done
  rm -f "$f"
  check=LAUNCH-CHECK-WRONG
  if with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute instances describe "$VM" --zone="$zone" --format="$LAUNCH_FORMAT" > "$IN/launch-check.yaml"; then
    if grep -q 'instanceTerminationAction: DELETE' "$IN/launch-check.yaml" \
      && grep -q "seconds: '14400'" "$IN/launch-check.yaml"; then
      check=LAUNCH-CHECK-OK
    fi
  else
    echo "the launch check failed: run the README's 'Check the cap is set' by hand into $IN" >&2
  fi
  log_line "$check zone=$zone"
  echo "$check"
  GARG=--created GVAL="$created_ts"
  if [ -z "$created_ts" ]; then
    GVAL="$(sed -nE "s/^creationTimestamp: '?([^']*)'?\$/\\1/p" "$IN/launch-check.yaml" 2> /dev/null | head -n 1)"
    if [ -n "$GVAL" ]; then
      echo "cannot read the new VM's creationTimestamp after 5 tries: the guard gets the one in $IN/launch-check.yaml" >&2
    elif [ -n "$SEEN_AT" ]; then
      GARG=--created-before GVAL="$SEEN_AT"
      echo "cannot read the new VM's creationTimestamp (5 tries, nor launch-check.yaml): the guard deletes only a $VM created by $SEEN_AT (when the create returned or the VM was seen)" >&2
    else
      echo "CREATED-NODELETE $zone: no creationTimestamp and no time the VM was seen: no guard can tell it is ours; delete it by hand (README Step 7)"
      log_line "CREATED-NODELETE zone=$zone vm=$VM"
      exit 1  # on_exit prints CREATED-UNGUARDED
    fi
  fi
  if [ "$GARG" = --created ]; then created_ts="$GVAL"; fi
  printf 'ZONE=%s\nCREATED=%s\nGO=%s\nAT=%s\n' "$zone" "${created_ts:-unreadable (made by $GVAL)}" "$GO" "$stamp" > "$CREATED_FILE"
  log_line "CREATED zone=$zone vm=$VM created=${created_ts:-unreadable} guard=$GARG:$GVAL go=$GO in=$IN"
  [ "$AFTER_ERROR" = 0 ] || wait_running "$zone"
  # One key push before both the guard's first ssh and the orchestrator's first scp: gcloud adds the key to the
  # project metadata on the first ssh, and two first pushes at once can make one fail. A failed ssh here is no stop
  # (the VM may still be booting; the key is pushed before the connection is tried).
  if with_timeout "$SSH_TIMEOUT_S" gcloud compute ssh "$VM" --zone="$zone" --quiet --ssh-key-expiration="$KEY_EXP" \
    --ssh-flag=-oConnectTimeout=20 --command=true > /dev/null 2>&1; then
    log_line "KEY-PUSH zone=$zone: the session's ssh key is in the project metadata and ssh works"
  else
    log_line "KEY-PUSH-FAILED zone=$zone: the first ssh failed or timed out (the VM may still be booting); the guard polls on"
  fi
  guard_log="$HOME/gcs-n51-guard-$(date -u +%Y%m%dT%H%M%SZ).log"
  printf 'GUARD_LOG=%s\n' "$guard_log" >> "$INFLIGHT_FILE"  # before the fork: a kill from here on is the watchdog's
  pf="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-pid.XXXXXX")"
  # A double fork into its own session (detach), under caffeinate -is, which execs the guard (its pid stays the
  # guard's bash) and keeps the laptop awake. The helper appends GUARD_PID to the inflight file before the guard can
  # run, so the watchdog never starts a second guard (the review of 4a3bce3, minor 1). The guard gets its own log's
  # name as an argument (it never reads the file).
  # shellcheck disable=SC2094
  detach "$pf" "$INFLIGHT_FILE" GUARD_PID caffeinate -is bash "$HERE/idle-guard.sh" --zone "$zone" --vm "$VM" \
    "$GARG" "$GVAL" --guard "$GUARD" --key-exp "$KEY_EXP" --guard-log "$guard_log" \
    >> "$guard_log" 2>&1 < /dev/null || exit 1  # on_exit: CREATED-UNGUARDED
  pid="$(head -n 1 "$pf" 2> /dev/null || true)"
  rm -f "$pf"
  [ -n "$pid" ] || exit 1
  wait_guard_start "$guard_log" "$pid" || exit 1  # on_exit prints CREATED-UNGUARDED
  GUARD_STARTED=1
  guard_to_session "$pid" "$guard_log"
  log_line "GUARD-LAUNCHED zone=$zone pid=$pid log=$guard_log${SIG:+ (SIG$SIG noted during CREATED: the guard was started first)}"
  created_line "$zone" "$pid" "$guard_log"
  exit 0
}

# wait_running ZONE: on the CREATED-AFTER-ERROR path the VM may still be booting: up to 3 min for RUNNING with an
# external IP before the key push (the review of 4a3bce3, minor 5). Never a stop; neither value is printed.
wait_running() {
  local zone="$1" until_t f st ip n=0
  until_t=$(($(date +%s) + 3 * MIN_S))
  f="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-boot.XXXXXX")"
  while :; do
    n=$((n + 1))
    : > "$f"
    with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute instances describe "$VM" --zone="$zone" \
      --format='value(status,networkInterfaces[0].accessConfigs[0].natIP)' > "$f" 2> /dev/null || true
    st="" ip=""
    IFS="$(printf '\t')" read -r st ip < "$f" || true
    if [ "$st" = RUNNING ] && [ -n "$ip" ]; then
      rm -f "$f"
      log_line "VM-RUNNING zone=$zone: RUNNING with an external IP (read $n), before the key push"
      return 0
    fi
    [ "$(date +%s)" -le "$until_t" ] || break
    sleep "$PAUSE_S"
  done
  rm -f "$f"
  log_line "VM-NOT-RUNNING zone=$zone: not RUNNING with an external IP after 3 min ($n reads, last status ${st:-unreadable}); the key push goes on"
  echo "the new VM is not RUNNING with an external IP after 3 min (status ${st:-unreadable}): the key push goes on" >&2
}

# wait_guard_start LOG PID: 0 once the guard has logged GUARD-START (within GCS_GUARD_START_S), 1 if not.
wait_guard_start() {
  local waited=0 limit
  limit="$(awk -v s="$GUARD_START_S" 'BEGIN { printf "%d", s * 10 }')"
  until grep -q '^GUARD-START ' "$1" 2> /dev/null; do
    [ "$waited" -lt "$limit" ] || return 1
    sleep 0.1
    waited=$((waited + 1))
  done
}

# guard_to_session PID LOG: the guard appends its own GUARD_PID and GUARD_LOG at GUARD-START; written here only if not.
guard_to_session() {
  grep -q '^GUARD_PID=' "$SESSION_FILE" 2> /dev/null || printf 'GUARD_PID=%s\nGUARD_LOG=%s\n' "$1" "$2" >> "$SESSION_FILE"
}

# created_line ZONE PID LOG: the firewall check again (FIREWALL-WARNING if it no longer fits or cannot be read), then
# the CREATED line, then the inflight file goes: until then a kill is the watchdog's to finish (MAJOR-1 of 4a3bce3).
created_line() {
  local fw=0
  fw_fits || fw=$?
  if [ "$fw" != 0 ]; then
    echo "FIREWALL-WARNING: the rule $FW_RULE does not allow this laptop's public IPv4 now (or it cannot be read): ssh will fail and the guard will delete the VM. Update the rule now (README, Retry for capacity, \"The firewall rule\")"
    log_line "FIREWALL-WARNING zone=$1: the rule does not fit this laptop's public IPv4 (or cannot be read)"
  fi
  echo "CREATED $1 IN=$IN GUARD-PID=$2 GUARD-LOG=$3"
  rm -f "$INFLIGHT_FILE"
  INFLIGHT_OURS=0
}

# ---- the watchdog (--watchdog-for PID): finishes what a retry killed outright left behind -----------------------
# watchdog_handover ZONE PID LOG: the retry was killed at CREATED after its guard was launched (before GUARD-START, or
# during the firewall re-check): the guard has the VM. Wait for its GUARD-START, make sure the session file names it,
# check the firewall again and print the CREATED line the retry could not (MAJOR-1 of the review of 4a3bce3).
watchdog_handover() {
  local z="$1" gp="$2" gl="$3"
  GATE_DONE=1 INFLIGHT_OURS=1  # the gate holds the CREATED already written; the inflight file goes on exit
  if [ -z "$gl" ] || ! wait_guard_start "$gl" "$gp"; then
    echo "CREATED-UNGUARDED $z: the guard (pid $gp) runs but did not log GUARD-START${gl:+ in $gl}; delete the VM by hand (README Step 7)"
    log_line "CREATED-UNGUARDED zone=$z vm=$VM: the watchdog found the guard (pid $gp) without GUARD-START${gl:+ in $gl}"
    exit 1
  fi
  guard_to_session "$gp" "$gl"
  log_line "WATCHDOG-HANDOVER zone=$z guard-pid=$gp log=$gl: the retry (pid $WATCH_PID) was killed at CREATED after its guard started; the CREATED line is in this watchdog's log"
  created_line "$z" "$gp" "$gl"
  log_line "WATCHDOG-END: the guard (pid $gp) has the VM; CREATED printed in the watchdog log"
  exit 0
}

watchdog_main() {
  local p z began gp gl owner waited=0 limit
  log_line "WATCHDOG-START retry-pid=$WATCH_PID pid=$$"
  echo "WATCHDOG-START pid=$$ retry-pid=$WATCH_PID"
  while runs "$WATCH_PID" retry-create.sh; do nap "$WD_POLL_S"; done  # never a reused pid of another program
  owner="$(field PID "$LOCK/owner")"
  if [ -e "$INFLIGHT_FILE" ]; then
    p="$(field PID "$INFLIGHT_FILE")"
    if [ "$p" != "$WATCH_PID" ]; then
      log_line "WATCHDOG-END: $INFLIGHT_FILE names pid ${p:-none}, not the retry $WATCH_PID: not this watchdog's"
      exit 0
    fi
    [ "$owner" != "$WATCH_PID" ] || LOCK_OURS=1  # the dead retry's lock: removed on exit
    gp="$(field GUARD_PID "$INFLIGHT_FILE")"
    gl="$(field GUARD_LOG "$INFLIGHT_FILE")"
    if [ -z "$gp" ] && [ -n "$gl" ]; then  # killed while the guard was being started: its helper may still record it
      limit="$(awk -v s="$GUARD_START_S" 'BEGIN { printf "%d", s * 10 }')"
      while [ -z "$gp" ] && [ "$waited" -lt "$limit" ]; do
        sleep 0.1
        waited=$((waited + 1))
        gp="$(field GUARD_PID "$INFLIGHT_FILE")"
      done
    fi
    if runs "$gp" idle-guard.sh; then
      watchdog_handover "$(field ZONE "$INFLIGHT_FILE")" "$gp" "$gl"  # it always exits
    fi
    z="$(field ZONE "$INFLIGHT_FILE")"
    began="$(field BEGAN "$INFLIGHT_FILE")"
    FIRST_TRY="$(field FIRST "$INFLIGHT_FILE")"
    GO="$(field GO "$INFLIGHT_FILE")"
    INFLIGHT_OURS=1 MAYBE_ZONE="$z"  # on exit: the MAYBE gate unless a VM is adopted
    record_signals
    log_line "WATCHDOG-TAKEOVER zone=$z retry-pid=$WATCH_PID: the retry ended while its create was in flight or being checked"
    echo "WATCHDOG-TAKEOVER $z"
    after_error "$z" "${began:-0}" - killed
    on_created "$z"
  fi
  if [ "$owner" != "$WATCH_PID" ]; then
    log_line "WATCHDOG-END: the retry (pid $WATCH_PID) ended by its own exit, or before it held the lock"
    echo "WATCHDOG-END"
    exit 0
  fi
  LOCK_OURS=1
  FIRST_TRY="$(field FIRST "$LOCK/owner")"
  GO="$(field GO "$LOCK/owner")"
  if [ -z "$FIRST_TRY" ] || [ -e "$CREATED_FILE" ]; then
    log_line "WATCHDOG-END: the retry (pid $WATCH_PID) was killed before any create was sent, or after its outcome was recorded in $CREATED_FILE; its lock is removed"
    echo "WATCHDOG-END"
    exit 0
  fi
  record_signals
  log_line "WATCHDOG-TAKEOVER zone=none retry-pid=$WATCH_PID: the retry was killed between creates"
  echo "WATCHDOG-TAKEOVER none"
  hidden_check "the retry (pid $WATCH_PID) was killed between creates"
}

if [ -n "$WATCH_PID" ]; then
  watchdog_main  # it always exits
fi

# ---- a create an earlier copy left in flight: before the go checks and the lock (its message comes first) -------
if [ -e "$INFLIGHT_FILE" ]; then
  z="$(field ZONE "$INFLIGHT_FILE")"
  g="$(field GO "$INFLIGHT_FILE")"
  p="$(field PID "$INFLIGHT_FILE")"
  wd="$(field WATCHDOG "$INFLIGHT_FILE")"
  if runs "$p" retry-create.sh; then
    stop 3 "another retry-create.sh (pid $p) runs with a create in ${z:-unknown} in flight ($INFLIGHT_FILE): never run two"
  fi
  if runs "$wd" "retry-create.sh --watchdog-for"; then
    stop 3 "an earlier retry (pid ${p:-unknown}) ended while its create in ${z:-unknown} was in flight or being checked ($INFLIGHT_FILE), and its watchdog (pid $wd) is checking it now: a $VM VM may exist. Wait for the watchdog to end (WATCHDOG-TAKEOVER and its outcome in $LOG), then look again; this run touched nothing"
  fi
  if [ ! -e "$CREATED_FILE" ]; then
    printf 'ZONE=%s\nCREATED=MAYBE\nGO=%s\nAT=%s\nWHY=%s\n' "${z:-unknown}" "${g:-unknown}" "$(utc)" \
      "an earlier retry ended while its create was in flight or being checked, and no watchdog finished it" > "$CREATED_FILE"
  fi
  rm -f "$INFLIGHT_FILE"
  echo "MAYBE-GATE ${z:-unknown}: $CREATED_FILE written with CREATED=MAYBE (or kept): the go is used"
  stop 3 "an earlier retry ended while its create in ${z:-unknown} was in flight or being checked ($INFLIGHT_FILE), and no watchdog finished it: a $VM VM may exist UNGUARDED. Run the three checks now (README, Retry for capacity) and delete any $VM by hand (README Step 7)"
fi

# ---- one session per go (B2; M1 of the review of 3212e13): the go is the newest "Owner's go" stamp, nothing else --
go_headings() { grep -E "^#{1,6} .*Owner's go" "$RUN_STATE" 2> /dev/null || true; }
[ -f "$RUN_STATE" ] || stop 3 "RUN-STATE not found at $RUN_STATE: no owner's go can be checked"
heads="$(go_headings)"
undated="$(printf '%s\n' "$heads" | { grep -vE "$STAMP_RE" || true; } | { grep -v '^$' || true; } | head -n 1)"
[ -z "$undated" ] || stop 3 "an \"Owner's go\" heading in RUN-STATE ($RUN_STATE) has no UTC time as YYYY-MM-DDTHH:MMZ ('$undated'): add the time the go was given to the heading"
GO="$(printf '%s\n' "$heads" | { grep -oE "$STAMP_RE" || true; } | sort | tail -n 1)"
[ -n "$GO" ] || stop 3 "RUN-STATE ($RUN_STATE) has no \"Owner's go\" heading with a UTC time: no session is approved"
if [ -n "$NEW_GO" ] && [ "$NEW_GO" != "$GO" ]; then
  stop 3 "--new-go $NEW_GO is not the newest \"Owner's go\" stamp in RUN-STATE ($RUN_STATE), which is $GO: a session runs only under the newest go; record a new go there first"
fi
if [ -e "$CREATED_FILE" ]; then
  used="$(field GO "$CREATED_FILE")"
  maybe=""
  [ "$(field CREATED "$CREATED_FILE")" != MAYBE ] || maybe=" CREATED=MAYBE: a $VM VM may exist UNGUARDED; run the three checks (README, Retry for capacity)."
  if [ -z "$NEW_GO" ]; then
    stop 3 "$CREATED_FILE exists: a CREATED or a MAYBE stop already used the go of ${used:-unknown time} ($(tr '\n' ' ' < "$CREATED_FILE")).$maybe Run again only with --new-go <YYYY-MM-DDTHH:MMZ> for a newer owner's go recorded in RUN-STATE"
  fi
  if is_stamp "$used"; then
    [[ "$GO" > "$used" ]] || stop 3 "--new-go $GO is not newer than the go already used ($used, in $CREATED_FILE)"
  elif is_date "$used"; then  # an older file holds a date only: a go later that same day cannot be told apart
    [[ "${GO%%T*}" > "$used" ]] || stop 3 "--new-go $GO is not newer than the go already used ($used, a date only, in $CREATED_FILE): it must be on a later day"
  else
    stop 3 "$CREATED_FILE has no readable GO: cannot tell whether --new-go $GO is newer; ask the owner"
  fi
  log_line "NEW-GO $GO (the go of $used was used, $CREATED_FILE)"
fi

command -v perl > /dev/null 2>&1 || stop 3 "perl not found: it starts the watchdog and the idle guard in their own sessions (setsid); no create without it"

# ---- the watchdog: before the lock, the firewall check and the first create (a kill from here on leaves no stale
# lock: the watchdog removes the lock its dead retry owned; the review of 4a3bce3, minor 2) -------------------------
wlog="$HOME/gcs-n51-watchdog-$(date -u +%Y%m%dT%H%M%SZ).log"
pf="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-pid.XXXXXX")"
detach "$pf" "" "" caffeinate -is bash "$HERE/retry-create.sh" --watchdog-for "$$" --in "$IN" --guard "$GUARD" \
  >> "$wlog" 2>&1 < /dev/null || stop 3 "the watchdog could not be started (perl): no create without it"
WD_PID="$(head -n 1 "$pf" 2> /dev/null || true)"
rm -f "$pf"
waited=0
limit="$(awk -v s="$GUARD_START_S" 'BEGIN { printf "%d", s * 10 }')"
until grep -q '^WATCHDOG-START ' "$wlog" 2> /dev/null; do
  [ "$waited" -lt "$limit" ] || stop 3 "the watchdog did not start (its log: $wlog): no create without it"
  sleep 0.1
  waited=$((waited + 1))
done
log_line "WATCHDOG-LAUNCHED pid=$WD_PID log=$wlog retry-pid=$$"
say "watchdog pid $WD_PID (its log: $wlog)"

if ! mkdir "$LOCK" 2> /dev/null; then
  holder="$(field PID "$LOCK/owner")"
  stop 3 "another retry-create.sh holds the lock $LOCK${holder:+ (pid $holder)}; if none runs (pgrep -fl retry-[c]reate.sh), remove it with rm -r"
fi
LOCK_OURS=1
printf 'PID=%s\nGO=%s\n' "$$" "$GO" > "$LOCK/owner"

fw=0
fw_fits || fw=$?
case "$fw" in
  1) stop 3 "the firewall rule $FW_RULE does not allow this laptop's current public IPv4 (neither is printed): ssh to a new VM would fail and the guard would delete it. Update the rule first (README, Retry for capacity, \"The firewall rule\"), then run again" ;;
  2) stop 3 "cannot compare the firewall rule $FW_RULE with this laptop's public IPv4 (the describe or curl -4 https://ifconfig.me failed): check both by hand, then run again" ;;
esac

retry_began="$(date +%s)"
end=$((retry_began + HOURS * 60 * MIN_S))
round=0
say "retry: zones $ZONES; every $EVERY min for up to $HOURS h; idle guard $GUARD min; go $GO; log $LOG"
log_line "RETRY-START every=${EVERY}min hours=$HOURS guard=${GUARD}min go=$GO in=$IN"
while :; do
  round=$((round + 1))
  say "round $round ($(utc))"
  for zone in $ZONES; do
    [ -z "$SIG" ] || signal_stop
    precheck
    try_create "$zone"
    if [ "$RESULT" = created ]; then
      on_created "$zone"
    fi
  done
  now="$(date +%s)"
  if [ $((now + EVERY * MIN_S)) -ge "$end" ]; then
    find_new_vm "" "$FIRST_TRY"  # a stockout reply can hide a VM that landed: look once more
    case "$FOUND" in
      new)
        log_line "CREATED-AFTER-ERROR zone=$FOUND_ZONE vm=$VM: found by the last check before NO-CAPACITY"
        echo "CREATED-AFTER-ERROR $FOUND_ZONE"
        AFTER_ERROR=1
        on_created "$FOUND_ZONE"
        ;;
      other)
        MAYBE_WHY="a $VM VM is listed at the last check ($FOUND_LIST)"
        stop 3 "a $VM VM exists that this retry did not create ($FOUND_LIST), or whose time cannot be read: it may be UNGUARDED; check it by hand (README Step 7)"
        ;;
      unknown)
        MAYBE_WHY="instances list failed at the last check"
        stop 1 "gcloud compute instances list failed: cannot confirm no VM landed before NO-CAPACITY; a VM may be UNGUARDED"
        ;;
    esac
    log_line "NO-CAPACITY after $round rounds"
    echo NO-CAPACITY
    exit 6
  fi
  say "no zone had capacity; next round in $EVERY min"
  nap $((EVERY * MIN_S))
  [ -z "$SIG" ] || signal_stop
done
