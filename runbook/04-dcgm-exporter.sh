#!/usr/bin/env bash
# Step 4: the DCGM exporter as a container (embedded DCGM), pinned by digest, published on 127.0.0.1 only (never on
# the VM's public address), collecting every 1 s. Idempotent: a running exporter with the pinned image is kept; any
# other is replaced.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"
guards

NAME=gcs-dcgm-exporter
IMG="$GCS_DCGM_EXPORTER_IMAGE@$GCS_DCGM_EXPORTER_DIGEST"
state="$(docker inspect -f '{{.State.Running}} {{.Config.Image}}' "$NAME" 2> /dev/null || true)"
if [ "$state" = "true $IMG" ]; then
  say "$NAME already running with the pinned image"
  exit 0
fi
if [ -n "$state" ]; then
  say "replacing $NAME (found: $state)"
  run docker rm -f "$NAME"
fi
run docker pull "$IMG"
# SYS_ADMIN: needed for the DCGM_FI_PROF_* profiling fields (NVIDIA's install guide).
run docker run -d --name "$NAME" --restart unless-stopped --gpus all --cap-add SYS_ADMIN \
  -e "DCGM_EXPORTER_INTERVAL=$GCS_DCGM_COLLECT_MS" -p "127.0.0.1:$GCS_DCGM_EXPORTER_PORT:9400" "$IMG"
say "verify (after ~10 s): curl -fsS http://127.0.0.1:$GCS_DCGM_EXPORTER_PORT/metrics | grep '^DCGM_FI_DEV_GPU_UTIL'"
