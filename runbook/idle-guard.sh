#!/usr/bin/env bash
# Laptop only: the idle guard for a VM that runbook/retry-create.sh just created (L-19 to L-22), and, after it lets
# go, the session watch. retry-create.sh starts the guard at CREATED by a double fork (perl forks, the child calls
# setsid and execs `caffeinate -is bash runbook/idle-guard.sh ...`, the parent exits at once), so the guard is in its
# own session and reparented to launchd at once, with its output in a fresh guard log:
#   bash runbook/idle-guard.sh --zone ZONE --vm gcs-n51 (--created TS | --created-before STAMP) --guard MIN --key-exp KEY_EXP [--guard-log FILE]
#   --created         the VM's creationTimestamp read at CREATED ('' if it could not be read: then it never deletes)
#   --created-before  used only when no creationTimestamp could be read at all: the UTC time (YYYY-MM-DDTHH:MM:SSZ)
#                     by which the VM existed (the create returned, or the retry saw it); it deletes only a VM whose
#                     creationTimestamp is at or before that, plus 60 s of clock skew
#   --key-exp         the session's ssh key expiry (UTC, YYYY-MM-DDTHH:MM:SSZ), passed to every ssh as --ssh-key-expiration
#   --guard-log       this guard's own log (its stdout): at GUARD-START it appends GUARD_PID (its own pid) and GUARD_LOG
#                     to ~/gcs-n51-session.env itself, so a retry killed before it could write them leaves a session
#                     file the orchestrator's watcher can use (the review of 4a3bce3, MAJOR-1)
#
# For --guard minutes it checks over ssh, every GCS_GUARD_POLL_S seconds, for step 0's deadline file on the VM.
# Found: it starts the session watch, then GUARD-RELEASED. Not found by then (ssh never working counts as not found):
# it reads the VM's creationTimestamp (retried for up to 5 min on transport errors) and deletes the VM only if it is
# still the one saved at CREATED (up to 5 deletes over 10 min, each confirmed with instances list); every doubt fails
# closed (nothing deleted, a token that says so). Every gcloud call has a time-out, and the ssh poll runs in this
# shell, so a TERM is handled at once (within 0.1 s), not after the ssh. It ends with exactly one terminal token, on
# stdout (the guard log) and in ~/gcs-n51-retry.log:
#   GUARD-RELEASED <zone>        exit 0  the marker is on the VM; the session goes on (the session watch runs)
#   IDLE-DELETED <zone>          exit 4  no marker in time: the VM is deleted
#   GONE <zone>                  exit 4  the VM was not found when the guard came to delete it
#   GUARD-REFUSED <zone>         exit 5  the creationTimestamp differs (or is after --created-before) or cannot be
#                                        read: nothing deleted
#   GUARD-DELETE-FAILED <zone>   exit 1  five deletes failed: delete it by hand now (README Step 7)
#   GUARD-ABORTED zone=<zone>: VM is UNGUARDED, delete it by hand (README Step 7)
#                                any other exit while still guarding (TERM, HUP, INT, a usage error, set -e)
#
# The session watch (`--session-watch --zone ZONE --vm gcs-n51 (--created TS | --created-before STAMP)`): started by
# the guard at GUARD-RELEASED by the same double fork under caffeinate -is, with its output in a fresh
# ~/gcs-n51-watch-<UTC stamp>.log; the guard adds WATCH_PID and WATCH_LOG to ~/gcs-n51-session.env. It keeps the
# laptop awake (pmset sleeps after 30 min idle on AC) and reads the VM's status every GCS_WATCH_POLL_S seconds: a
# TERMINATED, STOPPING, STOPPED, SUSPENDING or SUSPENDED VM (a stop clears the 4 h cap) is deleted within one poll,
# under the same creationTimestamp check and delete tries, with its boot disk KEPT (`--keep-disks=boot`, the owner's
# answer of 2026-12-09, "Keep its disk": the results can still be copied off; about $0.0137/h until step 7 deletes
# it): the disk's name and zone go into the session file as KEPT_DISK and KEPT_DISK_ZONE before the delete. The VM's
# own deletion shows STOPPING too: once step 7 has begun (its delete line writes STEP7_AT to the session file) or the
# 4 h cap has passed (creationTimestamp + GCS_CAP_S, 60 s of skew), it is no stop: VM-GONE-EXPECTED <zone> (logged
# once, nothing deleted) and the watch goes on until the VM is gone. It ends with one token in its log:
#   VM-GONE <zone>                     exit 0  the VM is gone (step 7, or the cap): the laptop may sleep again
#   VM-STOPPED-DISK-KEPT <zone>        exit 4  the VM had stopped: deleted, its boot disk kept (step 7 deletes it)
#   SESSION-WATCH-REFUSED <zone>       exit 5  stopped, but not the VM saved at CREATED: nothing deleted
#   SESSION-WATCH-DELETE-FAILED <zone> exit 1  stopped, and five deletes failed: delete it by hand now
#   SESSION-WATCH-END <zone>           exit 0  GCS_WATCH_FOR_S (16200 s, 4.5 h) passed
#   SESSION-WATCH-STOPPED <zone>               a TERM: step 7 ends it this way
#
# Test hooks (seconds), refused unless GCS_TEST_HOOKS=1: GCS_MINUTE_S (60), GCS_GUARD_POLL_S (30), GCS_SSH_TIMEOUT_S
# (90), GCS_RETRY_PAUSE_S (10, between describe tries), GCS_DESCRIBE_FOR_S (300, how long describes are retried),
# GCS_DELETE_PAUSE_S (120, between delete tries), GCS_DELETE_FOR_S (600, no new delete try after it),
# GCS_DESCRIBE_TIMEOUT_S (60, each describe and list), GCS_DELETE_TIMEOUT_S (240, each delete), GCS_WATCH_POLL_S
# (60), GCS_WATCH_FOR_S (16200), GCS_CAP_S (14400, the VM's 4 h cap). GCS_RETRY_LOG (default ~/gcs-n51-retry.log).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
D27="us-central1-a us-central1-b us-central1-c us-east4-a us-east4-c us-east1-b us-east1-c us-east1-d us-west1-a us-west1-b us-west1-c"
MODE=guard GUARDING=1 WATCHING=0
if [ "${1:-}" = --session-watch ]; then
  MODE=watch GUARDING=0 WATCHING=1
  shift
