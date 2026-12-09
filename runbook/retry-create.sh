#!/usr/bin/env bash
# Laptop only: retry the Launch create over the 11 D-27 zones until one has capacity, then hand the new VM to the
# idle guard and exit at once (L-19, L-20). Run it with bash (macOS bash 3.2 is enough), with your own gcloud
# credentials, from the repo root, as a background task of the orchestrating session, under caffeinate:
#   caffeinate -is bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] [--guard MIN] [--new-go YYYY-MM-DD]
#   --in DIR      a fresh, empty, durable folder: the launch record goes there (it becomes the session's IN)
#   --every MIN   minutes between rounds (default 15)
#   --hours H     stop after H hours without capacity (default 8)
#   --guard MIN   the idle guard's window after CREATED (default 20)
#   --new-go DATE the date of a new owner's go, recorded in RUN-STATE under an "Owner's go" heading (see below)
#
# One session per go: it refuses to start while ~/.gcs-n51-created exists (written at CREATED: ZONE, CREATED stamp,
# GO date). --new-go overrides only if RUN-STATE.md has an "Owner's go" heading with that date and the date is newer
# than the file's GO. Without --new-go the GO date is the newest "Owner's go" heading date in RUN-STATE.md.
#
# Each round tries the D-27 zones in order with the README's create command unchanged (every cost-guard flag) and
# that region's subnet. Before EVERY create it stops if a gcs-n51 instance exists, an insert operation is not DONE,
# or another `compute instances [c]reate` is running (pgrep: 0 stop, 1 go on, else error); one copy at a time (a lock
# dir in $HOME). A stockout or resource-exhausted error (not a quota error) moves on to the next zone. Any other
# error: for up to 2 min it polls instances list and pending inserts; a gcs-n51 in that zone created after the try
# began is CREATED-AFTER-ERROR and taken as created, else it stops. The same check runs once more before NO-CAPACITY.
#
# At CREATED: ~/.gcs-n51-created, ~/gcs-n51-session.env (ZONE, VM, REGION, SUBNET, KEY_EXP; any older one is
# overwritten), the creationTimestamp (up to 5 reads), DIR/launch-check.yaml and LAUNCH-CHECK-OK or LAUNCH-CHECK-WRONG.
# Then runbook/idle-guard.sh starts as its own detached process (nohup caffeinate -is, output in a fresh
# ~/gcs-n51-guard-<UTC stamp>.log) and, once it has logged GUARD-START, this prints
#   CREATED <zone> IN=<dir> GUARD-PID=<pid> GUARD-LOG=<file>
# and exits 0 at once: the background task's completion is the orchestrator's CREATED signal. The guard's terminal
# tokens go to that log (runbook/idle-guard.sh).
#
# Exit: 0 CREATED (the guard runs on); 1 unexpected error (retry stopped; CREATED-UNGUARDED if the guard did not
# start); 2 usage; 3 stopped before a create (a VM exists, an insert is pending, another create or retry runs, or no
# go is left); 6 no capacity within --hours.
# Test hooks (seconds): GCS_MINUTE_S (one minute, default 60), GCS_RETRY_PAUSE_S (10), GCS_GUARD_START_S (10); the
# guard's own in runbook/idle-guard.sh. GCS_RETRY_LOG (default ~/gcs-n51-retry.log), GCS_RUN_STATE (default
# specs/N5.1-realvm/RUN-STATE.md).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
VM=gcs-n51
ZONES="us-central1-a us-central1-b us-central1-c us-east4-a us-east4-c us-east1-b us-east1-c us-east1-d us-west1-a us-west1-b us-west1-c"
LAUNCH_FORMAT="yaml(creationTimestamp,machineType,zone,status,scheduling.automaticRestart,scheduling.instanceTerminationAction,scheduling.maxRunDuration,scheduling.onHostMaintenance,scheduling.provisioningModel,shieldedInstanceConfig.enableSecureBoot,resourceStatus.scheduling.terminationTimestamp)"
SESSION_FILE="$HOME/gcs-n51-session.env"
CREATED_FILE="$HOME/.gcs-n51-created"
LOG="${GCS_RETRY_LOG:-$HOME/gcs-n51-retry.log}"
LOCK="$HOME/.gcs-n51-retry.lock"
RUN_STATE="${GCS_RUN_STATE:-$HERE/../specs/N5.1-realvm/RUN-STATE.md}"
MIN_S="${GCS_MINUTE_S:-60}"
PAUSE_S="${GCS_RETRY_PAUSE_S:-10}"
GUARD_START_S="${GCS_GUARD_START_S:-10}"
SLACK_S=60  # clock skew allowed when telling whether a VM was created after a try began

