#!/usr/bin/env bash
# Step 5: the measured session (N5.1 spec, "The measured session"). Needs steps 0-4 done and the owner's go.
#   idle-start -> train (synthetic PyTorch job) -> idle-gap -> infer-load (vLLM starts) -> infer (ibench load)
#   -> idle-end, with the DCGM exporter scraped once a second throughout.
# Writes results/real-vm/<run_id>/ in the repo copy on the VM; copy it back to the laptop (runbook/README.md).
# Not idempotent by design: each run is a new run id. Re-running after a failure starts a fresh run.
#
# Required environment (sudo drops it, so pass it with --preserve-env; runbook/README.md, step 5):
#   GCS_PROVIDER, GCS_INSTANCE_TYPE, GCS_REGION, GCS_HOURLY_USD (the on-demand price you are paying)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"
guards

in_multiplexer() {  # inside tmux or screen? sudo drops $TMUX and $STY, so walk up the process tree too
  [ -z "${TMUX:-}${STY:-}" ] || return 0
  local pid=$$ line
  while [ "$pid" -gt 1 ] 2> /dev/null; do
    line="$(ps -o ppid=,comm= -p "$pid" 2> /dev/null || true)"
    [ -n "$line" ] || return 1
    case "$line" in *tmux* | *screen*) return 0 ;; esac
    pid="$(awk '{print $1}' <<< "$line")"
  done
  return 1
}
if ! in_multiplexer; then
  echo "WARNING ($SCRIPT): not inside tmux or screen. A dropped SSH connection would kill the run midway;" \
    "start it inside 'tmux new -s gcs' (README step 5)." >&2
fi

REPO="$(cd "$HERE/.." && pwd)"
METRICS_URL="http://127.0.0.1:$GCS_DCGM_EXPORTER_PORT/metrics"
PYIMG="$GCS_PYTORCH_IMAGE@$GCS_PYTORCH_DIGEST"
VLLMIMG="$GCS_VLLM_IMAGE@$GCS_VLLM_DIGEST"
EXPORTER_IMG="$GCS_DCGM_EXPORTER_IMAGE@$GCS_DCGM_EXPORTER_DIGEST"
HF="$GCS_STATE_DIR/hf-cache"
VLLM_URL="http://127.0.0.1:8000"

if [ "$DRY_RUN" -eq 0 ]; then
  missing=""
  for v in GCS_PROVIDER GCS_INSTANCE_TYPE GCS_REGION GCS_HOURLY_USD; do
    [ -n "${!v:-}" ] || missing="$missing $v"
  done
  [ -z "$missing" ] || die "set$missing first (where the run happens and what it costs per hour; README step 5)"
  # D-27: the exported region must be the VM's own. gce_meta keeps only the zone's name (us-east4-a, not
  # projects/N/zones/us-east4-a), so ${z%-*} is its region; "unknown" (no metadata answer) is left to step 8.
  z="$(gce_meta zone)"; [ "$z" = unknown ] || [ "${z%-*}" = "$GCS_REGION" ] || die "GCS_REGION=$GCS_REGION but this VM is in $z: export that region's values (README step 5, D-27)"
  [ -e "$GCS_SHUTDOWN_SCHEDULED_FILE" ] || die "no auto-shutdown scheduled: run sudo bash runbook/00-safeguard.sh first"
  curl -fsS --max-time 10 "$METRICS_URL" > /dev/null || die "the DCGM exporter does not answer at $METRICS_URL (step 4)"
fi
PROVIDER="${GCS_PROVIDER:-dry-run}"
INSTANCE="${GCS_INSTANCE_TYPE:-dry-run}"
RUN_ID="realvm-$PROVIDER-$INSTANCE-$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$REPO/results/real-vm/$RUN_ID"
STOP="$OUT/.capture-stop"

