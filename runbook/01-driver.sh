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

# Secure Boot would refuse the unsigned DKMS module; stop early rather than after a reboot. mokutil if it answers,
# else the SecureBoot EFI variable (4 attribute bytes, then 1 = on); say so when neither can tell.
sb="$(mokutil --sb-state 2> /dev/null || true)"
case "$sb" in
  *"SecureBoot enabled"*) die "Secure Boot is enabled: launch the VM with Secure Boot off (runbook/README.md, step 1)" ;;
  *"SecureBoot disabled"*) say "Secure Boot is off (mokutil)" ;;
  *)
    efivar="$(find "$GCS_EFIVARS_DIR" -maxdepth 1 -name 'SecureBoot-*' 2> /dev/null | head -n 1 || true)"
    if [ -n "$efivar" ]; then
      sbval="$(od -An -t u1 -j 4 -N 1 "$efivar" | tr -d '[:space:]')"
      [ "$sbval" != "1" ] || die "Secure Boot is enabled ($efivar): launch the VM with Secure Boot off (README, step 1)"
      say "Secure Boot is off ($efivar)"
    else
      say "WARNING: Secure Boot state unknown (no mokutil answer, no SecureBoot variable in $GCS_EFIVARS_DIR); assuming off. If nvidia-smi fails after the reboot, check it first."
    fi
    ;;
esac

KVER="$(uname -r)"
write_file "$GCS_APT_CONF_DIR/99gcs-lock-timeout" 0644 'DPkg::Lock::Timeout "600";'
run apt-get update
run apt-get install -y --no-install-recommends "linux-headers-$KVER" ca-certificates curl

if [ "$(installed_version cuda-keyring)" = "1.1-1" ]; then
  say "cuda-keyring 1.1-1 already installed"
else
  run mkdir -p "$GCS_STATE_DIR"
  run curl -fsSL -o "$GCS_STATE_DIR/$GCS_CUDA_KEYRING_DEB" "$GCS_CUDA_REPO/$GCS_CUDA_KEYRING_DEB"
  verify_sha256 "$GCS_STATE_DIR/$GCS_CUDA_KEYRING_DEB" "$GCS_CUDA_KEYRING_SHA256"
  run dpkg -i "$GCS_STATE_DIR/$GCS_CUDA_KEYRING_DEB"
  run apt-get update
fi

run apt-get install -y --no-install-recommends "$GCS_DRIVER_PINNING_PKG"
run apt-get install -y --no-install-recommends "$GCS_DRIVER_PKG"
say "REBOOT REQUIRED: sudo reboot, reconnect, re-arm the auto-shutdown first (the reboot cleared it):"
say "  sudo bash runbook/00-safeguard.sh   then verify: nvidia-smi (runbook/README.md, step 1)"