usage() {
  echo "usage: bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] [--guard MIN] [--new-go YYYY-MM-DD]" >&2
  echo "  defaults: --every 15 --hours 8 --guard 20 (runbook/README.md, Retry for capacity)" >&2
  exit 2
}
bad() { echo "retry-create.sh: $*" >&2; usage; }
whole() { case "$2" in '' | *[!0-9]*) bad "$1 must be a whole number, got '$2'" ;; esac; [ "$2" -ge 1 ] || bad "$1 must be at least 1"; }
is_date() { case "$1" in [0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]) return 0 ;; esac; return 1; }

IN="" EVERY=15 HOURS=8 GUARD=20 NEW_GO=""
while [ $# -gt 0 ]; do
  case "$1" in
    --in) [ $# -ge 2 ] || bad "--in needs a folder"; IN="$2"; shift ;;
    --every) [ $# -ge 2 ] || bad "--every needs minutes"; EVERY="$2"; shift ;;
    --hours) [ $# -ge 2 ] || bad "--hours needs hours"; HOURS="$2"; shift ;;
    --guard) [ $# -ge 2 ] || bad "--guard needs minutes"; GUARD="$2"; shift ;;
    --new-go) [ $# -ge 2 ] || bad "--new-go needs a date"; NEW_GO="$2"; shift ;;
    -h | --help) usage ;;
    *) bad "unknown argument: $1" ;;
  esac
  shift
done
[ -n "$IN" ] || bad "--in DIR is required"
whole --every "$EVERY"; whole --hours "$HOURS"; whole --guard "$GUARD"
[ -z "$NEW_GO" ] || is_date "$NEW_GO" || bad "--new-go must be YYYY-MM-DD, got '$NEW_GO'"
case "$MIN_S" in '' | *[!0-9]*) bad "GCS_MINUTE_S must be whole seconds" ;; esac
for v in "$PAUSE_S" "$GUARD_START_S"; do
  case "$v" in '' | *[!0-9.]*) bad "GCS_RETRY_PAUSE_S and GCS_GUARD_START_S must be seconds" ;; esac
done
[ -d "$IN" ] || bad "--in $IN is not a folder (make a fresh, empty one)"
[ -z "$(ls -A "$IN")" ] || bad "--in $IN is not empty: it would hold this launch's record (use a fresh folder)"
IN="$(cd "$IN" && pwd)"

say() { printf '==> %s\n' "$*"; }
utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log_line() { printf '%s %s\n' "$(utc)" "$*" >> "$LOG"; }
stop() {  # stop CODE WHY
  printf 'STOPPED: %s\n' "$2" >&2
  log_line "STOPPED (exit $1): $2"
  exit "$1"
}

# ---- one session per go (B2): before anything else ------------------------------------------------------------
go_headings() { grep -E "^#{1,6} .*Owner's go" "$RUN_STATE" 2> /dev/null || true; }
[ -f "$RUN_STATE" ] || stop 3 "RUN-STATE not found at $RUN_STATE: no owner's go can be checked"
if [ -n "$NEW_GO" ]; then
  go_headings | grep -q -- "$NEW_GO" \
    || stop 3 "--new-go $NEW_GO: RUN-STATE ($RUN_STATE) has no \"Owner's go\" heading with that date; record the owner's go there first"
  GO_DATE="$NEW_GO"
else
  GO_DATE="$(go_headings | { grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}' || true; } | sort | tail -n 1)"
  [ -n "$GO_DATE" ] || stop 3 "RUN-STATE ($RUN_STATE) has no \"Owner's go\" heading with a date: no session is approved"