now() { date +%s.%N; }
mark() {  # mark PHASE START END
  printf '+ phase %s ends\n' "$1"
  if [ "$DRY_RUN" -eq 0 ]; then
    printf '{"phase": "%s", "start_wall_s": %s, "end_wall_s": %s}\n' "$1" "$2" "$3" >> "$OUT/phases.jsonl"
  fi
}
idle() {  # idle PHASE SECONDS
  local t0
  t0="$(now)"
  run sleep "$2"
  mark "$1" "$t0" "$(now)"
}
cleanup() {
  [ "$DRY_RUN" -eq 1 ] && return 0
  touch "$STOP" 2> /dev/null || true
  docker rm -f gcs-train gcs-vllm > /dev/null 2>&1 || true
  [ -z "${CAPTURE_PID:-}" ] || wait "$CAPTURE_PID" 2> /dev/null || true
}
trap cleanup EXIT

say "run id: $RUN_ID"
run mkdir -p "$OUT" "$HF"

# --- prepare (outside the measured phases) ---
if [ "$(uv --version 2> /dev/null || true)" = "uv $GCS_UV_VERSION" ]; then
  say "uv $GCS_UV_VERSION already installed"
else
  TGZ="$GCS_STATE_DIR/uv-x86_64-unknown-linux-gnu.tar.gz"
  run curl -fsSL -o "$TGZ" "https://github.com/astral-sh/uv/releases/download/$GCS_UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz"
  verify_sha256 "$TGZ" "$GCS_UV_SHA256"
  run tar -xzf "$TGZ" -C /usr/local/bin --strip-components=1 uv-x86_64-unknown-linux-gnu/uv uv-x86_64-unknown-linux-gnu/uvx
fi
run uv sync --frozen --project "$REPO"
run docker pull "$PYIMG"
run docker pull "$VLLMIMG"
# the model is fetched before the measured phases (Apache-2.0, DATA_CARD.md; no token needed)
run docker run --rm --entrypoint hf -v "$HF:/root/.cache/huggingface" "$VLLMIMG" download "$GCS_VLLM_MODEL"
run_logged "$OUT/runbook-check.txt" bash "$HERE/runbook-check.sh" \
  || die "runbook-check failed (see $OUT/runbook-check.txt): fix the step it names before measuring anything"

# --- measured session ---
printf '+ %s &\n' "uv run --project $REPO python -m gcs.realvm capture --url $METRICS_URL --out $OUT --stop-file $STOP"
if [ "$DRY_RUN" -eq 0 ]; then
  uv run --project "$REPO" python -m gcs.realvm capture --url "$METRICS_URL" --out "$OUT" --stop-file "$STOP" &
  CAPTURE_PID=$!
fi
idle idle-start "$GCS_IDLE_START_S"

t0="$(now)"
run_logged "$OUT/train.log" docker run --rm --name gcs-train --gpus all -v "$HERE/workloads:/w:ro" "$PYIMG" \
  python /w/train_synthetic.py --seconds "$GCS_TRAIN_S"
mark train "$t0" "$(now)"

idle idle-gap "$GCS_IDLE_GAP_S"

t0="$(now)"
run docker run -d --name gcs-vllm --gpus all --ipc=host -p 127.0.0.1:8000:8000 -e HF_HUB_OFFLINE=1 \
  -v "$HF:/root/.cache/huggingface" "$VLLMIMG" "$GCS_VLLM_MODEL" --dtype float16 --no-enable-prefix-caching \
  --gpu-memory-utilization "$GCS_VLLM_GPU_MEM_UTIL" --max-model-len 4096
printf '+ wait until %s/v1/models answers (at most 900 s)\n' "$VLLM_URL"
if [ "$DRY_RUN" -eq 0 ]; then
  deadline=$(($(date +%s) + 900))
  until curl -fsS --max-time 5 "$VLLM_URL/v1/models" > /dev/null 2>&1; do
    [ "$(date +%s)" -lt "$deadline" ] || { docker logs --tail 50 gcs-vllm >&2 || true; die "vLLM did not start in 900 s"; }
    grep -q true <<< "$(docker inspect -f '{{.State.Running}}' gcs-vllm 2> /dev/null || true)" \
      || { docker logs --tail 50 gcs-vllm >&2 || true; die "the vLLM container exited"; }
    sleep 2
  done
