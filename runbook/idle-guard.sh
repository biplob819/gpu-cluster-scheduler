#!/usr/bin/env bash
# Laptop only: the idle guard for a VM that runbook/retry-create.sh just created (L-19, L-20, L-21). retry-create.sh
# starts it at CREATED in its own session and process group (`nohup perl setsid caffeinate -is`), with its output in
# a fresh guard log:
#   bash runbook/idle-guard.sh --zone ZONE --vm gcs-n51 (--created TS | --created-before STAMP) --guard MIN --key-exp KEY_EXP
#   --created         the VM's creationTimestamp read at CREATED ('' if it could not be read: then it never deletes)
#   --created-before  used only when no creationTimestamp could be read at all: the UTC time (YYYY-MM-DDTHH:MM:SSZ)
#                     by which the VM existed (the create returned, or the retry saw it); it deletes only a VM whose
#                     creationTimestamp is at or before that, plus 60 s of clock skew
#   --key-exp         the session's ssh key expiry (UTC, YYYY-MM-DDTHH:MM:SSZ), passed to every ssh as --ssh-key-expiration
#
# For --guard minutes it checks over ssh, every GCS_GUARD_POLL_S seconds, for step 0's deadline file on the VM.
# Found: GUARD-RELEASED. Not found by then (ssh never working counts as not found): it reads the VM's
# creationTimestamp (up to 5 tries) and deletes the VM only if it is still the one saved at CREATED (up to 3 delete
# tries, each confirmed with instances list). Every gcloud call has a time-out, and the ssh poll runs in this shell, so
# a TERM is handled at once (within 0.1 s), not after the ssh. It ends with exactly one terminal token, on stdout (the guard log) and
# in ~/gcs-n51-retry.log:
#   GUARD-RELEASED <zone>        exit 0  the marker is on the VM; the session goes on
#   IDLE-DELETED <zone>          exit 4  no marker in time: the VM is deleted
#   GONE <zone>                  exit 4  the VM was not found when the guard came to delete it
#   GUARD-REFUSED <zone>         exit 5  the creationTimestamp differs (or is after --created-before) or cannot be
#                                        read: nothing deleted
#   GUARD-DELETE-FAILED <zone>   exit 1  three deletes failed: delete it by hand now (README Step 7)
#   GUARD-ABORTED zone=<zone>: VM is UNGUARDED, delete it by hand (README Step 7)
#                                any other exit while still guarding (TERM, HUP, INT, a usage error, set -e)
# Test hooks (seconds): GCS_MINUTE_S (60), GCS_GUARD_POLL_S (30), GCS_SSH_TIMEOUT_S (90), GCS_RETRY_PAUSE_S (10, between
# describe tries), GCS_DELETE_PAUSE_S (30, between delete tries), GCS_DESCRIBE_TIMEOUT_S (60, each describe and list),
# GCS_DELETE_TIMEOUT_S (240, each delete). GCS_RETRY_LOG (default ~/gcs-n51-retry.log).
set -euo pipefail

GUARDING=1 ZONE="" CHILD_PID=""
LOG="${GCS_RETRY_LOG:-$HOME/gcs-n51-retry.log}"
# fd 3 is the guard log for good: a trap can run while a command's output is redirected to a temp file (the ssh
# poll), and its GUARD-ABORTED line must still reach the log.
exec 3>&1
utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log_line() { printf '%s %s\n' "$(utc)" "$*" >> "$LOG"; }
on_exit() {
  local rc=$?
  if [ -n "$CHILD_PID" ]; then kill "$CHILD_PID" 2> /dev/null || true; fi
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
  echo "usage: bash runbook/idle-guard.sh --zone ZONE --vm gcs-n51 (--created CREATION_TS | --created-before YYYY-MM-DDTHH:MM:SSZ) --guard MIN --key-exp KEY_EXP" >&2
  exit 2
}
bad() { echo "idle-guard.sh: $*" >&2; usage; }

VM="" CREATED="-" CREATED_BEFORE="" GUARD="" KEY_EXP=""
while [ $# -gt 0 ]; do
  case "$1" in
    --zone) [ $# -ge 2 ] || bad "--zone needs a zone"; ZONE="$2"; shift ;;
    --vm) [ $# -ge 2 ] || bad "--vm needs a name"; VM="$2"; shift ;;
    --created) [ $# -ge 2 ] || bad "--created needs a creationTimestamp (or '')"; CREATED="$2"; shift ;;
    --created-before) [ $# -ge 2 ] || bad "--created-before needs a UTC time"; CREATED_BEFORE="$2"; shift ;;
    --guard) [ $# -ge 2 ] || bad "--guard needs minutes"; GUARD="$2"; shift ;;
    --key-exp) [ $# -ge 2 ] || bad "--key-exp needs a time"; KEY_EXP="$2"; shift ;;
    -h | --help) usage ;;
    *) bad "unknown argument: $1" ;;
  esac
  shift