fi
if [ -e "$CREATED_FILE" ]; then
  used="$(sed -n 's/^GO=//p' "$CREATED_FILE" | head -n 1)"
  if [ -z "$NEW_GO" ]; then
    stop 3 "$CREATED_FILE exists: a CREATED already used the go of ${used:-unknown date} ($(tr '\n' ' ' < "$CREATED_FILE")). Run again only with --new-go <YYYY-MM-DD> for a newer owner's go recorded in RUN-STATE"
  fi
  is_date "$used" || stop 3 "$CREATED_FILE has no readable GO date: cannot tell whether --new-go $NEW_GO is newer; ask the owner"
  [[ "$NEW_GO" > "$used" ]] || stop 3 "--new-go $NEW_GO is not newer than the go already used ($used, in $CREATED_FILE)"
  log_line "NEW-GO $NEW_GO (the go of $used was used by the CREATED in $CREATED_FILE)"
fi

if ! mkdir "$LOCK" 2> /dev/null; then
  stop 3 "another retry-create.sh holds the lock $LOCK; if none runs (pgrep -fl retry-[c]reate.sh), remove it with rmdir"
fi
CREATED_ZONE="" GUARD_STARTED=0
on_exit() {
  local rc=$?
  rmdir "$LOCK" 2> /dev/null || true
  if [ -n "$CREATED_ZONE" ] && [ "$GUARD_STARTED" = 0 ]; then
    echo "CREATED-UNGUARDED $CREATED_ZONE: the VM exists and no guard runs; delete it by hand (README Step 7)"
    log_line "CREATED-UNGUARDED zone=$CREATED_ZONE vm=$VM exit=$rc: delete it by hand (README Step 7)" || true
  fi
}
trap on_exit EXIT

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
  date -j -u -f '%Y-%m-%dT%H:%M:%S%z' "$base$off" +%s 2> /dev/null || true
}

# find_new_vm ZONE SINCE: sets FOUND to new (a gcs-n51 in ZONE, or in any D-27 zone if ZONE is empty, created at or
# after SINCE less the slack), other (a gcs-n51 that is not that), none, or unknown (the list failed); FOUND_ZONE.
FOUND="" FOUND_ZONE=""
find_new_vm() {
  local want="$1" since="$2" out name z ts e
  FOUND=none FOUND_ZONE=""
  if ! out="$(gcloud compute instances list --filter="name=$VM" --format='value(name,zone.basename(),creationTimestamp)' 2> /dev/null)"; then
    FOUND=unknown
    return 0
  fi
  [ -n "$out" ] || return 0
  FOUND=other
  while IFS="$(printf '\t')" read -r name z ts; do
    [ "$name" = "$VM" ] || continue
    case " $ZONES " in *" $z "*) ;; *) continue ;; esac
    [ -z "$want" ] || [ "$z" = "$want" ] || continue
    e="$(ts_epoch "$ts")"
    if [ -n "$e" ] && [ "$e" -ge $((since - SLACK_S)) ]; then
      FOUND=new FOUND_ZONE="$z"
      return 0
    fi
  done <<< "$out"
}

# The three checks before every create (README, Fallback region, step 0). Any doubt stops the retry.
precheck() {
  local vms ops rc=0
  vms="$(gcloud compute instances list --filter="name=$VM" --format='value(name,zone)')" \
    || stop 1 "gcloud compute instances list failed: cannot tell whether a $VM VM exists"
  [ -z "$vms" ] || stop 3 "a $VM instance exists ($(echo "$vms" | tr '\t\n' '  ')): it is the session; no new create. If this retry made it, it is UNGUARDED: delete it by hand (README Step 7)"
  ops="$(gcloud compute operations list --filter='operationType=insert AND status!=DONE' --format='value(name,targetLink)')" \
    || stop 1 "gcloud compute operations list failed: cannot tell whether an insert is pending"
  [ -z "$ops" ] || stop 3 "an insert operation is not DONE ($(echo "$ops" | tr '\t\n' '  ')): wait for it, then check instances list"
  pgrep -f 'compute instances [c]reate' > /dev/null 2>&1 || rc=$?
  case "$rc" in
    0) stop 3 "another 'gcloud compute instances create' is running (pgrep -fl 'compute instances [c]reate')" ;;
    1) ;;
    *) stop 1 "pgrep failed (exit $rc): cannot tell whether another create is running" ;;
  esac
}