fi
ZONE="" CHILD_PID=""
LOG="${GCS_RETRY_LOG:-$HOME/gcs-n51-retry.log}"
SESSION_FILE="$HOME/gcs-n51-session.env"
# fd 3 is the log for good: a trap can run while a command's output is redirected to a temp file (the ssh poll),
# and its GUARD-ABORTED line must still reach the log.
exec 3>&1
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
# shellcheck disable=SC2329  # run by the EXIT trap
on_exit() {
  local rc=$?
  if [ -n "$CHILD_PID" ]; then kill "$CHILD_PID" 2> /dev/null || true; fi
  if [ "$MODE" = watch ]; then
    if [ "$WATCHING" = 1 ]; then
      echo "SESSION-WATCH-STOPPED ${ZONE:-unknown}" >&3
      log_line "SESSION-WATCH-STOPPED zone=${ZONE:-unknown} exit=$rc: nothing keeps the laptop awake for this session now" || true
    fi
    log_line "SESSION-WATCH-EXIT code=$rc" || true
    return 0
  fi
  if [ "$GUARDING" = 1 ]; then
    echo "GUARD-ABORTED zone=${ZONE:-unknown}: VM is UNGUARDED, delete it by hand (README Step 7)" >&3
    log_line "GUARD-ABORTED zone=${ZONE:-unknown} exit=$rc: VM is UNGUARDED, delete it by hand (README Step 7)" || true
  fi
  log_line "GUARD-EXIT code=$rc" || true
}
trap on_exit EXIT
trap 'exit 143' TERM
trap 'exit 129' HUP
trap 'exit 130' INT

