#!/usr/bin/env bash
# Laptop only: retry the Launch create over the 11 D-27 zones until one has capacity, then hand the new VM to the
# idle guard and exit at once (L-19, L-20, L-21). Run it with bash (macOS bash 3.2 is enough), with your own gcloud
# credentials, from the repo root, as a background task of the orchestrating session, under caffeinate:
#   caffeinate -is bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] [--guard MIN] [--new-go STAMP]
#   --in DIR       a fresh, empty, durable folder: the launch record goes there (it becomes the session's IN)
#   --every MIN    minutes between rounds (default 15)
#   --hours H      stop after H hours without capacity (default 8)
#   --guard MIN    the idle guard's window after CREATED (default 20)
#   --new-go STAMP the UTC time (YYYY-MM-DDTHH:MMZ) of a new owner's go, in an "Owner's go" heading of RUN-STATE
#
# One session per go: it refuses to start while ~/.gcs-n51-created exists (written at CREATED, or as CREATED=MAYBE
# when a stop may have left a VM: ZONE, CREATED, GO, AT, WHY). --new-go overrides only if RUN-STATE.md has an
# "Owner's go" heading with that stamp and the stamp is newer than the file's GO (an older file's date-only GO needs a
# go on a later day). Without --new-go the GO is the newest stamp in an "Owner's go" heading. Every "Owner's go"
# heading must carry its UTC time as YYYY-MM-DDTHH:MMZ, or it stops.
#
# Before any create: perl is there (it starts the guard in its own session), no create of an earlier copy was left
# in flight (~/.gcs-n51-inflight: it becomes the MAYBE gate and it stops), and the firewall rule gcs-n51-ssh allows
# this laptop's public IPv4 (curl -4 ifconfig.me; neither address is printed). Each round tries the D-27 zones in
# order with the README's create command unchanged (every cost-guard flag) and that region's subnet, each under a
# time-out (GCS_CREATE_TIMEOUT_S, 600). Before EVERY create it checks instances list (before the first create any
# gcs-n51 stops it; after it, one created since the first create began is CREATED-AFTER-ERROR and adopted), that no
# insert operation is pending, and that no other `compute instances [c]reate` runs (pgrep: 0 stop, 1 go on, else
# error); one copy at a time (a lock dir in $HOME). A stockout or resource-exhausted error (not a quota error) moves
# on to the next zone. Any other error, a time-out, or a TERM, HUP or INT while the create is in flight (the create
# is stopped; CREATE-INTERRUPTED if nothing landed): for up to 2 min it polls instances list and pending inserts; a
# gcs-n51 in that zone created after the try began is CREATED-AFTER-ERROR and taken as created, else it stops. The
# same check runs once more before NO-CAPACITY. Once a create has been sent, every stop that may have left a VM
# writes the MAYBE gate and prints MAYBE-GATE <zone>.
#
# At CREATED: ~/.gcs-n51-created, ~/gcs-n51-session.env (ZONE, VM, REGION, SUBNET, KEY_EXP, IN; then GUARD_PID and
# GUARD_LOG; any older one is overwritten), the creationTimestamp (up to 5 reads; else the one in launch-check.yaml;
# else the guard gets --created-before the time the create returned or the VM was seen), DIR/launch-check.yaml and
# LAUNCH-CHECK-OK or LAUNCH-CHECK-WRONG. Then runbook/idle-guard.sh starts in its own session and process group
# (nohup, perl setsid, caffeinate -is; output in a fresh ~/gcs-n51-guard-<UTC stamp>.log) and, once it has logged
# GUARD-START, this checks the firewall again (FIREWALL-WARNING if it no longer fits), prints
#   CREATED <zone> IN=<dir> GUARD-PID=<pid> GUARD-LOG=<file>
# and exits 0 at once: the background task's completion is the orchestrator's CREATED signal. The guard's terminal
# tokens go to that log (runbook/idle-guard.sh).
#
# Exit: 0 CREATED (the guard runs on); 1 unexpected error (retry stopped; CREATED-UNGUARDED if the guard did not
# start); 2 usage; 3 stopped before a create (a VM exists, an insert is pending, another create or retry runs, the
# firewall does not fit, or no go is left); 6 no capacity within --hours.
# Test hooks (seconds): GCS_MINUTE_S (one minute, default 60), GCS_RETRY_PAUSE_S (10), GCS_GUARD_START_S (10),
# GCS_CREATE_TIMEOUT_S (600), GCS_DESCRIBE_TIMEOUT_S (60); the guard's own in runbook/idle-guard.sh. GCS_RETRY_LOG
# (default ~/gcs-n51-retry.log), GCS_RUN_STATE (default specs/N5.1-realvm/RUN-STATE.md).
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

