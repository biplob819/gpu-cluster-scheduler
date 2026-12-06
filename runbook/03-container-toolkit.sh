#!/usr/bin/env bash
# Step 3: Docker (Ubuntu's docker.io) and the NVIDIA Container Toolkit (all four packages pinned and held), then the
# Docker runtime configured with nvidia-ctk. Idempotent: the install is skipped when the pinned toolkit is present;
# `nvidia-ctk runtime configure` rewrites the same daemon.json entry.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"
guards

PKGS="nvidia-container-toolkit nvidia-container-toolkit-base libnvidia-container-tools libnvidia-container1"
if [ "$(installed_version nvidia-container-toolkit)" = "$GCS_NCT_VERSION" ] && command -v docker > /dev/null 2>&1; then
  say "NVIDIA Container Toolkit $GCS_NCT_VERSION and Docker already installed"
else
  pinned=""
  for p in $PKGS; do pinned="$pinned $p=$GCS_NCT_VERSION"; done
  # shellcheck disable=SC2086 # word splitting of the package list is intended
  run apt-get install -y docker.io $pinned
fi
# shellcheck disable=SC2086
run apt-mark hold $PKGS
run nvidia-ctk runtime configure --runtime=docker
run systemctl restart docker
say "verify: sudo docker run --rm --gpus all $GCS_UBUNTU_IMAGE@$GCS_UBUNTU_DIGEST nvidia-smi -L"