usage() {
  echo "usage: bash runbook/idle-guard.sh --zone ZONE --vm gcs-n51 (--created CREATION_TS | --created-before YYYY-MM-DDTHH:MM:SSZ) --guard MIN --key-exp KEY_EXP [--guard-log FILE]" >&2
  echo "       bash runbook/idle-guard.sh --session-watch --zone ZONE --vm gcs-n51 (--created CREATION_TS | --created-before YYYY-MM-DDTHH:MM:SSZ)" >&2
  exit 2
}
bad() { echo "idle-guard.sh: $*" >&2; usage; }

VM="" CREATED="-" CREATED_BEFORE="" GUARD="" KEY_EXP="" GUARD_LOG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --zone) [ $# -ge 2 ] || bad "--zone needs a zone"; ZONE="$2"; shift ;;
    --vm) [ $# -ge 2 ] || bad "--vm needs a name"; VM="$2"; shift ;;
    --created) [ $# -ge 2 ] || bad "--created needs a creationTimestamp (or '')"; CREATED="$2"; shift ;;
    --created-before) [ $# -ge 2 ] || bad "--created-before needs a UTC time"; CREATED_BEFORE="$2"; shift ;;
    --guard) [ $# -ge 2 ] || bad "--guard needs minutes"; GUARD="$2"; shift ;;
    --key-exp) [ $# -ge 2 ] || bad "--key-exp needs a time"; KEY_EXP="$2"; shift ;;
    --guard-log) [ $# -ge 2 ] || bad "--guard-log needs a file"; GUARD_LOG="$2"; shift ;;
    -h | --help) usage ;;
    *) bad "unknown argument: $1" ;;
  esac
  shift
done
hooks=""
for v in $(compgen -e); do
  case "$v" in GCS_TEST_HOOKS) ;; GCS_*) hooks="$hooks $v" ;; esac
done
hooks="${hooks# }"
if [ -n "$hooks" ] && [ "${GCS_TEST_HOOKS:-}" != 1 ]; then
  bad "test-hook variables are set ($hooks): a real run takes none, so unset them (only the test suite sets GCS_TEST_HOOKS=1)"
fi
case " $D27 " in
  *" $ZONE "*) [ -n "$ZONE" ] || bad "--zone is required" ;;
  *) bad "--zone '$ZONE' is not a D-27 zone" ;;
esac
[ "$VM" = gcs-n51 ] || bad "--vm must be gcs-n51 (it deletes nothing else), got '$VM'"
is_utc() { case "$1" in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z) return 0 ;; esac; return 1; }
if [ -n "$CREATED_BEFORE" ]; then
  [ "$CREATED" = "-" ] || bad "give --created or --created-before, not both"
  is_utc "$CREATED_BEFORE" || bad "--created-before must be YYYY-MM-DDTHH:MM:SSZ, got '$CREATED_BEFORE'"
  CREATED=""
else
  [ "$CREATED" != "-" ] || bad "--created (or --created-before) is required"
fi
if [ "$MODE" = guard ]; then
  case "$GUARD" in '' | *[!0-9]*) bad "--guard must be a whole number of minutes" ;; esac
  [ "$GUARD" -ge 1 ] || bad "--guard must be at least 1"
  is_utc "$KEY_EXP" || bad "--key-exp must be YYYY-MM-DDTHH:MM:SSZ, got '$KEY_EXP'"
fi
MIN_S="${GCS_MINUTE_S:-60}"
POLL_S="${GCS_GUARD_POLL_S:-30}"
SSH_TIMEOUT_S="${GCS_SSH_TIMEOUT_S:-90}"
PAUSE_S="${GCS_RETRY_PAUSE_S:-10}"
DESCRIBE_FOR_S="${GCS_DESCRIBE_FOR_S:-300}"
DELETE_PAUSE_S="${GCS_DELETE_PAUSE_S:-120}"
DELETE_FOR_S="${GCS_DELETE_FOR_S:-600}"
DESCRIBE_TIMEOUT_S="${GCS_DESCRIBE_TIMEOUT_S:-60}"
DELETE_TIMEOUT_S="${GCS_DELETE_TIMEOUT_S:-240}"
WATCH_POLL_S="${GCS_WATCH_POLL_S:-60}"
WATCH_FOR_S="${GCS_WATCH_FOR_S:-16200}"
CAP_S="${GCS_CAP_S:-14400}"
for v in "$MIN_S" "$SSH_TIMEOUT_S" "$DESCRIBE_TIMEOUT_S" "$DELETE_TIMEOUT_S" "$DESCRIBE_FOR_S" "$DELETE_FOR_S" "$WATCH_FOR_S" "$CAP_S"; do
  case "$v" in '' | *[!0-9]*) bad "GCS_MINUTE_S, the GCS_*_TIMEOUT_S and the GCS_*_FOR_S hooks must be whole seconds" ;; esac