IN="" EVERY=15 HOURS=8 GUARD=20 NEW_GO=""
while [ $# -gt 0 ]; do
  case "$1" in
    --in) [ $# -ge 2 ] || bad "--in needs a folder"; IN="$2"; shift ;;
    --every) [ $# -ge 2 ] || bad "--every needs minutes"; EVERY="$2"; shift ;;
    --hours) [ $# -ge 2 ] || bad "--hours needs hours"; HOURS="$2"; shift ;;
    --guard) [ $# -ge 2 ] || bad "--guard needs minutes"; GUARD="$2"; shift ;;
    --new-go) [ $# -ge 2 ] || bad "--new-go needs a UTC time"; NEW_GO="$2"; shift ;;
    -h | --help) usage ;;
    *) bad "unknown argument: $1" ;;
  esac
  shift
done
[ -n "$IN" ] || bad "--in DIR is required"
whole --every "$EVERY"; whole --hours "$HOURS"; whole --guard "$GUARD"
[ -z "$NEW_GO" ] || is_stamp "$NEW_GO" || bad "--new-go must be the go's UTC time as YYYY-MM-DDTHH:MMZ, got '$NEW_GO'"
case "$MIN_S" in '' | *[!0-9]*) bad "GCS_MINUTE_S must be whole seconds" ;; esac
whole GCS_CREATE_TIMEOUT_S "$CREATE_TIMEOUT_S"; whole GCS_DESCRIBE_TIMEOUT_S "$DESCRIBE_TIMEOUT_S"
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
undated="$(go_headings | { grep -vE "$STAMP_RE" || true; } | head -n 1)"
[ -z "$undated" ] || stop 3 "an \"Owner's go\" heading in RUN-STATE ($RUN_STATE) has no UTC time as YYYY-MM-DDTHH:MMZ ('$undated'): add the time the go was given to the heading"
if [ -n "$NEW_GO" ]; then
  go_headings | grep -qF -- "$NEW_GO" \
    || stop 3 "--new-go $NEW_GO: RUN-STATE ($RUN_STATE) has no \"Owner's go\" heading with that time; record the owner's go there first"
  GO="$NEW_GO"
else
  GO="$(go_headings | { grep -oE "$STAMP_RE" || true; } | sort | tail -n 1)"
  [ -n "$GO" ] || stop 3 "RUN-STATE ($RUN_STATE) has no \"Owner's go\" heading with a UTC time: no session is approved"
fi
if [ -e "$CREATED_FILE" ]; then
  used="$(sed -n 's/^GO=//p' "$CREATED_FILE" | head -n 1)"
  if [ -z "$NEW_GO" ]; then
    stop 3 "$CREATED_FILE exists: a CREATED or a MAYBE stop already used the go of ${used:-unknown time} ($(tr '\n' ' ' < "$CREATED_FILE")). Run again only with --new-go <YYYY-MM-DDTHH:MMZ> for a newer owner's go recorded in RUN-STATE"
  fi
  if is_stamp "$used"; then
    [[ "$NEW_GO" > "$used" ]] || stop 3 "--new-go $NEW_GO is not newer than the go already used ($used, in $CREATED_FILE)"
  elif is_date "$used"; then  # an older file holds a date only: a go later that same day cannot be told apart
    [[ "${NEW_GO%%T*}" > "$used" ]] || stop 3 "--new-go $NEW_GO is not newer than the go already used ($used, a date only, in $CREATED_FILE): it must be on a later day"
  else
    stop 3 "$CREATED_FILE has no readable GO: cannot tell whether --new-go $NEW_GO is newer; ask the owner"
  fi
  log_line "NEW-GO $NEW_GO (the go of $used was used, $CREATED_FILE)"
fi

if ! mkdir "$LOCK" 2> /dev/null; then
  stop 3 "another retry-create.sh holds the lock $LOCK; if none runs (pgrep -fl retry-[c]reate.sh), remove it with rmdir"
fi
CREATED_ZONE="" GUARD_STARTED=0 GATE_DONE=0 INFLIGHT_OURS=0 MAYBE_WHY="" MAYBE_ZONE="" FIRST_TRY="" SEEN_AT=""
SIG="" STOP_ON_SIG=0 CHILD_PID="" LIMIT_HIT=""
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
  rmdir "$LOCK" 2> /dev/null || true
  if [ -n "$CREATED_ZONE" ] && [ "$GUARD_STARTED" = 0 ]; then
    echo "CREATED-UNGUARDED $CREATED_ZONE: the VM exists and no guard runs; delete it by hand (README Step 7)"
    log_line "CREATED-UNGUARDED zone=$CREATED_ZONE vm=$VM exit=$rc: delete it by hand (README Step 7)" || true
  fi
}
trap on_exit EXIT
# record_signals: from the moment a create is sent until the retry stops or hands over, a TERM, HUP or INT is noted
# and acted on (the create is stopped, then checked) instead of killing the retry with a create of unknown outcome.
record_signals() { trap 'SIG=TERM' TERM; trap 'SIG=HUP' HUP; trap 'SIG=INT' INT; }