done
case " us-central1-a us-central1-b us-central1-c us-east4-a us-east4-c us-east1-b us-east1-c us-east1-d us-west1-a us-west1-b us-west1-c " in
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
case "$GUARD" in '' | *[!0-9]*) bad "--guard must be a whole number of minutes" ;; esac
[ "$GUARD" -ge 1 ] || bad "--guard must be at least 1"
is_utc "$KEY_EXP" || bad "--key-exp must be YYYY-MM-DDTHH:MM:SSZ, got '$KEY_EXP'"
MIN_S="${GCS_MINUTE_S:-60}"
POLL_S="${GCS_GUARD_POLL_S:-30}"
SSH_TIMEOUT_S="${GCS_SSH_TIMEOUT_S:-90}"
PAUSE_S="${GCS_RETRY_PAUSE_S:-10}"
DELETE_PAUSE_S="${GCS_DELETE_PAUSE_S:-30}"
DESCRIBE_TIMEOUT_S="${GCS_DESCRIBE_TIMEOUT_S:-60}"
DELETE_TIMEOUT_S="${GCS_DELETE_TIMEOUT_S:-240}"
for v in "$MIN_S" "$SSH_TIMEOUT_S" "$DESCRIBE_TIMEOUT_S" "$DELETE_TIMEOUT_S"; do
  case "$v" in '' | *[!0-9]*) bad "GCS_MINUTE_S and the GCS_*_TIMEOUT_S hooks must be whole seconds" ;; esac
done
for v in "$POLL_S" "$PAUSE_S" "$DELETE_PAUSE_S"; do
  case "$v" in '' | *[!0-9.]*) bad "GCS_GUARD_POLL_S, GCS_RETRY_PAUSE_S and GCS_DELETE_PAUSE_S must be seconds" ;; esac
done
MARKER=/var/lib/gcs-runbook/deadline

say() { printf '==> %s\n' "$*"; }
# nap SECS: a sleep a TERM, HUP or INT can cut short (bash runs a trap only between commands; wait is one).
nap() { sleep "$1" & wait $! || true; }
# finish CODE TOKEN WHY: the one terminal token, on stdout and in the retry log.
finish() {
  GUARDING=0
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
  date -j -u -f '%Y-%m-%dT%H:%M:%S%z' "$base$off" +%s 2> /dev/null || true
}

start="$(date +%s)"
deadline=$((start + GUARD * MIN_S))
say "idle guard: $GUARD min for step 0's marker $MARKER on $VM in $ZONE (checked every ${POLL_S} s over ssh)"
log_line "GUARD-START zone=$ZONE vm=$VM created=${CREATED:-unreadable}${CREATED_BEFORE:+ created-before=$CREATED_BEFORE} window=${GUARD}min pid=$$"
echo "GUARD-START $ZONE"
reached=0
while :; do
  marker_state
  state="$STATE"
  case "$state" in
    present) finish 0 GUARD-RELEASED "the step-0 marker is on the VM" ;;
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

# The VM's creationTimestamp now: up to 5 tries. "was not found" means the VM is gone already.
current="" tries=0
while [ "$tries" -lt 5 ]; do
  tries=$((tries + 1))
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
  [ "$tries" -ge 5 ] || nap "$PAUSE_S"
done
ours=0
if [ -n "$CREATED" ]; then
  [ "$current" != "$CREATED" ] || ours=1
elif [ -n "$CREATED_BEFORE" ] && [ -n "$current" ]; then  # no stamp was saved: the VM must predate the bound
  e="$(ts_epoch "$current")"
  b="$(date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "$CREATED_BEFORE" +%s 2> /dev/null || true)"
  if [ -n "$e" ] && [ -n "$b" ] && [ "$e" -le $((b + 60)) ]; then ours=1; fi
fi
if [ "$ours" -ne 1 ]; then
  echo "the VM's creationTimestamp is '${current:-unreadable}', not '${CREATED:-unreadable}' saved at CREATED${CREATED_BEFORE:+ (nor at or before $CREATED_BEFORE)}: not deleting a VM this run may not have created. Check by hand: gcloud compute instances list --filter=name=$VM" >&2
  finish 5 GUARD-REFUSED "$why, but the creationTimestamp '${current:-unreadable}' does not match"
fi

# Delete: up to 3 tries, 30 s apart, each confirmed with instances list.
tries=0
while [ "$tries" -lt 3 ]; do
  tries=$((tries + 1))
  say "guard: $why: deleting $VM in $ZONE (try $tries of 3)"
  with_timeout "$DELETE_TIMEOUT_S" gcloud compute instances delete "$VM" --zone="$ZONE" --delete-disks=all --quiet \
    || say "guard: the delete returned an error or did not return within $DELETE_TIMEOUT_S s"
  listed=0
  vm_listed || listed=$?
  if [ "$listed" -eq 1 ]; then
    finish 4 IDLE-DELETED "$why"
  fi
  [ "$tries" -ge 3 ] || nap "$DELETE_PAUSE_S"
done
echo "three deletes did not remove the VM: delete it by hand now (README Step 7); its 4 h cap is the outer bound" >&2
finish 1 GUARD-DELETE-FAILED "$why; 3 deletes did not remove it (instances list still shows it, or cannot be read)"
