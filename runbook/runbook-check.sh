#!/usr/bin/env bash
# make runbook-check: on the rented GPU VM only, after steps 01-04. Four checks, each PASS or FAIL, all run:
#   nvidia-smi     the driver answers and is the pinned version
#   cuda-samples   deviceQuery prints "Result = PASS" and vectorAdd "Unified Memory: CPU and GPU answers match"
#                  (NVIDIA/cuda-samples v13.5: deviceQuery.cpp line 331, vectorAdd.cu line 128)
#   gpu-container  a container started with --gpus all sees the GPU
#   dcgm-exporter  the exporter's metrics endpoint serves GPU utilisation and framebuffer memory
# Exit 0 when all pass, 1 when any fails, 2 (checking nothing) on a machine without an NVIDIA GPU.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"

PROC="${GCS_NVIDIA_PROC_VERSION:-/proc/driver/nvidia/version}"
BUILD="$GCS_STATE_DIR/cuda-samples-build"
UBUNTU_IMG="$GCS_UBUNTU_IMAGE@$GCS_UBUNTU_DIGEST"
METRICS_URL="http://127.0.0.1:$GCS_DCGM_EXPORTER_PORT/metrics"

if [ "$DRY_RUN" -eq 1 ]; then
  say "DRY RUN: printing the checks, running none (no GPU needed)"
  printf '+ %s\n' "nvidia-smi -L" "nvidia-smi --query-gpu=driver_version --format=csv,noheader" \
    "$BUILD/deviceQuery" "$BUILD/vectorAdd" "docker run --rm --gpus all $UBUNTU_IMG nvidia-smi -L" \
    "curl -fsS --max-time 10 $METRICS_URL"
  exit 0
fi

no_gpu() {
  {
    echo "runbook-check: no NVIDIA GPU on this machine ($1)."
    echo "This target runs only on the rented GPU VM, after runbook steps 01-04 (runbook/README.md). Nothing was checked."
  } >&2
  exit 2
}
command -v nvidia-smi > /dev/null 2>&1 || no_gpu "nvidia-smi not found"
gpus="$(nvidia-smi -L 2>&1)" || no_gpu "nvidia-smi -L failed: $(printf '%s' "$gpus" | head -n 1)"
grep -q '^GPU [0-9]' <<< "$gpus" || no_gpu "nvidia-smi lists no GPU"
[ -r "$PROC" ] || no_gpu "$PROC is missing: no NVIDIA kernel module loaded"

DOCKER="docker"
[ "$(id -u)" = "0" ] || DOCKER="sudo docker"
failed=0
result() {  # result PASS|FAIL check detail
  printf '%s %s: %s\n' "$1" "$2" "$3"
  [ "$1" = PASS ] || failed=$((failed + 1))
}

drv="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>&1 | head -n 1 || true)"
if [ "$drv" = "$GCS_DRIVER_VERSION" ]; then
  result PASS nvidia-smi "driver $drv; $(printf '%s' "$gpus" | head -n 1)"
else
  result FAIL nvidia-smi "driver '$drv', pinned $GCS_DRIVER_VERSION"
fi

dq="$("$BUILD/deviceQuery" 2>&1 || true)"
va="$("$BUILD/vectorAdd" 2>&1 || true)"
if grep -qx 'Result = PASS' <<< "$dq" && grep -qx 'Unified Memory: CPU and GPU answers match' <<< "$va"; then
  result PASS cuda-samples "deviceQuery: Result = PASS; vectorAdd: Unified Memory: CPU and GPU answers match"
else
  result FAIL cuda-samples "deviceQuery: $(printf '%s' "$dq" | tail -n 1); vectorAdd: $(printf '%s' "$va" | tail -n 1)"
fi

# shellcheck disable=SC2086 # $DOCKER may be "sudo docker"
ctr="$($DOCKER run --rm --gpus all "$UBUNTU_IMG" nvidia-smi -L 2>&1 || true)"
if grep -q '^GPU 0:' <<< "$ctr"; then
  result PASS gpu-container "$(printf '%s' "$ctr" | head -n 1)"
else
  result FAIL gpu-container "$(printf '%s' "$ctr" | tail -n 1)"
fi

metrics="$(curl -fsS --max-time 10 "$METRICS_URL" 2>&1 || true)"
if grep -Eq '^DCGM_FI_DEV_GPU_UTIL(_RATIO)?\{' <<< "$metrics" \
  && grep -Eq '^DCGM_FI_DEV_FB_USED(_BYTES)?\{' <<< "$metrics"; then
  result PASS dcgm-exporter "$(printf '%s\n' "$metrics" | grep -c '^DCGM_') DCGM samples at $METRICS_URL"
else
  result FAIL dcgm-exporter "no GPU utilisation and framebuffer samples at $METRICS_URL"
fi

if [ "$failed" -eq 0 ]; then
  echo "ALL 4 CHECKS PASSED"
else
  echo "$failed OF 4 CHECKS FAILED"
  exit 1
fi