# with_timeout SECS CMD...: run CMD, stopped after SECS seconds (returns 124, LIMIT_HIT=timeout) or, while
# STOP_ON_SIG=1, as soon as a signal was noted (returns 124, LIMIT_HIT=signal). macOS has no timeout(1).
with_timeout() {
  local limit=$(($1 * 10)) waited=0 rc=0
  shift
  LIMIT_HIT=""
  "$@" &
  CHILD_PID=$!
  while kill -0 "$CHILD_PID" 2> /dev/null; do
    if [ "$STOP_ON_SIG" = 1 ] && [ -n "$SIG" ]; then LIMIT_HIT=signal; fi
    if [ "$waited" -ge "$limit" ]; then LIMIT_HIT=timeout; fi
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
  if [ "$STOP_ON_SIG" = 1 ] && [ -n "$SIG" ]; then LIMIT_HIT=signal; fi
  return "$rc"
}

# A create of an earlier copy that ended (killed, the laptop off) while its create was in flight or being checked.
if [ -e "$INFLIGHT_FILE" ]; then
  z="$(sed -n 's/^ZONE=//p' "$INFLIGHT_FILE" | head -n 1)"
  g="$(sed -n 's/^GO=//p' "$INFLIGHT_FILE" | head -n 1)"
  printf 'ZONE=%s\nCREATED=MAYBE\nGO=%s\nAT=%s\nWHY=%s\n' "${z:-unknown}" "${g:-$GO}" "$(utc)" \
    "an earlier retry ended while its create was in flight or being checked" > "$CREATED_FILE"
  rm -f "$INFLIGHT_FILE"
  echo "MAYBE-GATE ${z:-unknown}: $CREATED_FILE written with CREATED=MAYBE: the go is used"
  stop 3 "an earlier retry ended while its create in ${z:-unknown} was in flight or being checked ($INFLIGHT_FILE): a $VM VM may exist UNGUARDED. Run the three checks now (README, Retry for capacity) and delete any $VM by hand (README Step 7)"
fi
command -v perl > /dev/null 2>&1 || stop 3 "perl not found: it starts the idle guard in its own session (setsid); no create without it"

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
fw=0
fw_fits || fw=$?
case "$fw" in
  1) stop 3 "the firewall rule $FW_RULE does not allow this laptop's current public IPv4 (neither is printed): ssh to a new VM would fail and the guard would delete it. Update the rule first (README, Retry for capacity, \"The firewall rule\"), then run again" ;;
  2) stop 3 "cannot compare the firewall rule $FW_RULE with this laptop's public IPv4 (the describe or curl -4 https://ifconfig.me failed): check both by hand, then run again" ;;
esac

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
# after SINCE less the slack), other (a gcs-n51 that is not that), none, or unknown (the list failed); FOUND_ZONE,
# FOUND_LIST (what the list showed, one line). On new, SEEN_AT is the time it was seen.
FOUND="" FOUND_ZONE="" FOUND_LIST=""
find_new_vm() {
  local want="$1" since="$2" out name z ts e
  FOUND=none FOUND_ZONE="" FOUND_LIST=""
  if ! out="$(gcloud compute instances list --filter="name=$VM" --format='value(name,zone.basename(),creationTimestamp)' 2> /dev/null)"; then
    FOUND=unknown
    return 0
  fi
  [ -n "$out" ] || return 0
  FOUND=other FOUND_LIST="$(printf '%s' "$out" | tr '\t\n' '  ')"
  while IFS="$(printf '\t')" read -r name z ts; do
    [ "$name" = "$VM" ] || continue
    case " $ZONES " in *" $z "*) ;; *) continue ;; esac
    [ -z "$want" ] || [ "$z" = "$want" ] || continue
    e="$(ts_epoch "$ts")"
    if [ -n "$e" ] && [ "$e" -ge $((since - SLACK_S)) ]; then
      FOUND=new FOUND_ZONE="$z" SEEN_AT="$(utc)"
      return 0
    fi
  done <<< "$out"
}