# after_error ZONE SINCE RC: a create failed with an error that is not a stockout. Poll for up to 2 min for a VM the
# error hid; returns if one landed in ZONE (CREATED-AFTER-ERROR), stops otherwise.
after_error() {
  local zone="$1" since="$2" rc="$3" until_t ops=""
  until_t=$(($(date +%s) + 2 * MIN_S))
  say "the create in $zone failed (exit $rc), not a stockout: checking for up to 2 min that no VM landed anyway"
  while :; do
    find_new_vm "$zone" "$since"
    case "$FOUND" in
      new)
        log_line "CREATED-AFTER-ERROR zone=$zone vm=$VM: the create returned exit $rc but the VM landed"
        echo "CREATED-AFTER-ERROR $zone"
        return 0
        ;;
      other)
        stop 1 "the create in $zone failed (exit $rc) and a $VM VM exists that is not this try's ($(gcloud compute instances list --filter="name=$VM" --format='value(name,zone)' 2> /dev/null | tr '\t\n' '  ')): it is UNGUARDED; check it and delete it by hand if it is ours (README Step 7)"
        ;;
    esac
    ops="$(gcloud compute operations list --filter='operationType=insert AND status!=DONE' --format='value(name,targetLink)' 2> /dev/null || echo 'operations list failed')"
    [ "$(date +%s)" -lt "$until_t" ] || break
    sleep "$PAUSE_S"
  done
  if [ -n "$ops" ] || [ "$FOUND" = unknown ]; then
    stop 1 "the create in $zone failed (exit $rc); after 2 min an insert is still not DONE or the checks fail (${ops:-instances list failed}): a VM may still land UNGUARDED. Check gcloud compute instances list --filter=name=$VM by hand and delete it (README Step 7)"
  fi
  stop 1 "the create in $zone failed with an error that is not a stockout (exit $rc; output above); no $VM landed in 2 min"
}

# try_create ZONE: sets RESULT to created or stockout; exits on any other error unless the VM landed anyway.
RESULT=""
try_create() {
  local zone="$1" region subnet out rc=0 began
  region="$(region_of "$zone")"
  subnet="$(subnet_of "$region")"
  out="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-create.XXXXXX")"
  say "create $VM in $zone (subnet $subnet)"
  began="$(date +%s)"
  gcloud compute instances create "$VM" \
    --zone="$zone" \
    --machine-type=g2-standard-4 \
    --provisioning-model=STANDARD \
    --maintenance-policy=TERMINATE --no-restart-on-failure \
    --max-run-duration=4h --instance-termination-action=DELETE \
    --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
    --boot-disk-size=100GB --boot-disk-type=pd-balanced --boot-disk-auto-delete \
    --network=gcs-n51-net --subnet="$subnet" --tags=gcs-n51 \
    --no-service-account --no-scopes > "$out" 2>&1 || rc=$?
  sed 's/^/    /' "$out"
  if [ "$rc" -ne 0 ]; then
    if ! grep -Eq 'QUOTA_EXCEEDED|[Qq]uota.*exceeded' "$out" \
      && grep -Eq 'ZONE_RESOURCE_POOL_EXHAUSTED|STOCKOUT|RESOURCE_EXHAUSTED|[Rr]esource pool exhausted|does not have enough resources available' "$out"; then
      rm -f "$out"
      log_line "STOCKOUT zone=$zone"
      RESULT=stockout
      return 0
    fi
    rm -f "$out"
    after_error "$zone" "$began" "$rc"
  else
    rm -f "$out"
  fi
  RESULT=created
}

