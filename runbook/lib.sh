# shellcheck shell=bash
# Shared helpers for runbook/*.sh. Sourced by each step after `set -euo pipefail`; never run on its own.
# Bash 3.2 compatible (the dry-run tests run on macOS); the VM has bash 5.
#
# Rules every step follows:
# - `run CMD...` prints "+ CMD" and runs it, unless --dry-run, which prints only. Read-only queries (is it already
#   installed?) run directly, also in --dry-run, so a dry run shows exactly what a real run would do.
# - Never `set -x`: it would echo expanded variables, and with them anything secret in the environment.
# - Every step is idempotent: re-running it after success changes nothing.

export DEBIAN_FRONTEND=noninteractive
DRY_RUN=0
SCRIPT="$(basename "$0")"
GCS_STATE_DIR="${GCS_STATE_DIR:-/opt/gcs-runbook}"
GCS_OS_RELEASE="${GCS_OS_RELEASE:-/etc/os-release}"
GCS_SHUTDOWN_SCHEDULED_FILE="${GCS_SHUTDOWN_SCHEDULED_FILE:-/run/systemd/shutdown/scheduled}"
GCS_APT_CONF_DIR="${GCS_APT_CONF_DIR:-/etc/apt/apt.conf.d}"
GCS_EFIVARS_DIR="${GCS_EFIVARS_DIR:-/sys/firmware/efi/efivars}"

load_versions() {
  # versions.env holds every pin. A variable already set in the environment wins (tests, deliberate overrides);
  # run.json records the versions actually found on the VM either way.
  local line key value
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in '' | '#'*) continue ;; esac
    key="${line%%=*}"
    value="${line#*=}"
    case "$key" in *[!A-Z0-9_]* | '') echo "ERROR: bad line in versions.env: $line" >&2; exit 1 ;; esac
    if [ -z "${!key+x}" ]; then
      export "$key=$value"
    fi
  done < "$HERE/versions.env"
}

# gce_meta KEY: one instance fact from the Compute Engine metadata server (machine-type, zone). It answers
# "projects/PROJECT_NUM/machineTypes/NAME" (or .../zones/NAME); only NAME is kept, so the project number never reaches
# the results (the repo is public). No credential is needed: the VM has no service account, and the metadata server
# answers any process on the VM. "unknown" when it does not answer or answers something else.
# https://cloud.google.com/compute/docs/metadata/predefined-metadata-keys (fetched 2026-12-08)
gce_meta() {
  local v
  v="$(curl -fsS --max-time 5 -H 'Metadata-Flavor: Google' \
    "http://metadata.google.internal/computeMetadata/v1/instance/$1" 2> /dev/null || true)"
  v="${v##*/}"
  case "$v" in '' | *[!a-z0-9-]*) echo unknown ;; *) echo "$v" ;; esac
}

usage_exit() {
  echo "usage: $SCRIPT [--dry-run]" >&2
  echo "  --dry-run  print every command this step would run, run none (no root, GPU or Ubuntu needed)" >&2
  exit 2
}

parse_args() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --dry-run) DRY_RUN=1 ;;
      -h | --help) usage_exit ;;
      *) echo "$SCRIPT: unknown argument: $1" >&2; usage_exit ;;
    esac
    shift
  done
}

say() { printf '==> %s\n' "$*"; }
die() { printf 'ERROR (%s): %s\n' "$SCRIPT" "$*" >&2; exit 1; }

run() {
  printf '+ %s\n' "$*"
  if [ "$DRY_RUN" -eq 0 ]; then
    "$@"
  fi
}

# run_logged FILE CMD...: like run, with the command's stdout and stderr appended to FILE (and shown).
run_logged() {
  local file="$1"
  shift
  printf '+ %s >> %s\n' "$*" "$file"
  if [ "$DRY_RUN" -eq 0 ]; then
    "$@" 2>&1 | tee -a "$file"
  fi
}

# write_file PATH MODE CONTENT: replace PATH with CONTENT (idempotent).
write_file() {
  printf '+ write %s (mode %s): %s\n' "$1" "$2" "$3"
  if [ "$DRY_RUN" -eq 0 ]; then
    printf '%s\n' "$3" > "$1"
    chmod "$2" "$1"
  fi
}

verify_sha256() {
  printf '+ sha256sum %s  # must equal %s\n' "$1" "$2"
  if [ "$DRY_RUN" -eq 0 ]; then
    local actual
    actual="$(sha256sum "$1" | cut -d' ' -f1)"
    [ "$actual" = "$2" ] || die "sha256 of $1 is $actual, expected $2: refusing to install it"
  fi
}

os_field() {
  # os_field KEY: the value of KEY in os-release, quotes stripped; empty if the file or key is missing.
  [ -r "$GCS_OS_RELEASE" ] || return 0
  sed -n "s/^$1=//p" "$GCS_OS_RELEASE" | head -n 1 | tr -d '"'
}

require_root() {
  [ "$(id -u)" = "0" ] || die "must run as root: sudo bash runbook/$SCRIPT (or --dry-run to only print the commands)"
}

require_ubuntu() {
  local id ver
  id="$(os_field ID)"
  ver="$(os_field VERSION_ID)"
  if [ "$id" != "$GCS_OS_ID" ] || [ "$ver" != "$GCS_OS_VERSION_ID" ]; then
    die "this runbook targets Ubuntu 24.04 (found: ${id:-unknown} ${ver:-unknown} in $GCS_OS_RELEASE)"
  fi
}

# guards: a real run needs root on Ubuntu 24.04; a dry run needs neither.
guards() {
  if [ "$DRY_RUN" -eq 1 ]; then
    say "DRY RUN: printing commands, running none"
  else
    require_root
    require_ubuntu
  fi
}

# installed_version PKG: the installed dpkg version, or empty.
installed_version() {
  dpkg-query -W -f='${Version}' "$1" 2>/dev/null || true
}

load_versions