# The three checks before every create (README, Fallback region, step 0). Any doubt stops the retry; once a create
# has been sent, a doubt about a VM writes the MAYBE gate.
precheck() {
  local vms ops rc=0
  if [ -z "$FIRST_TRY" ]; then
    vms="$(gcloud compute instances list --filter="name=$VM" --format='value(name,zone)')" \
      || stop 1 "gcloud compute instances list failed: cannot tell whether a $VM VM exists"
    [ -z "$vms" ] || stop 3 "a $VM instance exists ($(echo "$vms" | tr '\t\n' '  ')) before this retry sent any create: it is not this retry's. Check it by hand (README Step 7)"
  else
    find_new_vm "" "$FIRST_TRY"
    case "$FOUND" in
      new)
        log_line "CREATED-AFTER-ERROR zone=$FOUND_ZONE vm=$VM: found by the check before the next create"
        echo "CREATED-AFTER-ERROR $FOUND_ZONE"
        on_created "$FOUND_ZONE"
        ;;
      other)
        MAYBE_WHY="a $VM VM is listed after a create was sent ($FOUND_LIST)"
        stop 3 "a $VM instance exists after this retry sent a create ($FOUND_LIST): it may be UNGUARDED. Check it by hand and delete it if it is ours (README Step 7)"
        ;;
      unknown)
        MAYBE_WHY="instances list failed after a create was sent"
        stop 1 "gcloud compute instances list failed after a create was sent: cannot tell whether a $VM VM exists; it may be UNGUARDED. Check by hand (README Step 7)"
        ;;
    esac
  fi
  if ! ops="$(gcloud compute operations list --filter='operationType=insert AND status!=DONE' --format='value(name,targetLink)')"; then
    [ -z "$FIRST_TRY" ] || MAYBE_WHY="operations list failed after a create was sent"
    stop 1 "gcloud compute operations list failed: cannot tell whether an insert is pending"
  fi
  if [ -n "$ops" ]; then
    [ -z "$FIRST_TRY" ] || MAYBE_WHY="an insert is pending after a create was sent"
    stop 3 "an insert operation is not DONE ($(echo "$ops" | tr '\t\n' '  ')): a $VM VM may land UNGUARDED; wait for it, then check instances list"
  fi
  pgrep -f 'compute instances [c]reate' > /dev/null 2>&1 || rc=$?
  case "$rc" in
    0) stop 3 "another 'gcloud compute instances create' is running (pgrep -fl 'compute instances [c]reate')" ;;
    1) ;;
    *) stop 1 "pgrep failed (exit $rc): cannot tell whether another create is running" ;;
  esac
}