# on_created ZONE: record the session, start the guard detached, print the CREATED line and exit 0.
on_created() {
  local zone="$1" region subnet stamp created_ts="" tries=0 guard_log pid waited=0 limit check
  CREATED_ZONE="$zone"
  stamp="$(utc)"
  printf 'ZONE=%s\nCREATED=pending\nGO=%s\nAT=%s\n' "$zone" "$GO_DATE" "$stamp" > "$CREATED_FILE"
  region="$(region_of "$zone")"
  subnet="$(subnet_of "$region")"
  KEY_EXP="$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ)"
  printf 'ZONE=%s\nVM=%s\nREGION=%s\nSUBNET=%s\nKEY_EXP=%s\n' "$zone" "$VM" "$region" "$subnet" "$KEY_EXP" > "$SESSION_FILE"
  while [ "$tries" -lt 5 ]; do
    tries=$((tries + 1))
    created_ts="$(gcloud compute instances describe "$VM" --zone="$zone" --format='value(creationTimestamp)' 2> /dev/null || true)"
    [ -z "$created_ts" ] || break
    [ "$tries" -ge 5 ] || sleep "$PAUSE_S"
  done
  if [ -z "$created_ts" ]; then
    echo "cannot read the new VM's creationTimestamp after 5 tries: the guard will not delete it (check by hand)" >&2
  fi
  printf 'ZONE=%s\nCREATED=%s\nGO=%s\nAT=%s\n' "$zone" "${created_ts:-unreadable}" "$GO_DATE" "$stamp" > "$CREATED_FILE"
  log_line "CREATED zone=$zone vm=$VM created=${created_ts:-unreadable} go=$GO_DATE in=$IN"
  check=LAUNCH-CHECK-WRONG
  if gcloud compute instances describe "$VM" --zone="$zone" --format="$LAUNCH_FORMAT" > "$IN/launch-check.yaml"; then
    if grep -q 'instanceTerminationAction: DELETE' "$IN/launch-check.yaml" \
      && grep -q "seconds: '14400'" "$IN/launch-check.yaml"; then
      check=LAUNCH-CHECK-OK
    fi
  else
    echo "the launch check failed: run the README's 'Check the cap is set' by hand into $IN" >&2
  fi
  log_line "$check zone=$zone"
  echo "$check"
  guard_log="$HOME/gcs-n51-guard-$(date -u +%Y%m%dT%H%M%SZ).log"
  nohup caffeinate -is bash "$HERE/idle-guard.sh" --zone "$zone" --vm "$VM" --created "$created_ts" \
    --guard "$GUARD" --key-exp "$KEY_EXP" >> "$guard_log" 2>&1 < /dev/null &
  pid=$!
  limit="$(awk -v s="$GUARD_START_S" 'BEGIN { printf "%d", s * 10 }')"
  until grep -q '^GUARD-START ' "$guard_log" 2> /dev/null; do
    [ "$waited" -lt "$limit" ] || exit 1  # on_exit prints CREATED-UNGUARDED
    sleep 0.1
    waited=$((waited + 1))
  done
  GUARD_STARTED=1
  log_line "GUARD-LAUNCHED zone=$zone pid=$pid log=$guard_log"
  echo "CREATED $zone IN=$IN GUARD-PID=$pid GUARD-LOG=$guard_log"
  exit 0
}

retry_began="$(date +%s)"
end=$((retry_began + HOURS * 60 * MIN_S))
round=0
say "retry: zones $ZONES; every $EVERY min for up to $HOURS h; idle guard $GUARD min; go $GO_DATE; log $LOG"
log_line "RETRY-START every=${EVERY}min hours=$HOURS guard=${GUARD}min go=$GO_DATE in=$IN"
while :; do
  round=$((round + 1))
  say "round $round ($(utc))"
  for zone in $ZONES; do
    precheck
    try_create "$zone"
    if [ "$RESULT" = created ]; then
      on_created "$zone"
    fi
  done
  now="$(date +%s)"
  if [ $((now + EVERY * MIN_S)) -ge "$end" ]; then
    find_new_vm "" "$retry_began"  # a stockout reply can hide a VM that landed: look once more
    case "$FOUND" in
      new)
        log_line "CREATED-AFTER-ERROR zone=$FOUND_ZONE vm=$VM: found by the last check before NO-CAPACITY"
        echo "CREATED-AFTER-ERROR $FOUND_ZONE"
        on_created "$FOUND_ZONE"
        ;;
      other) stop 3 "a $VM VM exists that this retry did not create: check it by hand (README Step 7)" ;;
      unknown) stop 1 "gcloud compute instances list failed: cannot confirm no VM landed before NO-CAPACITY" ;;
    esac
    log_line "NO-CAPACITY after $round rounds"
    echo NO-CAPACITY
    exit 6
  fi
  say "no zone had capacity; next round in $EVERY min"
  sleep $((EVERY * MIN_S))
done
