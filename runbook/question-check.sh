#!/usr/bin/env bash
# Laptop only: the orchestrator's check before any question widget to the owner (L-24). Run it with bash, from
# anywhere, before opening a question widget, also a follow-up to one the owner asked for:
#   bash runbook/question-check.sh
# It is read-only and free: it reads this laptop's process table (pgrep -lf) and whether ~/.gcs-n51-inflight
# exists. It calls no gcloud, writes no file and stops nothing.
#   QUESTION-FREE running=<kinds> pids=<pids>   exit 3: a paid retry (retry-create.sh), its watchdog, the idle guard
#                                               or the session watch (idle-guard.sh) runs. Open no question widget;
#                                               put any question in plain text in the reply instead.
#   QUESTION-FREE inflight                      exit 3: ~/.gcs-n51-inflight exists, so a create may be in flight or
#                                               a VM may be unguarded (README, "Retry for capacity").
#   QUESTION-FREE pgrep-failed exit=<n>         exit 3: it cannot tell, so it fails closed.
#   QUESTIONS-OK                                exit 0: none of them runs and nothing is in flight.
# It prints pids and kinds only, never a command line. A command line of another process that names one of the two
# scripts (a grep, a tail of its log by name) also counts as running: that errs on the side of no widget.
# It does not see a VM nobody guards (CREATED-UNGUARDED, GUARD-ABORTED, GUARD-REFUSED, GUARD-DELETE-FAILED): the
# README has the orchestrator act on those at once, before any question.
set -euo pipefail

[ $# -eq 0 ] || { echo "usage: bash runbook/question-check.sh (no arguments)" >&2; exit 2; }

INFLIGHT_FILE="$HOME/.gcs-n51-inflight"
rc=0
# Each match with its full command line: -lf on macOS; procps pgrep (Linux) prints only the process name with -l and
# needs -a, which on macOS means "match the ancestors too" (L-26).
list=-lf
case "$(uname -s 2> /dev/null || true)" in Linux) list=-af ;; esac
out="$(pgrep "$list" 'runbook/(retry-create|idle-guard)[.]sh' 2> /dev/null)" || rc=$?
case "$rc" in
  0) ;;
  1) out="" ;;
  *) echo "QUESTION-FREE pgrep-failed exit=$rc"; exit 3 ;;
esac

kinds="" pids=""
add_kind() { case ",$kinds," in *",$1,"*) ;; *) kinds="${kinds:+$kinds,}$1" ;; esac; }
while IFS= read -r line; do
  [ -n "$line" ] || continue
  pid="${line%% *}"
  case "$pid" in '' | *[!0-9]*) continue ;; esac
  case "$line" in
    *"idle-guard.sh --session-watch"*) add_kind session-watch ;;
    *"retry-create.sh --watchdog-for"*) add_kind watchdog ;;
    *idle-guard.sh*) add_kind guard ;;
    *) add_kind retry ;;
  esac
  pids="${pids:+$pids }$pid"
done <<< "$out"

if [ -n "$pids" ]; then
  echo "QUESTION-FREE running=$kinds pids=$pids"
  exit 3
fi
if [ -e "$INFLIGHT_FILE" ]; then
  echo "QUESTION-FREE inflight"
  exit 3
fi
echo "QUESTIONS-OK"
