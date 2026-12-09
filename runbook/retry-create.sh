#!/usr/bin/env bash
# Laptop only: retry the Launch create over the 11 D-27 zones until one has capacity, then guard the new VM (L-19).
# Run it with bash (macOS bash 3.2 is enough), with your own gcloud credentials, from the repo root:
#   bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] [--guard MIN]
#   --in DIR     a fresh, empty, durable folder: the launch record goes there (it becomes the session's IN)
#   --every MIN  minutes between rounds (default 15)
#   --hours H    stop after H hours without capacity (default 8)
#   --guard MIN  the idle guard's window after CREATED (default 20)
#
# Each round tries the D-27 zones in order with the README's create command unchanged (every cost-guard flag) and
# that region's subnet. Before EVERY create it stops if a gcs-n51 instance exists, an insert operation is not DONE,
# or another `compute instances create` is running; one copy at a time (a lock dir in $HOME). A stockout or
# resource-exhausted error moves on to the next zone; any other error stops the retry.
# On success: ~/gcs-n51-session.env (ZONE, VM, REGION, SUBNET), DIR/launch-check.yaml, and `CREATED <zone>`.
# Then the idle guard, at once: for --guard minutes it checks over ssh for step 0's deadline file on the VM. Found:
# `GUARD-RELEASED`, exit 0. Not found by then (ssh never working counts as not found): it deletes the VM, but only if
# its creationTimestamp is still the one saved at CREATED, logs why in ~/gcs-n51-retry.log, prints
# `IDLE-DELETED <zone>`. The VM's own 4 h DELETE cap stays the outer bound.
#
# Exit: 0 guard released; 1 unexpected error (retry stopped); 2 usage; 3 stopped before a create (a VM exists, an
# insert is pending, another create or retry runs); 4 IDLE-DELETED; 5 the guard would not delete (creationTimestamp
# differs or unreadable); 6 no capacity within --hours.
# Test hooks (seconds): GCS_MINUTE_S (one minute, default 60), GCS_GUARD_POLL_S (default 30), GCS_SSH_TIMEOUT_S
# (default 90). The log file is GCS_RETRY_LOG (default ~/gcs-n51-retry.log).
set -euo pipefail

VM=gcs-n51
ZONES="us-central1-a us-central1-b us-central1-c us-east4-a us-east4-c us-east1-b us-east1-c us-east1-d us-west1-a us-west1-b us-west1-c"
MARKER=/var/lib/gcs-runbook/deadline
LAUNCH_FORMAT="yaml(creationTimestamp,machineType,zone,status,scheduling.automaticRestart,scheduling.instanceTerminationAction,scheduling.maxRunDuration,scheduling.onHostMaintenance,scheduling.provisioningModel,shieldedInstanceConfig.enableSecureBoot,resourceStatus.scheduling.terminationTimestamp)"
SESSION_FILE="$HOME/gcs-n51-session.env"
LOG="${GCS_RETRY_LOG:-$HOME/gcs-n51-retry.log}"
LOCK="$HOME/.gcs-n51-retry.lock"
MIN_S="${GCS_MINUTE_S:-60}"
POLL_S="${GCS_GUARD_POLL_S:-30}"
SSH_TIMEOUT_S="${GCS_SSH_TIMEOUT_S:-90}"

usage() {
  echo "usage: bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] [--guard MIN]" >&2
  echo "  defaults: --every 15 --hours 8 --guard 20 (runbook/README.md, Retry for capacity)" >&2
  exit 2
}
bad() { echo "retry-create.sh: $*" >&2; usage; }
whole() { case "$2" in '' | *[!0-9]*) bad "$1 must be a whole number, got '$2'" ;; esac; [ "$2" -ge 1 ] || bad "$1 must be at least 1"; }

IN="" EVERY=15 HOURS=8 GUARD=20
while [ $# -gt 0 ]; do
  case "$1" in
    --in) [ $# -ge 2 ] || bad "--in needs a folder"; IN="$2"; shift ;;
    --every) [ $# -ge 2 ] || bad "--every needs minutes"; EVERY="$2"; shift ;;
    --hours) [ $# -ge 2 ] || bad "--hours needs hours"; HOURS="$2"; shift ;;
    --guard) [ $# -ge 2 ] || bad "--guard needs minutes"; GUARD="$2"; shift ;;
    -h | --help) usage ;;
    *) bad "unknown argument: $1" ;;
  esac
  shift
done
[ -n "$IN" ] || bad "--in DIR is required"
whole --every "$EVERY"; whole --hours "$HOURS"; whole --guard "$GUARD"
for v in "$MIN_S" "$POLL_S" "$SSH_TIMEOUT_S"; do
  case "$v" in '' | *[!0-9]*) bad "GCS_MINUTE_S, GCS_GUARD_POLL_S and GCS_SSH_TIMEOUT_S must be whole seconds" ;; esac
