#!/usr/bin/env bash
# Step 1: the NVIDIA driver, by hand, from NVIDIA's CUDA apt repository.
# Pins the driver with nvidia-driver-pinning-<version>, installs the open kernel modules (nvidia-open), then asks
# for a reboot. Idempotent: does nothing when the pinned driver is already loaded.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"
guards

current="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -n 1 || true)"
if [ "$current" = "$GCS_DRIVER_VERSION" ]; then
  say "NVIDIA driver $current already loaded; nothing to do"
  exit 0
elif [ -n "$current" ]; then
  say "found NVIDIA driver $current; installing the pinned $GCS_DRIVER_VERSION"
else
  say "no NVIDIA driver loaded; installing $GCS_DRIVER_VERSION"
fi

# Secure Boot would refuse the unsigned DKMS module; stop early rather than after a reboot.
if command -v mokutil > /dev/null 2>&1 && mokutil --sb-state 2>/dev/null | grep -qi 'SecureBoot enabled'; then
  die "Secure Boot is enabled: launch the VM with Secure Boot off (runbook/README.md, step 1)"
fi

KVER="$(uname -r)"
write_file /etc/apt/apt.conf.d/99gcs-lock-timeout 0644 'DPkg::Lock::Timeout "600";'
run apt-get update
run apt-get install -y "linux-headers-$KVER" ca-certificates curl

if [ "$(installed_version cuda-keyring)" = "1.1-1" ]; then
  say "cuda-keyring 1.1-1 already installed"
else
  run mkdir -p "$GCS_STATE_DIR"
  run curl -fsSL -o "$GCS_STATE_DIR/$GCS_CUDA_KEYRING_DEB" "$GCS_CUDA_REPO/$GCS_CUDA_KEYRING_DEB"
  verify_sha256 "$GCS_STATE_DIR/$GCS_CUDA_KEYRING_DEB" "$GCS_CUDA_KEYRING_SHA256"
  run dpkg -i "$GCS_STATE_DIR/$GCS_CUDA_KEYRING_DEB"
  run apt-get update
fi

run apt-get install -y "$GCS_DRIVER_PINNING_PKG"
run apt-get install -y "$GCS_DRIVER_PKG"
say "REBOOT REQUIRED: sudo reboot, reconnect, then verify: nvidia-smi (runbook/README.md, step 1)"