done
for v in "$POLL_S" "$PAUSE_S" "$DELETE_PAUSE_S" "$WATCH_POLL_S"; do
  case "$v" in '' | *[!0-9.]*) bad "GCS_GUARD_POLL_S, GCS_RETRY_PAUSE_S, GCS_DELETE_PAUSE_S and GCS_WATCH_POLL_S must be seconds" ;; esac
done
MARKER=/var/lib/gcs-runbook/deadline

say() { printf '==> %s\n' "$*"; }
# nap SECS: a sleep a TERM, HUP or INT can cut short (bash runs a trap only between commands; wait is one).
nap() { sleep "$1" & wait $! || true; }
# finish CODE TOKEN WHY: the one terminal token, on stdout and in the retry log.
finish() {
  GUARDING=0 WATCHING=0
  log_line "$2 zone=$ZONE vm=$VM created=${CREATED:-unreadable}: $3"
  echo "$2 $ZONE"
  exit "$1"
}

# with_timeout SECS CMD...: run CMD in the background of THIS shell, killed after SECS seconds (returns 124 then).
# Called directly, never inside $(...): this shell then runs a TERM, HUP or INT trap within 0.1 s, and on_exit kills
# the command. macOS has no timeout(1).
with_timeout() {
  local limit=$(($1 * 10)) waited=0 rc=0
  shift
  "$@" &
  CHILD_PID=$!
  while kill -0 "$CHILD_PID" 2> /dev/null; do
    if [ "$waited" -ge "$limit" ]; then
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
  return "$rc"
}

# detach PIDFILE CMD...: a double fork into its own session (as in retry-create.sh): reparented to launchd at once.
detach() {
  local pf="$1"
  shift
  # shellcheck disable=SC2016  # perl code in single quotes, not shell
  nohup perl -MPOSIX -e '
    my $pf = shift @ARGV;
    my $pid = fork();
    defined $pid or die "fork: $!\n";
    if ($pid) {
      open(my $fh, ">", $pf) or die "pid file: $!\n";
      print $fh "$pid\n";
      close($fh) or die "pid file: $!\n";
      exit 0;
    }
    defined(POSIX::setsid()) or die "setsid: $!\n";
    exec { $ARGV[0] } @ARGV or die "exec: $!\n";' -- "$pf" "$@"
}

# marker_state: sets STATE to present | absent (ssh worked, no marker) | unreachable
STATE=""
marker_state() {
  local out
  out="$(mktemp "${TMPDIR:-/tmp}/gcs-guard-ssh.XXXXXX")"
  with_timeout "$SSH_TIMEOUT_S" gcloud compute ssh "$VM" --zone="$ZONE" --quiet --ssh-key-expiration="$KEY_EXP" \
    --ssh-flag=-oConnectTimeout=20 \
    --command="test -f $MARKER && echo GCS-MARKER-PRESENT || echo GCS-MARKER-ABSENT" > "$out" 2>&1 || true
  if grep -q '^GCS-MARKER-PRESENT' "$out"; then
    STATE=present
  elif grep -q '^GCS-MARKER-ABSENT' "$out"; then
    STATE=absent
  else
    STATE=unreachable
  fi
  rm -f "$out"
}

