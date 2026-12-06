#!/usr/bin/env bash
# Step 0: the auto-shutdown safeguard (D-16). Run it first, right after logging in.
# Schedules a power-off GCS_AUTOSHUTDOWN_MIN minutes from now (default 240). Idempotent: if a shutdown is already
# scheduled it is left alone and never pushed later, so re-running this cannot extend the session.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"

MAX_MIN=300  # D-16: 5 h is the longest window the budget allows for one session (with room for one retry)
case "$GCS_AUTOSHUTDOWN_MIN" in
  '' | *[!0-9]*) die "GCS_AUTOSHUTDOWN_MIN must be a whole number of minutes" ;;
esac
if [ "$GCS_AUTOSHUTDOWN_MIN" -lt 1 ] || [ "$GCS_AUTOSHUTDOWN_MIN" -gt "$MAX_MIN" ]; then
  die "GCS_AUTOSHUTDOWN_MIN=$GCS_AUTOSHUTDOWN_MIN is outside 1..$MAX_MIN: the session budget (D-16) allows at most $MAX_MIN minutes"
fi

guards

if [ -e "$GCS_SHUTDOWN_SCHEDULED_FILE" ]; then
  say "auto-shutdown already scheduled ($(tr '\n' ' ' < "$GCS_SHUTDOWN_SCHEDULED_FILE")); not extended"
  exit 0
fi
run shutdown -h "+$GCS_AUTOSHUTDOWN_MIN" "gcs runbook: auto-shutdown after $GCS_AUTOSHUTDOWN_MIN min (D-16)"
say "auto-shutdown in $GCS_AUTOSHUTDOWN_MIN min. Check: cat $GCS_SHUTDOWN_SCHEDULED_FILE"
say "The provider must turn this OS power-off into a stop or terminate that ends billing: see runbook/README.md, step 0."