done
[ -d "$IN" ] || bad "--in $IN is not a folder (make a fresh, empty one)"
[ -z "$(ls -A "$IN")" ] || bad "--in $IN is not empty: it would hold this launch's record (use a fresh folder)"

say() { printf '==> %s\n' "$*"; }
utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log_line() { printf '%s %s\n' "$(utc)" "$*" >> "$LOG"; }
stop() {  # stop CODE WHY
  printf 'STOPPED: %s\n' "$2" >&2
  log_line "STOPPED (exit $1): $2"
  exit "$1"
}

if ! mkdir "$LOCK" 2> /dev/null; then
  stop 3 "another retry-create.sh holds the lock $LOCK; if none runs (pgrep -fl retry-create.sh), remove it with rmdir"
fi
trap 'rmdir "$LOCK" 2> /dev/null || true' EXIT

region_of() { echo "${1%-*}"; }
subnet_of() {
  if [ "$1" = us-central1 ]; then echo gcs-n51-subnet; else echo "gcs-n51-subnet-$1"; fi
}

# The three checks before every create (README, Fallback region, step 0). Any doubt stops the retry.
precheck() {
  local vms ops
  vms="$(gcloud compute instances list --filter="name=$VM" --format='value(name,zone)')" \
    || stop 1 "gcloud compute instances list failed: cannot tell whether a $VM VM exists"
  [ -z "$vms" ] || stop 3 "a $VM instance exists ($(echo "$vms" | tr '\t\n' '  ')): it is the session; no new create"
  ops="$(gcloud compute operations list --filter='operationType=insert AND status!=DONE' --format='value(name,targetLink)')" \
    || stop 1 "gcloud compute operations list failed: cannot tell whether an insert is pending"
  [ -z "$ops" ] || stop 3 "an insert operation is not DONE ($(echo "$ops" | tr '\t\n' '  ')): wait for it, then check instances list"
  if pgrep -f 'compute instances create' > /dev/null 2>&1; then
    stop 3 "another 'gcloud compute instances create' is running (pgrep -fl 'compute instances create')"
  fi
}

# with_timeout SECS CMD...: run CMD, killed after SECS seconds (returns 124 then). macOS has no timeout(1).
with_timeout() {
  local limit=$(($1 * 10)) waited=0 pid
  shift
  "$@" &
  pid=$!
  while kill -0 "$pid" 2> /dev/null; do
    if [ "$waited" -ge "$limit" ]; then
      kill "$pid" 2> /dev/null || true
      wait "$pid" 2> /dev/null || true
      return 124
    fi
    sleep 0.1
    waited=$((waited + 1))
  done
  wait "$pid"
}

# marker_state ZONE: present | absent (ssh worked, no marker) | unreachable
marker_state() {
  local out
  out="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-ssh.XXXXXX")"
  with_timeout "$SSH_TIMEOUT_S" gcloud compute ssh "$VM" --zone="$1" --quiet --ssh-key-expire-after=8h \
    --ssh-flag=-oConnectTimeout=20 \
    --command="test -f $MARKER && echo GCS-MARKER-PRESENT || echo GCS-MARKER-ABSENT" > "$out" 2>&1 || true
  if grep -q '^GCS-MARKER-PRESENT' "$out"; then
    echo present
  elif grep -q '^GCS-MARKER-ABSENT' "$out"; then
    echo absent
  else
    echo unreachable
  fi
  rm -f "$out"
}