# vm_listed: 0 if instances list shows the VM in ZONE, 1 if it does not, 2 if the list failed or timed out.
vm_listed() {
  local out rc=0
  out="$(mktemp "${TMPDIR:-/tmp}/gcs-guard-list.XXXXXX")"
  with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute instances list --filter="name=$VM" --format='value(name,zone.basename())' > "$out" 2> /dev/null || rc=2
  if [ "$rc" -eq 0 ]; then
    awk -v z="$ZONE" '$2 == z { found = 1 } END { exit found ? 0 : 1 }' "$out" || rc=1
  fi
  rm -f "$out"
  return "$rc"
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

# is_ours TS: 0 if TS is the creationTimestamp saved at CREATED (or, with --created-before, at or before that time).
is_ours() {
  local e b
  [ -n "$1" ] || return 1
  if [ -n "$CREATED" ]; then
    [ "$1" = "$CREATED" ]
    return
  fi
  [ -n "$CREATED_BEFORE" ] || return 1  # no stamp was saved: the VM must predate the bound
  e="$(ts_epoch "$1")"
  b="$(utc_epoch '%Y-%m-%dT%H:%M:%SZ' "$CREATED_BEFORE")"
  [ -n "$e" ] && [ -n "$b" ] && [ "$e" -le $((b + 60)) ]
}

# delete_vm DISKS: up to 5 deletes (DISKS: --delete-disks=all for the guard, --keep-disks=boot for the session
# watch), GCS_DELETE_PAUSE_S apart and none begun after GCS_DELETE_FOR_S, each confirmed with instances list. 0: the
# list no longer shows the VM; 1: it still does, or cannot be read (fail closed).
delete_vm() {
  local disks="$1" tries=0 began listed
  began="$(date +%s)"
  while [ "$tries" -lt 5 ]; do
    tries=$((tries + 1))
    say "deleting $VM in $ZONE (try $tries of 5)"
    with_timeout "$DELETE_TIMEOUT_S" gcloud compute instances delete "$VM" --zone="$ZONE" "$disks" --quiet \
      || say "the delete returned an error or did not return within $DELETE_TIMEOUT_S s"
    listed=0
    vm_listed || listed=$?
    [ "$listed" -ne 1 ] || return 0
    [ "$tries" -lt 5 ] || break
    [ $(($(date +%s) - began)) -lt "$DELETE_FOR_S" ] || break
    nap "$DELETE_PAUSE_S"
  done
  return 1
}

# expected_gone: 0 if a stopped-looking VM is its own deletion (WHY_GONE says which): step 7 has begun (STEP7_AT in
# the session file), or the 4 h cap has passed (creationTimestamp, or --created-before, + GCS_CAP_S, 60 s of skew).
WHY_GONE=""
expected_gone() {
  local e
  if [ -n "$(sed -n 's/^STEP7_AT=//p' "$SESSION_FILE" 2> /dev/null | head -n 1)" ]; then
    WHY_GONE="step 7 has begun (STEP7_AT in $SESSION_FILE)"
    return 0
  fi
  if [ -n "$CREATED" ]; then
    e="$(ts_epoch "$CREATED")"
  else
    e="$(utc_epoch '%Y-%m-%dT%H:%M:%SZ' "$CREATED_BEFORE")"
  fi
  if [ -n "$e" ] && [ "$(date +%s)" -ge $((e + CAP_S - 60)) ]; then
    WHY_GONE="the 4 h cap has passed"
    return 0
  fi
  return 1
}

# boot_disk: BOOT_DISK is the VM's boot disk name (its first disk); the VM's name if it cannot be read (the default).
BOOT_DISK=""
boot_disk() {
  local f
  f="$(mktemp "${TMPDIR:-/tmp}/gcs-watch-disk.XXXXXX")"
  with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute instances describe "$VM" --zone="$ZONE" --format='value(disks[0].source.basename())' > "$f" 2> /dev/null || true
  BOOT_DISK="$(head -n 1 "$f")"
  rm -f "$f"
  case "$BOOT_DISK" in '' | *[!a-z0-9-]*) BOOT_DISK="$VM" ;; esac
}