# after_error ZONE SINCE RC HOW: the create failed with an error that is not a stockout (HOW=error), did not return
# in time (timeout), or a signal stopped it (signal). Poll for up to 2 min for a VM that landed anyway; returns if one
# landed in ZONE (CREATED-AFTER-ERROR), stops otherwise (the MAYBE gate is written on exit).
after_error() {
  local zone="$1" since="$2" rc="$3" how="$4" until_t ops="" what
  case "$how" in
    signal) what="the retry got SIG$SIG while the create in $zone was in flight (the create was stopped)" ;;
    timeout) what="the create in $zone did not return within ${CREATE_TIMEOUT_S} s (it was stopped)" ;;
    *) what="the create in $zone failed (exit $rc), not a stockout" ;;
  esac
  MAYBE_WHY="$what"
  until_t=$(($(date +%s) + 2 * MIN_S))
  say "$what: checking for up to 2 min that no VM landed anyway"
  while :; do
    find_new_vm "$zone" "$since"
    case "$FOUND" in
      new)
        log_line "CREATED-AFTER-ERROR zone=$zone vm=$VM: $what, but the VM landed"
        echo "CREATED-AFTER-ERROR $zone"
        return 0
        ;;
      other)
        [ "$how" != signal ] || echo "CREATE-INTERRUPTED $zone"
        stop 1 "$what, and a $VM VM exists that is not this try's ($FOUND_LIST): it is UNGUARDED; check it and delete it by hand if it is ours (README Step 7)"
        ;;
    esac
    ops="$(gcloud compute operations list --filter='operationType=insert AND status!=DONE' --format='value(name,targetLink)' 2> /dev/null || echo 'operations list failed')"
    [ "$(date +%s)" -le "$until_t" ] || break  # past it, not at it: whole seconds must never cut the 2 min short
    sleep "$PAUSE_S"
  done
  [ "$how" != signal ] || echo "CREATE-INTERRUPTED $zone"
  if [ -n "$ops" ] || [ "$FOUND" = unknown ]; then
    stop 1 "$what; after 2 min an insert is still not DONE or the checks fail (${ops:-instances list failed}): a VM may still land UNGUARDED. Check gcloud compute instances list --filter=name=$VM by hand and delete it (README Step 7)"
  fi
  stop 1 "$what; no $VM landed in 2 min (output above). The go counts as used (MAYBE gate)"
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
  [ -n "$FIRST_TRY" ] || FIRST_TRY="$began"
  SIG=""
  record_signals
  printf 'ZONE=%s\nGO=%s\nAT=%s\nPID=%s\n' "$zone" "$GO" "$(utc)" "$$" > "$INFLIGHT_FILE"
  INFLIGHT_OURS=1 MAYBE_ZONE="$zone"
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
    trap - TERM HUP INT
    log_line "STOCKOUT zone=$zone"
    [ -z "$SIG" ] || stop 3 "stopped by SIG$SIG; the create in $zone had returned a stockout, so none is in flight"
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
# on_created ZONE: record the session, start the guard in its own session, print the CREATED line and exit 0.
on_created() {
  local zone="$1" region subnet stamp created_ts="" tries=0 guard_log pid waited=0 limit check f fw=0
  record_signals  # a TERM now must not leave the VM without its guard: it is noted, the guard starts first
  STOP_ON_SIG=0
  CREATED_ZONE="$zone"
  stamp="$(utc)"
  printf 'ZONE=%s\nCREATED=pending\nGO=%s\nAT=%s\n' "$zone" "$GO" "$stamp" > "$CREATED_FILE"
  GATE_DONE=1
  rm -f "$INFLIGHT_FILE"
  INFLIGHT_OURS=0
  region="$(region_of "$zone")"
  subnet="$(subnet_of "$region")"
  KEY_EXP="$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ)"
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
  guard_log="$HOME/gcs-n51-guard-$(date -u +%Y%m%dT%H%M%SZ).log"
  # Its own session and process group (setsid), so a process-group kill of this task's shell cannot reach it (L-21);
  # nohup for a hangup; caffeinate execs the guard (its pid stays the guard's bash) and keeps the laptop awake.
  nohup perl -MPOSIX -e 'defined(POSIX::setsid()) or die "setsid: $!\n"; exec @ARGV or die "exec: $!\n"' -- \
    caffeinate -is bash "$HERE/idle-guard.sh" --zone "$zone" --vm "$VM" "$GARG" "$GVAL" \
    --guard "$GUARD" --key-exp "$KEY_EXP" >> "$guard_log" 2>&1 < /dev/null &
  pid=$!
  limit="$(awk -v s="$GUARD_START_S" 'BEGIN { printf "%d", s * 10 }')"
  until grep -q '^GUARD-START ' "$guard_log" 2> /dev/null; do
    [ "$waited" -lt "$limit" ] || exit 1  # on_exit prints CREATED-UNGUARDED
    sleep 0.1
    waited=$((waited + 1))
  done
  GUARD_STARTED=1
  printf 'GUARD_PID=%s\nGUARD_LOG=%s\n' "$pid" "$guard_log" >> "$SESSION_FILE"
  log_line "GUARD-LAUNCHED zone=$zone pid=$pid log=$guard_log${SIG:+ (SIG$SIG noted during CREATED: the guard was started first)}"
  fw_fits || fw=$?
  if [ "$fw" != 0 ]; then
    echo "FIREWALL-WARNING: the rule $FW_RULE does not allow this laptop's public IPv4 now (or it cannot be read): ssh will fail and the guard will delete the VM. Update the rule now (README, Retry for capacity, \"The firewall rule\")"
    log_line "FIREWALL-WARNING zone=$zone: the rule does not fit this laptop's public IPv4 (or cannot be read)"
  fi
  echo "CREATED $zone IN=$IN GUARD-PID=$pid GUARD-LOG=$guard_log"
  exit 0
}

retry_began="$(date +%s)"
end=$((retry_began + HOURS * 60 * MIN_S))
round=0
say "retry: zones $ZONES; every $EVERY min for up to $HOURS h; idle guard $GUARD min; go $GO; log $LOG"
log_line "RETRY-START every=${EVERY}min hours=$HOURS guard=${GUARD}min go=$GO in=$IN"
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
    find_new_vm "" "$FIRST_TRY"  # a stockout reply can hide a VM that landed: look once more
    case "$FOUND" in
      new)
        log_line "CREATED-AFTER-ERROR zone=$FOUND_ZONE vm=$VM: found by the last check before NO-CAPACITY"
        echo "CREATED-AFTER-ERROR $FOUND_ZONE"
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
  sleep $((EVERY * MIN_S))
done
