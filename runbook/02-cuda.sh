#!/usr/bin/env bash
# Step 2: the CUDA toolkit (pinned), then deviceQuery and vectorAdd from NVIDIA/cuda-samples at the matching tag,
# built for this GPU's own architecture. Idempotent: skips the install when nvcc is the pinned release, and the
# build when both binaries exist.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"
guards

NVCC="$GCS_CUDA_HOME/bin/nvcc"
if [ -x "$NVCC" ] && grep -q "release $GCS_CUDA_RELEASE," <<< "$("$NVCC" --version 2> /dev/null || true)"; then
  say "CUDA $GCS_CUDA_RELEASE already installed ($NVCC)"
else
  run apt-get install -y "$GCS_CUDA_TOOLKIT_PKG=$GCS_CUDA_TOOLKIT_VERSION" cmake build-essential git
fi
write_file /etc/profile.d/gcs-cuda.sh 0644 "export PATH=$GCS_CUDA_HOME/bin:\$PATH"

SRC="$GCS_STATE_DIR/cuda-samples"
BUILD="$GCS_STATE_DIR/cuda-samples-build"
if [ -x "$BUILD/deviceQuery" ] && [ -x "$BUILD/vectorAdd" ]; then
  say "CUDA samples already built in $BUILD"
  exit 0
fi
if [ "$(git -C "$SRC" describe --tags --exact-match 2> /dev/null || true)" = "$GCS_CUDA_SAMPLES_TAG" ]; then
  say "cuda-samples $GCS_CUDA_SAMPLES_TAG already cloned in $SRC"
else
  run rm -rf "$SRC"
  run git clone --depth 1 --branch "$GCS_CUDA_SAMPLES_TAG" "$GCS_CUDA_SAMPLES_REPO" "$SRC"
fi
run mkdir -p "$BUILD"
JOBS="$(nproc 2> /dev/null || echo 4)"
for sample in 1_Utilities/deviceQuery 0_Introduction/vectorAdd; do
  name="${sample##*/}"
  # native = the architecture of the GPU in this VM (CMake >= 3.24; Ubuntu 24.04 has 3.28)
  run cmake -S "$SRC/cpp/$sample" -B "$BUILD/$name-build" -DCMAKE_CUDA_ARCHITECTURES=native \
    -DCMAKE_CUDA_COMPILER="$NVCC"
  run cmake --build "$BUILD/$name-build" -j "$JOBS"
  if [ "$DRY_RUN" -eq 1 ]; then
    bin="$BUILD/$name-build/$name"
  else
    bin="$(find "$BUILD/$name-build" -type f -name "$name" -perm -u+x | head -n 1)"
    [ -n "$bin" ] || die "built $name but cannot find its binary under $BUILD/$name-build"
  fi
  run install -m 0755 "$bin" "$BUILD/$name"
done
say "verify: $BUILD/deviceQuery (last line 'Result = PASS'), $BUILD/vectorAdd (prints 'Unified Memory: CPU and GPU answers match')"