# ---- the session watch (after GUARD-RELEASED) -------------------------------------------------------------------
if [ "$MODE" = watch ]; then
  t0="$(date +%s)" expected=0
  log_line "SESSION-WATCH-START zone=$ZONE vm=$VM pid=$$ poll=${WATCH_POLL_S}s for=${WATCH_FOR_S}s"
  echo "SESSION-WATCH-START $ZONE"
  while :; do
    out="$(mktemp "${TMPDIR:-/tmp}/gcs-watch.XXXXXX")"
    err="$(mktemp "${TMPDIR:-/tmp}/gcs-watch.XXXXXX")"
    with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute instances describe "$VM" --zone="$ZONE" --format='value(status,creationTimestamp)' > "$out" 2> "$err" || true
    if grep -q 'was not found' "$err"; then
      rm -f "$out" "$err"
      finish 0 VM-GONE "the VM is gone (step 7, or the cap): the session watch ends and the laptop may sleep again"
    fi
    st="" ts=""
    IFS="$(printf '\t')" read -r st ts < "$out" || true
    rm -f "$out" "$err"
    case "$st" in
      TERMINATED | STOPPING | STOPPED | SUSPENDING | SUSPENDED)
        if expected_gone; then  # its own deletion (step 7, or the cap) shows STOPPING first: never taken for a stop
          if [ "$expected" = 0 ]; then
            expected=1
            echo "VM-GONE-EXPECTED $ZONE: the VM is $st and $WHY_GONE: its own deletion, not a stop; nothing deleted, the watch goes on until it is gone"
            log_line "VM-GONE-EXPECTED zone=$ZONE vm=$VM status=$st: $WHY_GONE; nothing deleted"
          fi
        else
          say "session watch: the VM is $st: a stopped VM has no 4 h cap any more; deleting it now, its boot disk kept"
          if ! is_ours "$ts"; then
            echo "the VM is $st, but its creationTimestamp '${ts:-unreadable}' is not '${CREATED:-unreadable}' saved at CREATED: not deleting. Delete it by hand (README Step 7)" >&2
            finish 5 SESSION-WATCH-REFUSED "the VM is $st, but its creationTimestamp '${ts:-unreadable}' does not match"
          fi
          boot_disk
          printf 'KEPT_DISK=%s\nKEPT_DISK_ZONE=%s\n' "$BOOT_DISK" "$ZONE" >> "$SESSION_FILE"  # before the delete: step 7's
          if delete_vm --keep-disks=boot; then
            finish 4 VM-STOPPED-DISK-KEPT "the VM was $st (a stop clears the 4 h cap): deleted, its boot disk $BOOT_DISK kept in $ZONE (about \$0.0137/h until step 7 deletes it)"
          fi
          echo "five deletes did not remove the stopped VM: delete it by hand now (README Step 7)" >&2
          finish 1 SESSION-WATCH-DELETE-FAILED "the VM is $st and 5 deletes did not remove it (or the list cannot be read)"
        fi
        ;;
    esac
    [ $(($(date +%s) - t0)) -lt "$WATCH_FOR_S" ] || finish 0 SESSION-WATCH-END "$WATCH_FOR_S s passed: nothing keeps the laptop awake now"
    nap "$WATCH_POLL_S"
  done
fi

# start_watch: at GUARD-RELEASED, the session watch by a double fork; its pid and log go into the session file.
start_watch() {
  local pf wlog pid=""
  wlog="$HOME/gcs-n51-watch-$(date -u +%Y%m%dT%H%M%SZ).log"
  pf="$(mktemp "${TMPDIR:-/tmp}/gcs-guard-pid.XXXXXX")"
  if [ -n "$CREATED_BEFORE" ]; then set -- --created-before "$CREATED_BEFORE"; else set -- --created "$CREATED"; fi
  if detach "$pf" caffeinate -is bash "$HERE/idle-guard.sh" --session-watch --zone "$ZONE" --vm "$VM" "$@" \
    >> "$wlog" 2>&1 < /dev/null; then
    pid="$(head -n 1 "$pf" 2> /dev/null || true)"
  fi
  rm -f "$pf"
  if [ -n "$pid" ]; then
    printf 'WATCH_PID=%s\nWATCH_LOG=%s\n' "$pid" "$wlog" >> "$SESSION_FILE"
    echo "SESSION-WATCH pid=$pid log=$wlog: it keeps the laptop awake and deletes a stopped VM until step 7 ends it or the VM is gone"
    log_line "SESSION-WATCH-LAUNCHED zone=$ZONE pid=$pid log=$wlog"
  else
    echo "SESSION-WATCH-FAILED: nothing keeps the laptop awake after this; keep it awake by hand until step 7 (caffeinate -is -t 16200 &)"
    log_line "SESSION-WATCH-FAILED zone=$ZONE: the session watch did not start"
  fi
}

