#!/usr/bin/env bash
# Step 1a (before step 1): the pinned kernel, so the pinned driver's DKMS module builds (D-28, L-25).
# The image family boots whatever kernel Canonical last published: on 2026-12-10 that was 7.0.0-1021-gcp, and the
# nvidia 620.70.10 module does not build for it. This step installs the pinned GCS_KERNEL_VERSION, purges every other
# kernel headers package (DKMS builds for each kernel that has headers, and one failed build fails the driver
# install), holds the image's kernel meta package, and makes GRUB boot the pinned kernel. Then a reboot and step 0.
# Idempotent: does nothing when the pinned kernel runs, no other headers are installed and GRUB is set.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
parse_args "$@"
guards

K="$GCS_KERNEL_VERSION"
FLAVOUR="${K##*-}"                       # gcp
GRUB_DROPIN="$GCS_GRUB_D_DIR/99-gcs-kernel.cfg"
GRUB_LINE="GRUB_DEFAULT=\"Advanced options for Ubuntu>Ubuntu, with Linux $K\""
KVER="$(uname -r)"

# Every installed headers package that is not the pinned kernel's own (linux-headers-$K and
# linux-$FLAVOUR-headers-<abi>), the linux-headers-$FLAVOUR meta package included.
foreign=()
while IFS= read -r pkg; do
  [ -n "$pkg" ] || continue
  if ! headers_of_kernel "$pkg" "$K"; then foreign+=("$pkg"); fi
done <<< "$(installed_kernel_headers)"

if [ "$KVER" = "$K" ] && [ "${#foreign[@]}" -eq 0 ] && [ "$(cat "$GRUB_DROPIN" 2> /dev/null || true)" = "$GRUB_LINE" ]; then
  say "kernel $K is running, no other kernel headers are installed and GRUB boots it; nothing to do"
  exit 0
fi
say "running kernel $KVER; the runbook pins $K (D-28)"

# GRUB_DEFAULT below names the entry inside the "Advanced options for Ubuntu" submenu; with submenus disabled that
# path does not exist and GRUB boots its first entry, the image's kernel. Read-only; checked before anything changes.
if submenu_off="$(grub_submenu_disabled)"; then
  problem="GRUB_DISABLE_SUBMENU=$submenu_off is set ($GCS_GRUB_DEFAULT_FILE or $GCS_GRUB_D_DIR): the GRUB_DEFAULT this step writes needs the 'Advanced options for Ubuntu' submenu. This image needs a change to step 1a and a review (runbook/README.md, step 1a)"
  if [ "$DRY_RUN" -eq 1 ]; then say "WARNING: $problem. A real run stops here."; else die "$problem"; fi
fi

write_file "$GCS_APT_CONF_DIR/99gcs-lock-timeout" 0644 'DPkg::Lock::Timeout "600";'
run apt-get update
if [ "$DRY_RUN" -eq 0 ] && ! apt-cache show "linux-image-$K" > /dev/null 2>&1; then
  die "linux-image-$K is not in the Ubuntu archive any more: pick the newest 6.8 GCP kernel in noble-updates, record it in versions.env and D-28, and get a review before a session (runbook/README.md, step 1a)"
fi

# A failed step 1 leaves the driver half-installed (dpkg: "not fully installed"); purge those packages, by name, only
# the ones dpkg has in a half-installed state (apt refuses a whole purge line that names one it cannot find, L-25). A
# driver dpkg has as `installed` is left alone: its DKMS module is built for the new kernel when its headers arrive.
present=()
for pkg in nvidia-open nvidia-driver-open nvidia-dkms-open; do
  if pkg_half_installed "$pkg"; then present+=("$pkg"); fi
done
if [ "${#present[@]}" -gt 0 ]; then
  run apt-get -y purge "${present[@]}"
fi

run apt-get install -y --no-install-recommends "linux-image-$K" "linux-modules-$K" "linux-headers-$K"

# Hold the image's kernel meta package, so no newer image kernel arrives mid-session. Only that one: the metas that
# pull in headers are purged below, and apt will not purge a held package.
run apt-mark hold "linux-image-$FLAVOUR"
purge=()
if pkg_present "linux-$FLAVOUR"; then purge+=("linux-$FLAVOUR"); fi
purge+=("${foreign[@]+"${foreign[@]}"}")
if [ "${#purge[@]}" -gt 0 ]; then
  run apt-get -y purge "${purge[@]}"
fi

write_file "$GRUB_DROPIN" 0644 "$GRUB_LINE"
run update-grub
printf '+ %s\n' "grep \"menuentry 'Ubuntu, with Linux $K'\" $GCS_GRUB_CFG" "grep \"submenu 'Advanced options for Ubuntu'\" $GCS_GRUB_CFG" \
  "grub_entry_in_submenu $GCS_GRUB_CFG $K (the entry sits inside that submenu)"
if [ "$DRY_RUN" -eq 0 ]; then
  grep -qF "menuentry 'Ubuntu, with Linux $K'" "$GCS_GRUB_CFG" \
    || die "update-grub wrote no menu entry for $K in $GCS_GRUB_CFG: do not reboot (runbook/README.md, step 1a)"
  grep -qF "submenu 'Advanced options for Ubuntu'" "$GCS_GRUB_CFG" \
    || die "update-grub wrote no 'Advanced options for Ubuntu' submenu in $GCS_GRUB_CFG, which GRUB_DEFAULT names: do not reboot (runbook/README.md, step 1a)"
  grub_entry_in_submenu "$GCS_GRUB_CFG" "$K" \
    || die "the menu entry for $K is not inside the 'Advanced options for Ubuntu' submenu in $GCS_GRUB_CFG, so GRUB_DEFAULT names no entry: do not reboot (runbook/README.md, step 1a)"
  say "GRUB boots $K next"
fi
say "REBOOT REQUIRED: note the boot id (cat /proc/sys/kernel/random/boot_id > ~/boot-id-before), sudo reboot, reconnect,"
say "  check the boot id changed and uname -r prints $K (a retried ssh can reach the old system for a few seconds),"
say "  then re-arm the auto-shutdown first (the reboot cleared it): sudo bash runbook/00-safeguard.sh, then step 1 (runbook/README.md, step 1a)"
