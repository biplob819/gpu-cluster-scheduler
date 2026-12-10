#!/usr/bin/env bash
# Step 1: the NVIDIA driver, by hand, from NVIDIA's CUDA apt repository.
# Pins the driver with nvidia-driver-pinning-<version>, installs the open kernel modules (nvidia-open), then asks
# for a reboot. Idempotent: does nothing when the pinned driver is already loaded. Runs after step 1a
# (01a-kernel.sh): it refuses a kernel outside the tested GCS_KERNEL_SERIES, or headers of one (D-28, L-25).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"
guards

current="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -n 1 || true)"
# Only a version is a driver: with no driver loaded, nvidia-smi prints its "has failed" message on stdout (L-25).
case "$current" in *[!0-9.]*) current="" ;; esac
if [ "$current" = "$GCS_DRIVER_VERSION" ]; then
  say "NVIDIA driver $current already loaded; nothing to do"
  exit 0
elif [ -n "$current" ]; then
  say "found NVIDIA driver $current; installing the pinned $GCS_DRIVER_VERSION"
else
  say "no NVIDIA driver loaded; installing $GCS_DRIVER_VERSION"
fi

# The kernel, before anything is installed (D-28, L-25): the DKMS module is built for the running kernel and for every
# kernel with headers installed, and the pinned driver is tested on the GCS_KERNEL_SERIES series only (on 2026-12-10
# its build failed on the image's 7.0.0-1021-gcp). A dry run says what a real run would refuse, and goes on.
KVER="$(uname -r)"
kernel_problem=""
case "$KVER" in
  "$GCS_KERNEL_SERIES".*) ;;
  *) kernel_problem="the running kernel is $KVER, outside the $GCS_KERNEL_SERIES series the pinned driver $GCS_DRIVER_VERSION is tested on" ;;
esac
if [ -z "$kernel_problem" ]; then
  others=""
  while IFS= read -r pkg; do
    if [ -n "$pkg" ] && headers_outside_series "$pkg" "$GCS_KERNEL_SERIES"; then others="$others $pkg"; fi
  done <<< "$(installed_kernel_headers)"
  [ -z "$others" ] || kernel_problem="kernel headers outside the $GCS_KERNEL_SERIES series are installed:$others (DKMS would build the driver for them too, and one failed build fails the install)"
fi
if [ -z "$kernel_problem" ]; then
  say "kernel $KVER is in the tested $GCS_KERNEL_SERIES series"
elif [ "$DRY_RUN" -eq 1 ]; then
  say "WARNING: $kernel_problem. A real run stops here: run step 1a first (sudo bash runbook/01a-kernel.sh), reboot, step 0 (runbook/README.md, step 1a)"
else
  die "$kernel_problem. Run step 1a first: sudo bash runbook/01a-kernel.sh, reboot, re-run step 0, then this step (runbook/README.md, step 1a)"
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

write_file "$GCS_APT_CONF_DIR/99gcs-lock-timeout" 0644 'DPkg::Lock::Timeout "600";'
run apt-get update
# gcc and make by name: NVIDIA's dkms only Recommends a C compiler, --no-install-recommends skips Recommends, and the
# plain cloud image has none, so without them the DKMS module build fails (L-17). gcc is gcc-13 on Ubuntu 24.04.
run apt-get install -y --no-install-recommends "linux-headers-$KVER" ca-certificates curl gcc make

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

# apt can finish with the DKMS build failed; a reboot then comes back with no driver. Check the module is installed
# for the running kernel first (dkms status lines: "nvidia/<version>, <kernel>, <arch>: installed").
printf '+ %s\n' "dkms status -m nvidia -k $KVER"
if [ "$DRY_RUN" -eq 0 ]; then
  dkms_out="$(dkms status -m nvidia -k "$KVER" 2>&1 || true)"
  installed=0
  while IFS= read -r line; do
    case "$line" in "nvidia/"*", $KVER, "*": installed"*) installed=1 ;; esac
  done <<< "$dkms_out"
  [ "$installed" -eq 1 ] \
    || die "the nvidia DKMS module is not installed for kernel $KVER (dkms status said: ${dkms_out:-nothing}). Do not reboot. See the build log: ls /var/lib/dkms/nvidia/*/build/make.log (runbook/README.md, step 1)"
  say "nvidia DKMS module installed for kernel $KVER"
fi
say "REBOOT REQUIRED: note the boot id (cat /proc/sys/kernel/random/boot_id > ~/boot-id-before), sudo reboot, reconnect,"
say "  check the boot id changed (a retried ssh can reach the old system for a few seconds), then re-arm the"
say "  auto-shutdown first (the reboot cleared it): sudo bash runbook/00-safeguard.sh   then verify: nvidia-smi (runbook/README.md, step 1)"
