#!/usr/bin/env bash
# Step 0: the auto-shutdown safeguard (D-16). Run it first, right after logging in, and again after every reboot.
# The first run writes an absolute deadline to disk (GCS_DEADLINE_FILE, default /var/lib/gcs-runbook/deadline):
# now + GCS_AUTOSHUTDOWN_MIN minutes (default 240). Every run, including the first, arms an OS power-off at that
# deadline. A reboot clears systemd's schedule (it lives in /run) but not the deadline, so re-running this after the
# reboot in step 1 re-arms to the same deadline. It never moves the deadline later; once it has passed, it powers
# off now.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"

MAX_MIN=300  # D-16: 5 h is the longest window the budget allows for one session (with room for one retry)
DEADLINE_FILE="${GCS_DEADLINE_FILE:-/var/lib/gcs-runbook/deadline}"
case "$GCS_AUTOSHUTDOWN_MIN" in
  '' | *[!0-9]*) die "GCS_AUTOSHUTDOWN_MIN must be a whole number of minutes" ;;
esac
if [ "$GCS_AUTOSHUTDOWN_MIN" -lt 1 ] || [ "$GCS_AUTOSHUTDOWN_MIN" -gt "$MAX_MIN" ]; then
  die "GCS_AUTOSHUTDOWN_MIN=$GCS_AUTOSHUTDOWN_MIN is outside 1..$MAX_MIN: the session budget (D-16) allows at most $MAX_MIN minutes"
fi

guards

now="$(date +%s)"
if [ -e "$DEADLINE_FILE" ]; then
  deadline="$(tr -d '[:space:]' < "$DEADLINE_FILE")"
  case "$deadline" in
    '' | *[!0-9]*) die "the deadline file $DEADLINE_FILE does not hold epoch seconds; fix or remove it by hand" ;;
  esac
  [ "$deadline" -le $((now + MAX_MIN * 60)) ] \
    || die "the deadline in $DEADLINE_FILE is more than $MAX_MIN min away: over the budget (D-16)"
  say "deadline from $DEADLINE_FILE: $deadline (epoch s); not moved"
else
  deadline=$((now + GCS_AUTOSHUTDOWN_MIN * 60))
  run mkdir -p "$(dirname "$DEADLINE_FILE")"
  write_file "$DEADLINE_FILE" 0644 "$deadline"
fi

left=$((deadline - now))
if [ "$left" -le 0 ]; then
  say "the deadline ($deadline) has passed: powering off now"
  run shutdown -h now "gcs runbook: deadline passed (D-16)"
  exit 0
fi

if [ -e "$GCS_SHUTDOWN_SCHEDULED_FILE" ]; then
  usec="$(sed -n 's/^USEC=//p' "$GCS_SHUTDOWN_SCHEDULED_FILE" | head -n 1)"
  case "$usec" in '' | *[!0-9]*) usec="" ;; esac
  if [ -n "$usec" ] && [ $((usec / 1000000)) -le "$deadline" ]; then
    say "auto-shutdown already scheduled at $((usec / 1000000)) (epoch s), at or before the deadline; not extended"
    exit 0
  fi
  say "the scheduled shutdown is later than the deadline or unreadable: re-arming to the deadline"
fi
minutes=$((left / 60))  # rounded down: never later than the deadline
if [ "$minutes" -lt 1 ]; then
  run shutdown -h now "gcs runbook: under a minute to the deadline (D-16)"
  exit 0
fi
run shutdown -h "+$minutes" "gcs runbook: auto-shutdown at the deadline, $minutes min from now (D-16)"
say "auto-shutdown in $minutes min. Check: cat $GCS_SHUTDOWN_SCHEDULED_FILE ; deadline in $DEADLINE_FILE"
say "Re-run this step after every reboot. The provider must turn the power-off into a terminate (README, step 0)."