# ---- the guard ----------------------------------------------------------------------------------------------------
start="$(date +%s)"
deadline=$((start + GUARD * MIN_S))
say "idle guard: $GUARD min for step 0's marker $MARKER on $VM in $ZONE (checked every ${POLL_S} s over ssh)"
if [ -n "$GUARD_LOG" ]; then  # its own pid and log, so the session file names it even if the retry was killed
  printf 'GUARD_PID=%s\nGUARD_LOG=%s\n' "$$" "$GUARD_LOG" >> "$SESSION_FILE"
  log_line "GUARD-SESSION zone=$ZONE pid=$$ log=$GUARD_LOG: GUARD_PID and GUARD_LOG are in $SESSION_FILE"
fi
log_line "GUARD-START zone=$ZONE vm=$VM created=${CREATED:-unreadable}${CREATED_BEFORE:+ created-before=$CREATED_BEFORE} window=${GUARD}min pid=$$"
echo "GUARD-START $ZONE"
reached=0
while :; do
  marker_state
  state="$STATE"
  case "$state" in
    present)
      start_watch || true
      finish 0 GUARD-RELEASED "the step-0 marker is on the VM"
      ;;
    absent) reached=1 ;;
  esac
  say "guard: marker $state"
  now="$(date +%s)"
  [ "$now" -le "$deadline" ] || break  # past it, not at it: whole seconds must never cut the window short
  left=$((deadline - now + 1))
  wait_s="$POLL_S"
  if [ "${wait_s%.*}" -ge "$left" ] 2> /dev/null; then wait_s="$left"; fi
  nap "$wait_s"
done
if [ "$reached" -eq 1 ]; then
  why="the step-0 marker $MARKER was not on the VM after $GUARD min"
else
  why="ssh to the VM never worked within $GUARD min, so the step-0 marker was never seen"
fi

# The VM's creationTimestamp now, retried for up to GCS_DESCRIBE_FOR_S on transport errors. "was not found" means
# the VM is gone already; an empty answer after the whole window is a refusal (fail closed).
current="" t0="$(date +%s)"
while :; do
  out="$(mktemp "${TMPDIR:-/tmp}/gcs-guard-describe.XXXXXX")"
  err="$(mktemp "${TMPDIR:-/tmp}/gcs-guard-describe.XXXXXX")"
  with_timeout "$DESCRIBE_TIMEOUT_S" gcloud compute instances describe "$VM" --zone="$ZONE" --format='value(creationTimestamp)' > "$out" 2> "$err" || true
  current="$(head -n 1 "$out")"
  if grep -q 'was not found' "$err"; then
    rm -f "$out" "$err"
    finish 4 GONE "$why; the VM was not found when the guard came to delete it (deleted already)"
  fi
  rm -f "$out" "$err"
  [ -z "$current" ] || break
  [ $(($(date +%s) - t0)) -lt "$DESCRIBE_FOR_S" ] || break
  nap "$PAUSE_S"
done
if ! is_ours "$current"; then
  echo "the VM's creationTimestamp is '${current:-unreadable}', not '${CREATED:-unreadable}' saved at CREATED${CREATED_BEFORE:+ (nor at or before $CREATED_BEFORE)}: not deleting a VM this run may not have created. Check by hand: gcloud compute instances list --filter=name=$VM" >&2
  finish 5 GUARD-REFUSED "$why, but the creationTimestamp '${current:-unreadable}' does not match"
fi

say "guard: $why: deleting $VM in $ZONE"
if delete_vm --delete-disks=all; then
  finish 4 IDLE-DELETED "$why"
fi
echo "five deletes did not remove the VM: delete it by hand now (README Step 7); its 4 h cap is the outer bound" >&2
finish 1 GUARD-DELETE-FAILED "$why; 5 deletes did not remove it (instances list still shows it, or cannot be read)"