fi
t1="$(now)"
mark infer-load "$t0" "$t1"

GPU_NAME="$(nvidia-smi --query-gpu=name --format=csv,noheader 2> /dev/null | head -n 1 || true)"
GPU_NAME="${GPU_NAME:-dry-run}"
end=$(($(date +%s) + GCS_INFER_S))
while :; do
  run_logged "$OUT/ibench.log" uv run --project "$REPO" ibench run --base-url "$VLLM_URL" --engine vllm \
    --engine-version "$GCS_VLLM_VERSION" --model "$GCS_VLLM_MODEL" --cell short --concurrency 16 --requests 1024 \
    --repeats 1 --gpu-name "$GPU_NAME" --gpu-count 1 --driver "$GCS_DRIVER_VERSION" --cuda "$GCS_CUDA_RELEASE" \
    --provider "$PROVIDER" --project gpu-cluster-scheduler --results "$OUT/ibench" --repo-root "$REPO"
  [ "$DRY_RUN" -eq 0 ] && [ "$(date +%s)" -lt "$end" ] || break
done
run docker rm -f gcs-vllm
mark infer "$t1" "$(now)"

idle idle-end "$GCS_IDLE_END_S"
printf '+ stop the capture\n'
if [ "$DRY_RUN" -eq 0 ]; then
  touch "$STOP"
  wait "$CAPTURE_PID"
  CAPTURE_PID=""
fi

# --- record what ran, then compare ---
q() {  # q CMD...: first line of a read-only query; not run in a dry run
  if [ "$DRY_RUN" -eq 1 ]; then echo dry-run; return 0; fi
  "$@" 2> /dev/null | head -n 1 || true
}
ctk_version() { nvidia-ctk --version | sed -n 's/.*version \([0-9.]*\).*/\1/p'; }
code_sha() { cat "$REPO/CODE_SHA" 2> /dev/null || git -C "$REPO" rev-parse HEAD 2> /dev/null || echo unknown; }
nvcc_release() { "$GCS_CUDA_HOME/bin/nvcc" --version | grep release; }
run uv run --project "$REPO" python -m gcs.realvm runinfo --out "$OUT" \
  "run_id=$RUN_ID" "provider=$PROVIDER" "instance_type=$INSTANCE" "region=${GCS_REGION:-dry-run}" \
  "hourly_usd=${GCS_HOURLY_USD:-0}" "gpu_name=$GPU_NAME" \
  "gpu_memory_total=$(q nvidia-smi --query-gpu=memory.total --format=csv,noheader)" \
  "driver_version=$(q nvidia-smi --query-gpu=driver_version --format=csv,noheader)" \
  "cuda_version=$(q nvcc_release)" \
  "container_toolkit_version=$(q ctk_version)" \
  "docker_version=$(q docker version --format '{{.Server.Version}}')" \
  "exporter_image=$GCS_DCGM_EXPORTER_IMAGE" "exporter_digest=$GCS_DCGM_EXPORTER_DIGEST" \
  "exporter_repo_digest=$(q docker image inspect --format '{{index .RepoDigests 0}}' "$EXPORTER_IMG")" \
  "pytorch_image=$PYIMG" "vllm_image=$VLLMIMG" "model=$GCS_VLLM_MODEL" "kernel=$(uname -r)" \
  "os=$(os_field PRETTY_NAME)" "code_sha=$(q code_sha)" \
  "gce_machine_type=$(q gce_meta machine-type)" "gce_zone=$(q gce_meta zone)"
run uv run --project "$REPO" python -m gcs.realvm compare --run "$OUT"
say "done: $OUT"
say "next, from the laptop: copy it back (README step 6), then tear the VM down (README step 7)"