# guard ZONE CREATED_TS: never returns.
guard() {
  local zone="$1" saved="$2" start deadline now left nap state reached=0 why current
  start="$(date +%s)"
  deadline=$((start + GUARD * MIN_S))
  say "idle guard: $GUARD min for step 0's marker $MARKER on $VM in $zone (checked every ${POLL_S} s over ssh)"
  log_line "GUARD-START zone=$zone vm=$VM created=$saved window=${GUARD}min"
  while :; do
    state="$(marker_state "$zone")"
    case "$state" in
      present)
        log_line "GUARD-RELEASED zone=$zone vm=$VM created=$saved: the step-0 marker is on the VM"
        echo GUARD-RELEASED
        exit 0
        ;;
      absent) reached=1 ;;
    esac
    say "guard: marker $state"
    now="$(date +%s)"
    [ "$now" -le "$deadline" ] || break  # past it, not at it: whole seconds must never cut the window short
    left=$((deadline - now + 1))
    nap="$POLL_S"
    [ "$nap" -le "$left" ] || nap="$left"
    sleep "$nap"
  done
  if [ "$reached" -eq 1 ]; then
    why="the step-0 marker $MARKER was not on the VM after $GUARD min"
  else
    why="ssh to the VM never worked within $GUARD min, so the step-0 marker was never seen"
  fi
  current="$(gcloud compute instances describe "$VM" --zone="$zone" --format='value(creationTimestamp)' 2> /dev/null || true)"
  if [ -z "$current" ] || [ "$current" != "$saved" ]; then
    echo "the VM's creationTimestamp is '${current:-unreadable}', not '$saved' saved at CREATED: not deleting a VM this run did not create. Check by hand: gcloud compute instances list --filter=name=$VM" >&2
    log_line "GUARD-REFUSED zone=$zone vm=$VM saved=$saved now=${current:-unreadable}: $why, but the creationTimestamp does not match"
    echo "GUARD-REFUSED $zone"
    exit 5
  fi
  say "guard: $why: deleting $VM in $zone"
  if ! gcloud compute instances delete "$VM" --zone="$zone" --delete-disks=all --quiet; then
    log_line "GUARD-DELETE-FAILED zone=$zone vm=$VM created=$saved: $why"
    echo "the delete failed: delete it by hand now (README, Step 7); its 4 h cap is the outer bound" >&2
    exit 1
  fi
  log_line "IDLE-DELETED zone=$zone vm=$VM created=$saved: $why"
  echo "IDLE-DELETED $zone"
  exit 4
}

# try_create ZONE: sets RESULT to created or stockout; exits on any other error.
RESULT=""
try_create() {
  local zone="$1" region subnet out rc=0 vms
  region="$(region_of "$zone")"
  subnet="$(subnet_of "$region")"
  out="$(mktemp "${TMPDIR:-/tmp}/gcs-retry-create.XXXXXX")"
  say "create $VM in $zone (subnet $subnet)"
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
    if ! grep -Eq 'QUOTA_EXCEEDED|[Qq]uota .* exceeded' "$out" \
      && grep -Eq 'ZONE_RESOURCE_POOL_EXHAUSTED|STOCKOUT|RESOURCE_EXHAUSTED|[Rr]esource pool exhausted|does not have enough resources available' "$out"; then
      rm -f "$out"
      log_line "STOCKOUT zone=$zone"
      RESULT=stockout
      return 0
    fi
    rm -f "$out"
    vms="$(gcloud compute instances list --filter="name=$VM" --format='value(name,zone)' 2> /dev/null || true)"
    if [ -n "$vms" ]; then
      echo "a $VM VM exists after the failed create ($(echo "$vms" | tr '\t\n' '  ')): it is NOT guarded; delete it by hand (README, Step 7) or its 4 h cap deletes it" >&2
    fi
    stop 1 "the create in $zone failed with an error that is not a stockout (exit $rc; output above)"
  fi
  rm -f "$out"
  printf 'ZONE=%s\nVM=%s\nREGION=%s\nSUBNET=%s\n' "$zone" "$VM" "$region" "$subnet" > "$SESSION_FILE"
  RESULT=created
}

start="$(date +%s)"
end=$((start + HOURS * 60 * MIN_S))
round=0
say "retry: zones $ZONES; every $EVERY min for up to $HOURS h; idle guard $GUARD min; log $LOG"
log_line "RETRY-START every=${EVERY}min hours=$HOURS guard=${GUARD}min in=$IN"
while :; do
  round=$((round + 1))
  say "round $round ($(utc))"
  for zone in $ZONES; do
    precheck
    try_create "$zone"
    if [ "$RESULT" = created ]; then
      gcloud compute instances describe "$VM" --zone="$zone" --format="$LAUNCH_FORMAT" > "$IN/launch-check.yaml" \
        || echo "the launch check failed: run the README's 'Check the cap is set' by hand into $IN" >&2
      created_ts="$(gcloud compute instances describe "$VM" --zone="$zone" --format='value(creationTimestamp)' 2> /dev/null || true)"
      log_line "CREATED zone=$zone vm=$VM created=${created_ts:-unreadable} in=$IN"
      echo "CREATED $zone"
      if [ -z "$created_ts" ]; then
        echo "cannot read the new VM's creationTimestamp: the guard will not delete it (check by hand)" >&2
      fi
      guard "$zone" "$created_ts"
    fi
  done
  now="$(date +%s)"
  if [ $((now + EVERY * MIN_S)) -ge "$end" ]; then
    log_line "NO-CAPACITY after $round rounds"
    echo NO-CAPACITY
    exit 6
  fi
  say "no zone had capacity; next round in $EVERY min"
  sleep $((EVERY * MIN_S))
done
