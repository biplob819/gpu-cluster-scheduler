"""N5.1: the laptop capacity retry and its idle guard (runbook/retry-create.sh, runbook/idle-guard.sh; L-19, L-20).

Every tool that could reach the project or the machine is a fake on PATH: `gcloud` logs every call and answers from
files in a state folder, `pgrep` answers with the exit code in a state file, and `caffeinate` logs its arguments and
runs the command it wraps. No test can reach the real project or see a real process. The fake `compute ssh` runs the
guard's --command with bash, the VM's marker path mapped into the state folder, so the guard's shell logic is tested
as written. Time is scaled with GCS_MINUTE_S (seconds per minute) and the GCS_*_S pauses, so a 2-minute guard takes
2 s here.

retry-create.sh exits as soon as the guard has started (`CREATED <zone> IN=<dir> GUARD-PID=<pid> GUARD-LOG=<file>`);
the guard runs on as its own process and these tests wait on its log, as the orchestrator's watcher does.
"""
import calendar
import os
import re
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RB = ROOT / "runbook"
SCRIPT = RB / "retry-create.sh"
GUARD = RB / "idle-guard.sh"
MARKER = "/var/lib/gcs-runbook/deadline"
TS = "2026-12-09T05:10:00.000-08:00"
OLD_TS = "2020-01-01T00:00:00.000-08:00"
GO_DATE = "2026-12-09T05:00Z"  # an "Owner's go" heading's UTC time (m4: a full stamp, not a date)
MY_IP, OTHER_IP = "203.0.113.5", "198.51.100.9"  # documentation addresses (RFC 5737)
D27_ZONES = ["us-central1-a", "us-central1-b", "us-central1-c", "us-east4-a", "us-east4-c", "us-east1-b",
             "us-east1-c", "us-east1-d", "us-west1-a", "us-west1-b", "us-west1-c"]
CAP_FLAGS = ["--max-run-duration=4h", "--instance-termination-action=DELETE", "--no-restart-on-failure",
             "--maintenance-policy=TERMINATE", "--no-service-account", "--no-scopes", "--boot-disk-auto-delete"]
TERMINAL = ("GUARD-RELEASED", "IDLE-DELETED", "GONE", "GUARD-REFUSED", "GUARD-DELETE-FAILED", "GUARD-ABORTED")
COST = "about $0.26 typical, about $0.75 at worst"
CAP_CLAUSE = "the $2.90 cap whenever the guard cannot delete it"
B2_RULE = ("Any `CREATED` uses the owner's one-session go, whatever follows. `IDLE-DELETED` (about $0.26 typical, about "
           "$0.75 at worst) is that session, wasted; a VM the guard cannot delete runs to the $2.90 cap whenever the "
           "guard cannot delete it. Log it with step 7's nolanding row, still run step 7's cleanup, and do not run the "
           "script again without a new go recorded in RUN-STATE. The same applies to any guard exit after CREATED.")
CREATED_RE = re.compile(r"^CREATED (\S+) IN=(\S+) GUARD-PID=(\d+) GUARD-LOG=(\S+)$")
GO_RULE = ("After the retry has sent a create, any `STOPPED` that says UNGUARDED or names a VM uses the go, and so "
           "does any stop that prints `MAYBE-GATE`.")

STOCKOUTS = {
    "pool": "ERROR: (gcloud.compute.instances.create) Could not fetch resource:\n"
            " - The zone 'projects/p/zones/@Z@' does not have enough resources available to fulfill the request."
            "  '(resource type:compute)'.\n code: ZONE_RESOURCE_POOL_EXHAUSTED",
    "stockout": "ERROR: (gcloud.compute.instances.create) Could not fetch resource:\n - STOCKOUT in zone @Z@",
    "exhausted": "ERROR: (gcloud.compute.instances.create) RESOURCE_EXHAUSTED: no capacity in @Z@",
    "enough": "ERROR: (gcloud.compute.instances.create) The zone '@Z@' does not have enough resources available",
}
ERRORS = {
    "permission": "ERROR: (gcloud.compute.instances.create) Required 'compute.instances.create' permission",
    "quota": "ERROR: (gcloud.compute.instances.create) Quota 'NVIDIA_L4_GPUS' exceeded.  Limit: 1.0 in region R."
             "\n code: QUOTA_EXCEEDED",
    "quota_and_exhausted": "ERROR: (gcloud.compute.instances.create) Could not fetch resource:\n"
                           " - RESOURCE_EXHAUSTED: QUOTA_EXCEEDED for GPUS_ALL_REGIONS in @Z@",
    "quota_plain": "ERROR: (gcloud.compute.instances.create) RESOURCE_EXHAUSTED: Quota exceeded for quota metric"
                   " 'GPUs (all regions)'",
    "exists": "ERROR: (gcloud.compute.instances.create) The resource 'projects/p/zones/@Z@/instances/gcs-n51' "
              "already exists",
    "network": "ERROR: gcloud crashed (ConnectionError): connection reset by peer",
}

# create plan entries: <message>[+<effect>]; effects: here@N / elsewhere@N / old@N (a gcs-n51 shows up in this zone
# with a fresh stamp, in us-west1-a with a fresh stamp, or in this zone with an old stamp, on the N-th instances list
# call after the create), pending (an insert stays not DONE).
FAKE_GCLOUD = r'''#!/bin/bash
F="$GCS_FAKE_DIR"
printf '%s\n' "$*" >> "$F/calls.log"
zone="" cmd=""
for a in "$@"; do
  case "$a" in --zone=*) zone="${a#--zone=}" ;; --command=*) cmd="${a#--command=}" ;; esac
done
count() { local n; n="$(cat "$F/$1.n" 2> /dev/null || echo 0)"; n=$((n + 1)); echo "$n" > "$F/$1.n"; echo "$n"; }
pick() { local o; o="$(sed -n "${2}p" "$F/$1_plan" 2> /dev/null)"; echo "${o:-$3}"; }
nowts() { date +%Y-%m-%dT%H:%M:%S.000%z | sed -E 's/([0-9][0-9])([0-9][0-9])$/\1:\2/'; }
hang() { echo "$$" >> "$F/hang.pids"; sleep "$(cat "$F/hang_s" 2> /dev/null || echo 30)"; }
# <kind>_hang N: the N-th such call and every later one hangs (the reviewer's probes of 3212e13)
hang_from() { local n; [ -e "$F/$1_hang" ] || return 0; n=$(($(cat "$F/$1_hang") - 1)); echo "$n" > "$F/$1_hang"; [ "$n" -gt 0 ] || hang; }
case "$*" in
  "compute firewall-rules describe "*)
    if [ -e "$F/fw_fail" ]; then echo "ERROR: (gcloud.compute.firewall-rules.describe) Internal error" >&2; exit 1; fi
    hang_from fw
    cat "$F/fw"; exit 0 ;;
  "compute instances list "*)
    hang_from list
    if [ -e "$F/appear_after" ]; then
      left=$(($(cat "$F/appear_after") - 1))
      if [ "$left" -le 0 ]; then mv "$F/appear_line" "$F/instances"; rm -f "$F/appear_after"; else echo "$left" > "$F/appear_after"; fi
    fi
    cat "$F/instances" 2> /dev/null; echo "Listed 0 items." >&2; exit 0 ;;
  "compute operations list "*) hang_from ops; cat "$F/operations" 2> /dev/null; exit 0 ;;
  "compute instances create "*)
    n="$(count create)"
    outcome="$(pick create "$n" stockout)"
    msg="${outcome%%+*}" effect=""
    case "$outcome" in *+*) effect="${outcome#*+}" ;; esac
    case "$effect" in
      here@*) printf 'gcs-n51\t%s\t%s\n' "$zone" "$(nowts)" > "$F/appear_line"; echo "${effect#*@}" > "$F/appear_after" ;;
      elsewhere@*) printf 'gcs-n51\tus-west1-a\t%s\n' "$(nowts)" > "$F/appear_line"; echo "${effect#*@}" > "$F/appear_after" ;;
      old@*) printf 'gcs-n51\t%s\t%s\n' "$zone" "$OLD_TS" > "$F/appear_line"; echo "${effect#*@}" > "$F/appear_after" ;;
      pending) printf 'operation-9\thttps://x/zones/%s/instances/gcs-n51\n' "$zone" > "$F/operations" ;;
    esac
    case "$msg" in
      hang) hang; sed "s/@Z@/$zone/g" "$F/msg_network" >&2; exit 1 ;;
      ok)
        printf 'gcs-n51\t%s\t%s\n' "$zone" "$(cat "$F/ts")" > "$F/instances"
        echo "Created [https://www.googleapis.com/compute/v1/projects/p/zones/$zone/instances/gcs-n51]."
        exit 0 ;;
      *) sed "s/@Z@/$zone/g" "$F/msg_$msg" >&2; exit 1 ;;
    esac ;;
  "compute instances describe "*)
    case "$*" in
      *"natIP)"*)  # the wait for RUNNING with an external IP on the CREATED-AFTER-ERROR path (4th review, minor 5)
        n="$(count boot)"
        pick boot "$n" "$(cat "$F/boot_default" 2> /dev/null || echo RUNNING,203.0.113.7)" | tr ',' '\t'
        exit 0 ;;
      *"disks[0].source.basename()"*)  # the session watch reads the boot disk's name before it keeps it
        if [ ! -e "$F/instances" ]; then
          printf "ERROR: (gcloud.compute.instances.describe) Could not fetch resource:\n - The resource 'projects/p/zones/%s/instances/gcs-n51' was not found\n" "$zone" >&2; exit 1
        fi
        cat "$F/disk_name" 2> /dev/null || echo gcs-n51
        exit 0 ;;
      *"value(status,creationTimestamp)"*)  # the session watch after GUARD-RELEASED
        if [ ! -e "$F/instances" ]; then
          printf "ERROR: (gcloud.compute.instances.describe) Could not fetch resource:\n - The resource 'projects/p/zones/%s/instances/gcs-n51' was not found\n" "$zone" >&2; exit 1
        fi
        printf '%s\t%s\n' "$(cat "$F/status" 2> /dev/null || echo RUNNING)" "$(cat "$F/ts")"
        exit 0 ;;
      *"value(creationTimestamp)"*)  # by default the first read is the one saved at CREATED; ts_now answers later
        n="$(count tsread)"
        case "$(pick tsread "$n" default)" in
          ts) cat "$F/ts" ;;
          hang) hang; cat "$F/ts" ;;
          now) cat "$F/ts_now" ;;
          empty) ;;
          fail) echo "ERROR: (gcloud.compute.instances.describe) Could not fetch resource: - Internal error" >&2; exit 1 ;;
          gone) printf "ERROR: (gcloud.compute.instances.describe) Could not fetch resource:\n - The resource 'projects/p/zones/%s/instances/gcs-n51' was not found\n" "$zone" >&2; exit 1 ;;
          *) if [ "$n" -gt 1 ] && [ -e "$F/ts_now" ]; then cat "$F/ts_now"; else cat "$F/ts"; fi ;;
        esac
        exit 0 ;;
      *"--format=yaml("*)
        if [ -e "$F/launch_fail" ]; then echo "ERROR: (gcloud.compute.instances.describe) Internal error" >&2; exit 1; fi
        action=DELETE secs=14400
        if [ -e "$F/launch_bad" ]; then action=STOP secs=86400; fi
        printf "creationTimestamp: '%s'\n" "$(cat "$F/ts")"
        printf 'machineType: https://www.googleapis.com/compute/v1/projects/p/zones/%s/machineTypes/g2-standard-4\n' "$zone"
        printf "scheduling:\n  automaticRestart: false\n  instanceTerminationAction: %s\n" "$action"
        printf "  maxRunDuration:\n    seconds: '%s'\n  onHostMaintenance: TERMINATE\n  provisioningModel: STANDARD\n" "$secs"
        printf 'status: RUNNING\nzone: https://www.googleapis.com/compute/v1/projects/p/zones/%s\n' "$zone"
        exit 0 ;;
    esac
    echo "fake gcloud: unexpected describe" >&2; exit 99 ;;
  "compute ssh "*)
    if [ "$cmd" = true ]; then  # the one key push at CREATED: never counted as a guard poll
      date +%s >> "$F/keypush.t"
      [ "$(cat "$F/ssh_mode" 2> /dev/null || echo fail)" != fail ] || { echo "ssh: Connection refused" >&2; exit 255; }
      exit 0
    fi
    n="$(count ssh)"
    mode="$(cat "$F/ssh_mode" 2> /dev/null || echo fail)"
    case "$mode" in
      fail) echo "ssh: connect to host 203.0.113.7 port 22: Connection refused" >&2; exit 255 ;;
      marker-after-*)
        if [ "$n" -gt "${mode#marker-after-}" ]; then mkdir -p "$F/vm"; date +%s > "$F/vm/deadline"; fi ;;
    esac
    case "$cmd" in *"$MARKER"*) ;; *) echo "fake gcloud: ssh command does not test the marker: $cmd" >&2; exit 98 ;; esac
    m="$MARKER"; exec bash -c "${cmd//$m/$F/vm/deadline}" ;;
  "compute instances delete "*)
    date +%s >> "$F/delete.t"
    n="$(count delete)"
    case "$(pick delete "$n" ok)" in
      ok) rm -f "$F/instances"; echo "Deleted [gcs-n51]."; exit 0 ;;
      hang) hang; rm -f "$F/instances"; echo "Deleted [gcs-n51]."; exit 0 ;;
      fail) echo "ERROR: (gcloud.compute.instances.delete) Internal error" >&2; exit 1 ;;
      fail-gone) rm -f "$F/instances"; echo "ERROR: (gcloud.compute.instances.delete) Internal error" >&2; exit 1 ;;
    esac ;;
esac
echo "fake gcloud: unexpected call: $*" >&2
exit 99
'''.replace("$MARKER", MARKER).replace("$OLD_TS", OLD_TS)

FAKE_PGREP = r'''#!/bin/bash
printf '%s\n' "$*" >> "$GCS_FAKE_DIR/pgrep.log"
exit "$(cat "$GCS_FAKE_DIR/pgrep_rc" 2> /dev/null || echo 1)"
'''

FAKE_CURL = r'''#!/bin/bash
F="$GCS_FAKE_DIR"
printf '%s\n' "$*" >> "$F/curl.log"
n="$(cat "$F/curl.n" 2> /dev/null || echo 0)"; n=$((n + 1)); echo "$n" > "$F/curl.n"
v="$(sed -n "${n}p" "$F/myip_plan" 2> /dev/null)"
[ -n "$v" ] || v="$(cat "$F/myip")"
[ "$v" != fail ] || { echo "curl: (6) Could not resolve host" >&2; exit 6; }
printf '%s' "$v"
'''

FAKE_CAFFEINATE = r'''#!/bin/bash
printf '%s\n' "$*" >> "$GCS_FAKE_DIR/caffeinate.log"
case "$*" in  # caffeinate_broken breaks the guard's caffeinate, caffeinate_broken_watchdog the watchdog's
  *idle-guard.sh*) [ ! -e "$GCS_FAKE_DIR/caffeinate_broken" ] || { echo "caffeinate: broken" >&2; exit 127; } ;;
  *retry-create.sh*) [ ! -e "$GCS_FAKE_DIR/caffeinate_broken_watchdog" ] || { echo "caffeinate: broken" >&2; exit 127; } ;;
esac
if [ -e "$GCS_FAKE_DIR/caffeinate_delay" ]; then sleep "$(cat "$GCS_FAKE_DIR/caffeinate_delay")"; fi
while [ $# -gt 0 ]; do case "$1" in -*) shift ;; *) break ;; esac; done
exec "$@"
'''

RUN_STATE = f"""# N5.1 run state

## Owner's go for a fallback region (2026-12-08T19:30Z)
- one session.

## Owner's go for a second session ({GO_DATE})
- one more session.
"""


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def fake(tmp_path):
    bindir, state, home, inc = tmp_path / "bin", tmp_path / "state", tmp_path / "home", tmp_path / "in"
    for d in (bindir, state, home, inc):
        d.mkdir()
    _exe(bindir / "gcloud", FAKE_GCLOUD)
    _exe(bindir / "pgrep", FAKE_PGREP)
    _exe(bindir / "caffeinate", FAKE_CAFFEINATE)
    _exe(bindir / "curl", FAKE_CURL)
    (state / "ts").write_text(TS + "\n")
    (state / "fw").write_text(f"{MY_IP}/32\n")  # the firewall rule allows this laptop's IPv4 (m6)
    (state / "myip").write_text(MY_IP)
    for name, msg in {**STOCKOUTS, **ERRORS}.items():
        (state / f"msg_{name}").write_text(msg + "\n")
    run_state = tmp_path / "RUN-STATE.md"
    run_state.write_text(RUN_STATE)
    env = {"PATH": f"{bindir}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(home), "GCS_FAKE_DIR": str(state),
           "TMPDIR": str(tmp_path), "GCS_MINUTE_S": "0", "GCS_GUARD_POLL_S": "0", "GCS_SSH_TIMEOUT_S": "10",
           "GCS_RETRY_PAUSE_S": "0", "GCS_DELETE_PAUSE_S": "0", "GCS_RUN_STATE": str(run_state),
           "GCS_DESCRIBE_TIMEOUT_S": "10", "GCS_DELETE_TIMEOUT_S": "10", "GCS_TEST_HOOKS": "1",
           "GCS_WATCHDOG_POLL_S": "0.2", "GCS_WATCH_POLL_S": "1", "GCS_DESCRIBE_FOR_S": "2",
           "GCS_CAP_S": "100000000"}  # the session watch's 4 h cap, far off unless a test sets it (4th review)
    f = {"state": state, "home": home, "in": inc, "env": env, "bin": bindir, "run_state": run_state, "pids": []}
    yield f
    hang_pids = state / "hang.pids"
    extra = [int(x) for x in hang_pids.read_text().split()] if hang_pids.exists() else []
    for pid in f["pids"] + extra:  # never leave a guard or a hung fake behind a failed test
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    for pid in our_script_pids(f):  # watchdogs, guards and session watches this test started
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def our_script_pids(f) -> list[int]:
    """Pids named in this test's logs and session file that still run one of the two scripts (never another process)."""
    text = ""
    for p in [f["home"] / "gcs-n51-retry.log", f["home"] / "gcs-n51-session.env", *f["home"].glob("gcs-n51-*.log")]:
        if p.exists():
            text += p.read_text()
    found = []
    for pid in {int(x) for x in re.findall(r"(?:\bpid=|_PID=|PID=)(\d+)", text)}:
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True,
                             check=False).stdout
        if "idle-guard.sh" in cmd or "retry-create.sh" in cmd:
            found.append(pid)
    return found


def plan(fake, *outcomes: str, kind: str = "create") -> None:
    (fake["state"] / f"{kind}_plan").write_text("".join(o + "\n" for o in outcomes))


def run(fake, *args: str, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    argv = ["bash", str(SCRIPT), "--in", str(fake["in"]), *args]
    r = subprocess.run(argv, cwd=ROOT, env={**fake["env"], **(env or {})}, capture_output=True, text=True,
                       check=False, timeout=timeout)
    for ln in r.stdout.splitlines():
        m = CREATED_RE.match(ln)
        if m:
            fake["pids"].append(int(m.group(3)))
    return r


def start(fake, *args: str, env: dict | None = None) -> subprocess.Popen:
    """The retry as its own process group (as a background task is), so a test can signal it mid-create."""
    argv = ["bash", str(SCRIPT), "--in", str(fake["in"]), *args]
    return subprocess.Popen(argv, cwd=ROOT, env={**fake["env"], **(env or {})}, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)


def finish(fake, p: subprocess.Popen, timeout: float = 60) -> subprocess.CompletedProcess:
    out, err = p.communicate(timeout=timeout)
    r = subprocess.CompletedProcess(p.args, p.returncode, out, err)
    for ln in out.splitlines():
        m = CREATED_RE.match(ln)
        if m:
            fake["pids"].append(int(m.group(3)))
    return r


def wait_for(cond, timeout: float = 15) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def gate(fake) -> str:
    g = fake["home"] / ".gcs-n51-created"
    return g.read_text() if g.exists() else ""


def created(r: subprocess.CompletedProcess) -> re.Match:
    found = [CREATED_RE.match(ln) for ln in r.stdout.splitlines() if CREATED_RE.match(ln)]
    assert len(found) == 1, r.stdout + r.stderr
    return found[0]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_guard(r: subprocess.CompletedProcess, timeout: float = 60) -> list[str]:
    """Wait as the orchestrator's watcher does: a terminal token in the guard log, or the guard process gone."""
    m = created(r)
    pid, log = int(m.group(3)), Path(m.group(4))
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        text = log.read_text() if log.exists() else ""
        if any(ln.split(" ")[0] in TERMINAL for ln in text.splitlines()) or not alive(pid):
            break
        time.sleep(0.05)
    else:
        raise AssertionError("the guard did not end in time")
    for _ in range(100):  # let the EXIT trap finish
        if not alive(pid):
            break
        time.sleep(0.05)
    return log.read_text().splitlines()


def tokens(guard_lines: list[str]) -> list[str]:
    return [ln for ln in guard_lines if ln.split(" ")[0] in TERMINAL]


def calls(fake) -> list[str]:
    log = fake["state"] / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def creates(fake) -> list[str]:
    return [c for c in calls(fake) if c.startswith("compute instances create ")]


def created_zones(fake) -> list[str]:
    return [re.search(r"--zone=(\S+)", c).group(1) for c in creates(fake)]


def deletes(fake) -> list[str]:
    return [c for c in calls(fake) if c.startswith("compute instances delete ")]


def ssh_calls(fake) -> list[str]:
    return [c for c in calls(fake) if c.startswith("compute ssh ")]


def guard_sshs(fake) -> list[str]:
    """The guard's marker polls (not the one key push at CREATED)."""
    return [c for c in ssh_calls(fake) if MARKER in c]


def guard_starts(fake) -> list[str]:
    """The caffeinate lines that started an idle guard (not the watchdog or the session watch)."""
    log = fake["state"] / "caffeinate.log"
    lines_ = log.read_text().splitlines() if log.exists() else []
    return [ln for ln in lines_ if ln.startswith(f"-is bash {GUARD} --zone ")]


def ts_reads(fake) -> list[str]:
    return [c for c in calls(fake) if c.startswith("compute instances describe ") and "value(creationTimestamp)" in c]


def lines(r: subprocess.CompletedProcess) -> list[str]:
    return r.stdout.splitlines()


def retry_log(fake) -> str:
    log = fake["home"] / "gcs-n51-retry.log"
    return log.read_text() if log.exists() else ""


def guard_exit(fake) -> int:
    codes = re.findall(r"GUARD-EXIT code=(\d+)", retry_log(fake))
    assert len(codes) == 1, retry_log(fake)
    return int(codes[0])


def readme_section(title: str) -> str:
    readme = (RB / "README.md").read_text()
    start = readme.index(f"## {title}")
    end = readme.find("\n## ", start + 5)
    return readme[start:] if end < 0 else readme[start:end]


def readme_create_command() -> str:
    launch = readme_section("Launch")
    cmd = re.search(r"gcloud compute instances create .*?(?=\n\S|\n```)", launch, re.DOTALL).group(0)
    return " ".join(cmd.replace("\\\n", " ").split())


def subnet_for(zone: str) -> str:
    region = zone.rsplit("-", 1)[0]
    return "gcs-n51-subnet" if region == "us-central1" else f"gcs-n51-subnet-{region}"


def stamp_epoch(stamp: str) -> int:
    return calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))


RETRY_SECTION = "Retry for capacity (laptop, unattended)"

# ---- the scripts themselves -------------------------------------------------------------------------------------


@pytest.mark.parametrize("script", [SCRIPT, GUARD], ids=["retry", "guard"])
def test_the_scripts_parse_run_in_strict_mode_and_never_trace(script):
    assert subprocess.run(["bash", "-n", str(script)], capture_output=True, check=False).returncode == 0
    live = [ln.strip() for ln in script.read_text().splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert live[0] == "set -euo pipefail"
    assert not re.search(r"set -[a-z]*x|set -o xtrace|bash -x", "\n".join(live))


@pytest.mark.parametrize("script", [SCRIPT, GUARD], ids=["retry", "guard"])
def test_the_scripts_avoid_zsh_only_and_bash4_syntax(script):
    text = "\n".join(ln for ln in script.read_text().splitlines() if not ln.lstrip().startswith("#"))
    assert not re.search(r"\$[A-Za-z_][A-Za-z_0-9]*:[a-z]", text)  # zsh `$VAR:h` modifiers
    assert not re.search(r"\$\{[A-Za-z_]+(,,|\^\^)", text)  # bash 4 case changes
    for bash4 in ("declare -A", "mapfile", "readarray", "&>>", "|&", "coproc"):
        assert bash4 not in text, bash4


@pytest.mark.parametrize("script", [SCRIPT, GUARD], ids=["retry", "guard"])
def test_shellcheck_is_clean_on_the_scripts_when_installed(script):
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck not installed")
    r = subprocess.run(["shellcheck", "-s", "bash", str(script)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr


def test_usage_is_printed_and_bad_arguments_are_refused(fake):
    r = subprocess.run(["bash", str(SCRIPT), "--help"], env=fake["env"], capture_output=True, text=True, check=False)
    assert r.returncode == 2
    assert r.stderr.splitlines()[0] == ("usage: bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] "
                                        "[--guard MIN] [--new-go YYYY-MM-DDTHH:MMZ]")
    for args in ([], ["--in", str(fake["in"]), "--every", "0"], ["--in", str(fake["in"]), "--guard", "x"],
                 ["--in", str(fake["in"]), "--hours", "-1"], ["--in", str(fake["in"] / "missing")],
                 ["--in", str(fake["in"]), "--bogus"], ["--in", str(fake["in"]), "--new-go", "2026-12-9"],
                 ["--in", str(fake["in"]), "--new-go", "tomorrow"], ["--in", str(fake["in"]), "--new-go", "2026-12-10"],
                 ["--in", str(fake["in"]), "--new-go", "2026-12-10T09:00"]):
        r = subprocess.run(["bash", str(SCRIPT), *args], env=fake["env"], capture_output=True, text=True, check=False)
        assert r.returncode == 2, args
    assert calls(fake) == []


def test_a_folder_that_is_not_empty_is_refused_so_a_launch_record_is_never_overwritten(fake):
    (fake["in"] / "launch-check.yaml").write_text("creationTimestamp: 'old'\n")
    r = run(fake)
    assert r.returncode == 2 and "not empty" in r.stderr
    assert calls(fake) == []


def test_the_suite_is_hermetic_every_tool_that_reaches_out_is_a_fake(fake):
    for tool in ("gcloud", "pgrep", "caffeinate", "curl"):
        found = shutil.which(tool, path=fake["env"]["PATH"])
        assert found and Path(found).parent == fake["bin"], tool
    assert os.environ.get("GCS_FAKE_DIR") is None


# ---- the retry ------------------------------------------------------------------------------------------------

def test_one_round_tries_the_11_d27_zones_in_order_each_with_its_regions_subnet(fake):
    r = run(fake)  # every create is a stockout; GCS_MINUTE_S=0 leaves room for one round
    assert r.returncode == 6, r.stdout + r.stderr
    assert created_zones(fake) == D27_ZONES
    for c in creates(fake):
        zone = re.search(r"--zone=(\S+)", c).group(1)
        assert re.search(r"--subnet=(\S+)", c).group(1) == subnet_for(zone), c
    assert subnet_for("us-central1-b") == "gcs-n51-subnet" and subnet_for("us-east4-c") == "gcs-n51-subnet-us-east4"
    assert "NO-CAPACITY" in lines(r)
    assert not (fake["home"] / "gcs-n51-session.env").exists() and list(fake["in"].iterdir()) == []
    assert not (fake["home"] / ".gcs-n51-created").exists()


def test_every_create_call_is_the_readme_command_with_every_cost_guard_flag(fake):
    run(fake)
    readme_cmd = readme_create_command()
    assert len(creates(fake)) == 11
    for c in creates(fake):
        zone = re.search(r"--zone=(\S+)", c).group(1)
        want = (readme_cmd.replace("$VM", "gcs-n51").replace("$ZONE", zone).replace("$SUBNET", subnet_for(zone)))
        assert "gcloud " + c == want
        for flag in CAP_FLAGS:
            assert flag in c.split(), (flag, c)


@pytest.mark.parametrize("kind", sorted(STOCKOUTS))
def test_a_stockout_or_resource_exhausted_error_moves_on_to_the_next_zone(kind, fake):
    plan(fake, kind, kind, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    assert created_zones(fake) == D27_ZONES[:3]
    assert created(r).group(1) == "us-central1-c"
    assert tokens(wait_guard(r)) == ["GUARD-RELEASED us-central1-c"]


def test_a_round_that_finds_nothing_waits_and_starts_again_at_the_first_zone(fake):
    plan(fake, *(["pool"] * 11), "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    t0 = time.monotonic()
    r = run(fake, "--every", "1", env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert created_zones(fake) == D27_ZONES + ["us-central1-a"]
    assert time.monotonic() - t0 >= 1  # the round interval was waited
    assert created(r).group(1) == "us-central1-a"
    wait_guard(r)


def test_it_stops_before_any_create_when_a_gcs_n51_vm_exists(fake):
    (fake["state"] / "instances").write_text(f"gcs-n51\tus-east1-b\t{OLD_TS}\n")
    r = run(fake)
    assert r.returncode == 3 and "gcs-n51" in r.stderr and "exists" in r.stderr
    assert creates(fake) == [] and deletes(fake) == []


def test_it_stops_before_any_create_when_an_insert_operation_is_not_done(fake):
    (fake["state"] / "operations").write_text("operation-123\thttps://x/zones/us-central1-a/instances/gcs-n51\n")
    r = run(fake)
    assert r.returncode == 3 and "insert" in r.stderr
    assert creates(fake) == []


def test_each_create_is_preceded_by_all_three_checks(fake):
    run(fake)
    seq = [c.split(" --")[0] for c in calls(fake)]
    for i, c in enumerate(seq):
        if c.startswith("compute instances create"):
            assert seq[i - 2:i] == ["compute instances list", "compute operations list"], seq[i - 2:i]
    listing = next(c for c in calls(fake) if c.startswith("compute instances list "))
    assert "--filter=name=gcs-n51" in listing.split()
    ops = next(c for c in calls(fake) if c.startswith("compute operations list "))
    assert "--filter=operationType=insert AND status!=DONE" in ops
    pgreps = (fake["state"] / "pgrep.log").read_text().splitlines()
    assert len(pgreps) == len(creates(fake)) == 11
    assert set(pgreps) == {"-f compute instances [c]reate"}  # the pattern never matches its own command line


def test_a_running_create_seen_by_pgrep_stops_the_retry_with_exit_3(fake):
    (fake["state"] / "pgrep_rc").write_text("0")
    r = run(fake)
    assert r.returncode == 3, r.stdout + r.stderr
    assert "compute instances [c]reate" in r.stderr and creates(fake) == []
    assert gate(fake) == ""  # nothing was sent: the go is not touched


@pytest.mark.parametrize("rc", ["2", "3"])
def test_a_pgrep_that_fails_stops_the_retry_with_exit_1(rc, fake):
    (fake["state"] / "pgrep_rc").write_text(rc)
    r = run(fake)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "pgrep" in r.stderr and creates(fake) == []


def test_a_vm_that_appears_mid_round_stops_the_next_create(fake):
    # another actor's create lands between two of ours: the next check must see it
    plan(fake, "pool")
    fake_bin = fake["bin"] / "gcloud"
    _exe(fake_bin, fake_bin.read_text().replace(
        'sed "s/@Z@/$zone/g" "$F/msg_$msg" >&2; exit 1',
        f'printf "gcs-n51\\tus-west1-a\\t{OLD_TS}\\n" > "$F/instances"; sed "s/@Z@/$zone/g" "$F/msg_$msg" >&2; exit 1'))
    r = run(fake)
    assert r.returncode == 3
    assert created_zones(fake) == ["us-central1-a"] and deletes(fake) == []
    assert "CREATED=MAYBE\n" in gate(fake) and "MAYBE-GATE " in r.stdout  # a VM is named after a create was sent


@pytest.mark.parametrize("kind", sorted(ERRORS))
def test_any_other_create_error_stops_the_retry(kind, fake):
    plan(fake, kind)
    r = run(fake)
    assert r.returncode == 1, r.stdout + r.stderr
    assert created_zones(fake) == ["us-central1-a"]
    assert "STOPPED" in r.stderr and deletes(fake) == []
    assert not any(CREATED_RE.match(ln) for ln in lines(r))
    assert "CREATED=MAYBE\nGO=" in gate(fake) and any(ln.startswith("MAYBE-GATE us-central1-a") for ln in lines(r))
    after = calls(fake)[calls(fake).index(creates(fake)[0]) + 1:]
    assert any(c.startswith("compute instances list ") for c in after)  # it looked for a VM the error hid


def test_a_vm_that_lands_after_a_create_error_is_taken_as_created_and_guarded(fake):
    plan(fake, "network+here@3")
    (fake["state"] / "ssh_mode").write_text("vm")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1", "GCS_RETRY_PAUSE_S": "0.2"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "CREATED-AFTER-ERROR us-central1-a" in lines(r) and "CREATED-AFTER-ERROR zone=us-central1-a" in retry_log(fake)
    assert created(r).group(1) == "us-central1-a"
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-central1-a"]


def test_a_vm_in_another_zone_after_a_create_error_is_not_taken_and_the_retry_stops(fake):
    plan(fake, "network+elsewhere@1")
    r = run(fake)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "UNGUARDED" in r.stderr and not any(CREATED_RE.match(ln) for ln in lines(r))
    assert deletes(fake) == [] and guard_starts(fake) == []
    assert "CREATED=MAYBE\n" in gate(fake)


def test_an_old_vm_in_the_zone_after_a_create_error_is_not_taken(fake):
    plan(fake, "network+old@1")
    r = run(fake)
    assert r.returncode == 1 and not any(CREATED_RE.match(ln) for ln in lines(r))
    assert guard_starts(fake) == []


def test_after_a_create_error_it_polls_for_two_minutes_while_an_insert_is_pending(fake):
    plan(fake, "network+pending")
    t0 = time.monotonic()
    r = run(fake, env={"GCS_MINUTE_S": "2", "GCS_RETRY_PAUSE_S": "0.2"})
    took = time.monotonic() - t0
    assert r.returncode == 1, r.stdout + r.stderr
    assert took >= 4  # 2 min, scaled: the window ends past its last whole second, never short of it (m1)
    assert "insert" in r.stderr and "UNGUARDED" in r.stderr
    after = calls(fake)[calls(fake).index(creates(fake)[0]) + 1:]
    assert len([c for c in after if c.startswith("compute instances list ")]) >= 2  # it kept polling
    assert any(c.startswith("compute operations list ") for c in after)


def test_before_no_capacity_it_checks_the_instances_once_more(fake):
    plan(fake, *(["pool"] * 10), "pool+here@1")  # the last zone's stockout hid a VM that landed
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "NO-CAPACITY" not in lines(r) and "CREATED-AFTER-ERROR us-west1-c" in lines(r)
    assert created(r).group(1) == "us-west1-c"
    wait_guard(r)


def test_a_second_copy_never_runs_while_the_first_holds_the_lock(fake):
    (fake["home"] / ".gcs-n51-retry.lock").mkdir()
    r = run(fake)
    assert r.returncode == 3 and "lock" in r.stderr
    assert calls(fake) == []
    assert (fake["home"] / ".gcs-n51-retry.lock").is_dir()  # not ours: left alone


def test_the_lock_is_released_on_exit_so_a_rerun_is_safe(fake):
    assert run(fake).returncode == 6
    assert not (fake["home"] / ".gcs-n51-retry.lock").exists()
    assert run(fake).returncode == 6 and len(creates(fake)) == 22


# ---- CREATED: the hand-off --------------------------------------------------------------------------------------

def test_created_starts_the_guard_detached_under_caffeinate_and_exits_0_at_once(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")  # ssh works, no marker: the guard would run its whole 30 min
    t0 = time.monotonic()
    r = run(fake, "--guard", "30", env={"GCS_MINUTE_S": "1", "GCS_GUARD_POLL_S": "1"})
    assert time.monotonic() - t0 < 15  # it did not wait for the guard
    assert r.returncode == 0, r.stdout + r.stderr
    m = created(r)
    assert lines(r)[-1] == m.group(0)
    assert m.group(1) == "us-central1-a" and m.group(2) == str(fake["in"])
    pid, log = int(m.group(3)), Path(m.group(4))
    assert alive(pid), "the guard must outlive the retry"
    assert log.parent == fake["home"] and log.name.startswith("gcs-n51-guard-") and log.suffix == ".log"
    caf = guard_starts(fake)
    assert len(caf) == 1
    joined = caf[0]
    assert "--zone us-central1-a" in joined and "--vm gcs-n51" in joined and f"--created {TS}" in joined
    assert "--guard 30" in joined and "--key-exp " in joined
    assert "GUARD-START" in log.read_text()
    os.kill(pid, signal.SIGTERM)
    assert tokens(wait_guard(r)) == [
        "GUARD-ABORTED zone=us-central1-a: VM is UNGUARDED, delete it by hand (README Step 7)"]


def test_a_guard_that_does_not_start_is_reported_as_unguarded(fake):
    plan(fake, "ok")
    (fake["state"] / "caffeinate_broken").write_text("")
    r = run(fake, env={"GCS_GUARD_START_S": "1"})
    assert r.returncode == 1, r.stdout + r.stderr
    assert any(ln.startswith("CREATED-UNGUARDED us-central1-a: ") for ln in lines(r))
    assert not any(CREATED_RE.match(ln) for ln in lines(r))
    assert "Step 7" in r.stdout + r.stderr


def test_a_watchdog_that_does_not_start_stops_the_retry_before_any_create(fake):
    (fake["state"] / "caffeinate_broken_watchdog").write_text("")
    r = run(fake, env={"GCS_GUARD_START_S": "1"})
    assert r.returncode == 3, r.stdout + r.stderr
    assert "watchdog" in r.stderr and creates(fake) == [] and gate(fake) == ""
    assert not (fake["home"] / ".gcs-n51-retry.lock").exists()


def test_on_success_the_session_file_and_the_launch_check_are_written(fake):
    plan(fake, "pool", "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    old = fake["home"] / "gcs-n51-session.env"
    old.write_text("ZONE=us-east1-d\nVM=gcs-n51\nREGION=us-east1\nSUBNET=gcs-n51-subnet-us-east1\n")  # stale
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    assert created(r).group(1) == "us-central1-b"
    session = old.read_text()
    key_exp = re.search(r"^KEY_EXP=(\S+)$", session, re.MULTILINE).group(1)
    m = created(r)
    want = ("ZONE=us-central1-b\nVM=gcs-n51\nREGION=us-central1\nSUBNET=gcs-n51-subnet\n"
            f"KEY_EXP={key_exp}\nIN={fake['in']}\n")
    assert session.startswith(want), session
    rest = sorted(session[len(want):].splitlines())  # the retry's two lines, and the guard's two after GUARD-RELEASED
    assert rest[:2] == [f"GUARD_LOG={m.group(4)}", f"GUARD_PID={m.group(3)}"], rest
    assert [ln.split("=")[0] for ln in rest[2:]] in ([], ["WATCH_LOG", "WATCH_PID"]), rest
    out = subprocess.run(["bash", "-c", '. ~/gcs-n51-session.env; echo "$ZONE $VM $REGION $SUBNET $KEY_EXP $IN"'],
                         env={"PATH": "/usr/bin:/bin", "HOME": str(fake["home"])}, capture_output=True, text=True,
                         check=True).stdout
    assert out == f"us-central1-b gcs-n51 us-central1 gcs-n51-subnet {key_exp} {fake['in']}\n"  # m5: IN too
    assert [p.name for p in fake["in"].iterdir()] == ["launch-check.yaml"]
    yaml = (fake["in"] / "launch-check.yaml").read_text()
    assert f"creationTimestamp: '{TS}'" in yaml and "instanceTerminationAction: DELETE" in yaml
    describe = next(c for c in calls(fake) if c.startswith("compute instances describe ") and "yaml(" in c)
    readme_fmt = re.search(r'--format="(yaml\([^"]+\))"', readme_section("Launch")).group(1)
    assert f"--format={readme_fmt}" in describe and "--zone=us-central1-b" in describe
    assert "LAUNCH-CHECK-OK" in lines(r) and "LAUNCH-CHECK-WRONG" not in r.stdout
    wait_guard(r)


def test_a_launch_check_without_the_delete_cap_prints_launch_check_wrong(fake):
    plan(fake, "ok")
    (fake["state"] / "launch_bad").write_text("")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "LAUNCH-CHECK-WRONG" in r.stdout and "LAUNCH-CHECK-OK" not in r.stdout
    assert "LAUNCH-CHECK-WRONG" in retry_log(fake)
    wait_guard(r)


def test_a_fallback_region_success_names_that_regions_subnet(fake):
    plan(fake, *(["pool"] * 4), "ok")  # us-central1 a/b/c and us-east4-a out; us-east4-c works
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert created(r).group(1) == "us-east4-c"
    session = (fake["home"] / "gcs-n51-session.env").read_text()
    assert session.startswith("ZONE=us-east4-c\nVM=gcs-n51\nREGION=us-east4\nSUBNET=gcs-n51-subnet-us-east4\n")
    wait_guard(r)


def test_the_creation_timestamp_read_is_retried_up_to_5_times(fake):
    plan(fake, "ok")
    plan(fake, "fail", "empty", "fail", "fail", "ts", kind="tsread")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake, env={"GCS_RETRY_PAUSE_S": "0.1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(ts_reads(fake)) >= 5
    assert f"--created {TS}" in (fake["state"] / "caffeinate.log").read_text()
    assert f"CREATED={TS}" in (fake["home"] / ".gcs-n51-created").read_text()
    wait_guard(r)


def test_an_unreadable_creation_timestamp_after_5_tries_is_taken_from_the_launch_record(fake):
    # m2: the guard must never get --created '' behind a normal CREATED (it would refuse and the VM run to the cap)
    plan(fake, "ok")
    plan(fake, *(["fail"] * 5), kind="tsread")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "creationTimestamp" in r.stderr and "launch-check.yaml" in r.stderr
    assert f"--created {TS} " in (fake["state"] / "caffeinate.log").read_text()
    assert f"CREATED={TS}\n" in gate(fake)
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-central1-a"]
    assert len(deletes(fake)) == 1


def test_the_ssh_key_expiry_is_computed_once_and_passed_to_every_guard_ssh(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    before = time.time()
    r = run(fake, "--guard", "2", env={"GCS_MINUTE_S": "1", "GCS_GUARD_POLL_S": "0.5"})
    wait_guard(r)
    key_exp = re.search(r"^KEY_EXP=(\S+)$", (fake["home"] / "gcs-n51-session.env").read_text(), re.MULTILINE).group(1)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", key_exp)
    assert abs(stamp_epoch(key_exp) - (before + 8 * 3600)) < 120  # 8 h from CREATED
    sshs = ssh_calls(fake)
    assert len(sshs) >= 2
    for c in sshs:
        assert f"--ssh-key-expiration={key_exp}" in c.split(), c
        assert "--ssh-key-expire-after" not in c
    assert 'KEY_EXP="$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ)"' in SCRIPT.read_text()


# ---- one session per go (B2) ------------------------------------------------------------------------------------

def test_created_writes_the_one_session_file_with_zone_stamp_and_go_date(fake):
    plan(fake, "pool", "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    text = (fake["home"] / ".gcs-n51-created").read_text()
    assert "ZONE=us-central1-b\n" in text and f"CREATED={TS}\n" in text and f"GO={GO_DATE}\n" in text
    wait_guard(r)


def test_it_refuses_to_start_while_the_one_session_file_exists(fake):
    (fake["home"] / ".gcs-n51-created").write_text(f"ZONE=us-central1-b\nCREATED={TS}\nGO={GO_DATE}\n")
    r = run(fake)
    assert r.returncode == 3, r.stdout + r.stderr
    assert ".gcs-n51-created" in r.stderr and "--new-go" in r.stderr
    assert calls(fake) == []


def test_new_go_needs_an_owners_go_heading_in_run_state_with_that_stamp(fake):
    (fake["home"] / ".gcs-n51-created").write_text(f"ZONE=us-central1-b\nCREATED={TS}\nGO={GO_DATE}\n")
    r = run(fake, "--new-go", "2026-12-10T09:00Z")
    assert r.returncode == 3, r.stdout + r.stderr
    assert "RUN-STATE" in r.stderr and calls(fake) == []
    with fake["run_state"].open("a") as fh:  # a stamp in the text but not in an "Owner's go" heading
        fh.write("\n## Notes (2026-12-10T09:00Z)\n- Owner's go 2026-12-10T09:00Z is not a heading here.\n")
    assert run(fake, "--new-go", "2026-12-10T09:00Z").returncode == 3 and calls(fake) == []


def test_new_go_must_be_newer_than_the_go_in_the_file(fake):
    (fake["home"] / ".gcs-n51-created").write_text(f"ZONE=us-central1-b\nCREATED={TS}\nGO={GO_DATE}\n")
    r = run(fake, "--new-go", GO_DATE)  # the heading exists, but it is the go already used
    assert r.returncode == 3, r.stdout + r.stderr
    assert "newer" in r.stderr and calls(fake) == []
    r = run(fake, "--new-go", "2026-12-08T19:30Z")
    assert r.returncode == 3 and calls(fake) == []


def test_a_newer_recorded_go_lets_it_run_and_is_written_at_the_next_created(fake):
    (fake["home"] / ".gcs-n51-created").write_text(f"ZONE=us-central1-b\nCREATED={TS}\nGO={GO_DATE}\n")
    with fake["run_state"].open("a") as fh:
        fh.write("\n## Owner's go for a third session (2026-12-10T09:00Z)\n- one more.\n")
    r = run(fake, "--new-go", "2026-12-10T09:00Z")
    assert r.returncode == 6, r.stdout + r.stderr  # it ran; every zone was out
    assert len(creates(fake)) == 11
    plan(fake, "ok")
    (fake["state"] / "create.n").unlink()
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake, "--new-go", "2026-12-10T09:00Z")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "GO=2026-12-10T09:00Z\n" in (fake["home"] / ".gcs-n51-created").read_text()
    wait_guard(r)
    (fake["in"] / "launch-check.yaml").unlink()
    r = run(fake, "--new-go", "2026-12-10T09:00Z")
    assert r.returncode == 3 and "not newer" in r.stderr  # that go is used now too


def test_it_refuses_to_start_without_any_owners_go_heading(fake):
    fake["run_state"].write_text("# N5.1 run state\n\n## History\n- nothing approved.\n")
    r = run(fake)
    assert r.returncode == 3 and "Owner's go" in r.stderr and calls(fake) == []


# ---- the idle guard -------------------------------------------------------------------------------------------

def test_guard_deletes_the_vm_when_the_marker_is_not_there_after_g_minutes(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")  # ssh works; step 0 never ran
    r = run(fake, "--guard", "4", env={"GCS_MINUTE_S": "1", "GCS_GUARD_POLL_S": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-central1-a"]
    assert deletes(fake) == ["compute instances delete gcs-n51 --zone=us-central1-a --delete-disks=all --quiet"]
    log = retry_log(fake)
    start = re.search(r"^(\S+) GUARD-START ", log, re.MULTILINE).group(1)
    deleted_at = int((fake["state"] / "delete.t").read_text().split()[0])
    assert deleted_at - stamp_epoch(start) >= 4 * 1  # the whole G x GCS_MINUTE_S was waited
    assert "IDLE-DELETED" in log and "us-central1-a" in log and TS in log and "marker" in log
    assert guard_exit(fake) == 4
    after = calls(fake)[calls(fake).index(deletes(fake)[0]) + 1:]
    assert any(c.startswith("compute instances list ") for c in after)  # the delete was confirmed


def test_guard_deletes_the_vm_when_ssh_fails_throughout(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, "--guard", "2", env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-central1-a"]
    assert len(ssh_calls(fake)) >= 2  # it kept trying
    assert len(deletes(fake)) == 1 and "ssh" in retry_log(fake)


def test_guard_deletes_the_vm_when_ssh_hangs(fake):
    plan(fake, "ok")
    fake_bin = fake["bin"] / "gcloud"
    _exe(fake_bin, fake_bin.read_text().replace('n="$(count ssh)"', 'n="$(count ssh)"; sleep 30'))
    t0 = time.monotonic()
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1", "GCS_SSH_TIMEOUT_S": "2"})
    assert tokens(wait_guard(r, timeout=30)) == ["IDLE-DELETED us-central1-a"]
    assert time.monotonic() - t0 < 20  # a hung ssh is cut off; the guard is not held past G by it


def test_guard_in_a_fallback_zone_deletes_in_that_zone(fake):
    plan(fake, *(["pool"] * 4), "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert created(r).group(1) == "us-east4-c"
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-east4-c"]
    assert deletes(fake) == ["compute instances delete gcs-n51 --zone=us-east4-c --delete-disks=all --quiet"]
    assert all("--zone=us-east4-c" in c for c in ssh_calls(fake))


def test_guard_releases_when_the_marker_appears(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-2")  # step 0 runs while the guard watches
    r = run(fake, "--guard", "30", env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert tokens(wait_guard(r)) == ["GUARD-RELEASED us-central1-a"]
    assert int((fake["state"] / "ssh.n").read_text()) == 3
    assert deletes(fake) == [] and guard_exit(fake) == 0
    ssh = guard_sshs(fake)[0]
    assert "--quiet" in ssh.split() and "--zone=us-central1-a" in ssh and f"test -f {MARKER}" in ssh


def test_guard_refuses_to_delete_a_vm_with_a_different_creation_timestamp(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("fail")
    (fake["state"] / "ts_now").write_text("2026-12-09T06:00:00.000-08:00\n")  # another gcs-n51 took the name
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["GUARD-REFUSED us-central1-a"]
    assert deletes(fake) == [] and guard_exit(fake) == 5
    assert "GUARD-REFUSED" in retry_log(fake)


def test_guard_retries_the_describe_for_its_whole_window_then_refuses(fake):
    # minor (review of 3212e13): describes retry for up to 5 min (GCS_DESCRIBE_FOR_S) on transport errors, then
    # fail closed: nothing is deleted
    plan(fake, "ok")
    plan(fake, "ts", *(["fail"] * 200), kind="tsread")
    (fake["state"] / "ssh_mode").write_text("fail")
    t0 = time.monotonic()
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1", "GCS_DESCRIBE_FOR_S": "5", "GCS_RETRY_PAUSE_S": "0.1"})
    log = tokens(wait_guard(r, timeout=90))
    assert log == ["GUARD-REFUSED us-central1-a"]
    assert time.monotonic() - t0 >= 1 + 5  # the window, then the whole 5 s of describes
    assert len(ts_reads(fake)) >= 1 + 6 and deletes(fake) == []  # more than the old 5 tries
    assert 'DESCRIBE_FOR_S="${GCS_DESCRIBE_FOR_S:-300}"' in GUARD.read_text()


def test_guard_describe_that_fails_then_works_still_deletes(fake):
    plan(fake, "ok")
    plan(fake, "ts", "fail", "fail", "ts", kind="tsread")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-central1-a"]
    assert len(ts_reads(fake)) == 4 and len(deletes(fake)) == 1


def test_guard_reports_gone_when_the_vm_was_not_found(fake):
    plan(fake, "ok")
    plan(fake, "ts", "gone", kind="tsread")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["GONE us-central1-a"]
    assert deletes(fake) == [] and guard_exit(fake) == 4
    assert "GONE zone=us-central1-a" in retry_log(fake)


def test_guard_retries_a_failed_delete_and_confirms_it(fake):
    plan(fake, "ok")
    plan(fake, "fail", "ok", kind="delete")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1", "GCS_DELETE_PAUSE_S": "0.5"})
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-central1-a"]
    assert len(deletes(fake)) == 2
    t = [int(x) for x in (fake["state"] / "delete.t").read_text().split()]
    assert t[1] >= t[0]


def test_a_delete_that_errors_but_removed_the_vm_counts_as_deleted(fake):
    plan(fake, "ok")
    plan(fake, "fail-gone", kind="delete")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-central1-a"]
    assert len(deletes(fake)) == 1


def test_guard_reports_delete_failed_after_5_tries(fake):
    plan(fake, "ok")
    plan(fake, *(["fail"] * 6), kind="delete")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["GUARD-DELETE-FAILED us-central1-a"]
    assert len(deletes(fake)) == 5 and guard_exit(fake) == 1
    assert "GUARD-DELETE-FAILED zone=us-central1-a" in retry_log(fake)


def test_guard_logs_aborted_when_it_is_stopped_by_a_signal(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    r = run(fake, "--guard", "30", env={"GCS_MINUTE_S": "1", "GCS_GUARD_POLL_S": "5"})
    pid = int(created(r).group(3))
    time.sleep(1)
    os.kill(pid, signal.SIGTERM)
    t0 = time.monotonic()
    got = tokens(wait_guard(r, timeout=15))
    assert time.monotonic() - t0 < 5  # the TERM is handled during the poll's sleep, not after it
    assert got == ["GUARD-ABORTED zone=us-central1-a: VM is UNGUARDED, delete it by hand (README Step 7)"]
    assert "GUARD-ABORTED zone=us-central1-a" in retry_log(fake) and deletes(fake) == []


def test_guard_logs_aborted_when_set_e_stops_it(fake, tmp_path):
    env = {**fake["env"], "GCS_RETRY_LOG": str(tmp_path / "missing" / "retry.log")}  # a write fails: set -e ends it
    r = subprocess.run(["bash", str(GUARD), "--zone", "us-central1-a", "--vm", "gcs-n51", "--created", TS,
                        "--guard", "1", "--key-exp", "2026-12-09T20:00:00Z"],
                       cwd=ROOT, env=env, capture_output=True, text=True, check=False, timeout=30)
    assert r.returncode != 0
    assert tokens(r.stdout.splitlines()) == [
        "GUARD-ABORTED zone=us-central1-a: VM is UNGUARDED, delete it by hand (README Step 7)"]
    assert deletes(fake) == []


def test_guard_refuses_bad_arguments_and_reports_the_vm_unguarded(fake):
    base = ["--zone", "us-central1-a", "--vm", "gcs-n51", "--created", TS, "--guard", "1",
            "--key-exp", "2026-12-09T20:00:00Z"]
    for bad in (["--vm", "other-vm"], ["--zone", "europe-west4-a"], ["--key-exp", "8h"], ["--guard", "0"]):
        args = list(base)
        args[args.index(bad[0]) + 1] = bad[1]
        r = subprocess.run(["bash", str(GUARD), *args], cwd=ROOT, env=fake["env"], capture_output=True, text=True,
                           check=False, timeout=30)
        assert r.returncode == 2, bad
        assert any(ln.startswith("GUARD-ABORTED zone=") for ln in r.stdout.splitlines()), bad
    assert calls(fake) == []


def test_no_gcloud_call_but_the_fakes_answers_was_made(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    wait_guard(r)
    verbs = {" ".join(c.split()[:3]) for c in calls(fake)}
    assert verbs <= {"compute instances list", "compute operations list", "compute instances create",
                     "compute instances describe", "compute ssh gcs-n51", "compute instances delete",
                     "compute firewall-rules describe"}, verbs
    assert "compute firewall-rules describe gcs-n51-ssh --format=value(sourceRanges)" in calls(fake)


def test_the_retry_log_is_never_a_terminal_token_source_for_old_sessions(fake):
    # a fresh guard log per CREATED: an old session's token can never end a new watcher at once
    for _ in range(2):
        plan(fake, "ok")
        for f in ("create.n", "tsread.n", "ssh.n", ".gcs-n51-created"):
            p = fake["state"] / f if not f.startswith(".") else fake["home"] / f
            p.unlink(missing_ok=True)
        (fake["state"] / "ssh_mode").write_text("marker-after-0")
        for p in fake["in"].iterdir():
            p.unlink()
        r = run(fake)
        assert r.returncode == 0, r.stdout + r.stderr
        wait_guard(r)
        time.sleep(1.1)  # a new UTC second, so a new log name
        (fake["state"] / "instances").unlink(missing_ok=True)
    logs = sorted(fake["home"].glob("gcs-n51-guard-*.log"))
    assert len(logs) == 2
    for log in logs:
        assert len(tokens(log.read_text().splitlines())) == 1


# ---- README, RUN-STATE and lessons ------------------------------------------------------------------------------

def test_the_readme_has_the_unattended_retry_section_with_the_guard_and_the_no_question_rule():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    for text in ("caffeinate -is bash runbook/retry-create.sh --in", "idle guard", "runbook/idle-guard.sh",
                 "CREATED <zone> IN=<dir> GUARD-PID=<pid> GUARD-LOG=<file>", "IDLE-DELETED <zone>",
                 "GUARD-RELEASED", "GONE <zone>", "GUARD-REFUSED <zone>", "GUARD-DELETE-FAILED <zone>",
                 "GUARD-ABORTED", "CREATED-AFTER-ERROR", "CREATED-UNGUARDED", MARKER, "--delete-disks=all --quiet",
                 "creationTimestamp", "~/gcs-n51-session.env", "launch-check.yaml", "4 h cap", "L-19", "L-20",
                 "run_in_background", "nohup perl -MPOSIX", "-- caffeinate -is bash runbook/idle-guard.sh", "LAUNCH-CHECK-OK", "LAUNCH-CHECK-WRONG",
                 "~/.gcs-n51-created", "--new-go <YYYY-MM-DDTHH:MMZ>",
                 "the orchestrator asks the owner no question while a paid retry or guard runs"):
        assert text in sec, text
    for zone in D27_ZONES:
        assert zone in sec, zone
    readme = (RB / "README.md").read_text()
    assert readme.index("## Launch") < readme.index("## Retry for capacity") < readme.index("## Copy the repo")


def test_the_readme_states_the_one_session_rule_and_run_state_repeats_it():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    assert B2_RULE in sec
    run_state = " ".join((ROOT / "specs" / "N5.1-realvm" / "RUN-STATE.md").read_text().split())
    assert B2_RULE in run_state


def test_the_readme_minor_rules_are_in_place():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    assert "the laptop stays open and on power until step 7" in sec and "until the guard ends" not in sec
    assert COST in sec and CAP_CLAUSE in sec and "$0.30" not in sec and "$0.25" not in sec
    assert "at most about $0.35" not in sec
    assert "No concurrent command line may contain the literal phrase" in sec and "[c]reate" in sec
    assert "before stopping first-boot apt jobs or waiting on cloud-init" in sec
    assert "right after extracting" in sec
    assert "must not be sourced before then" in sec and "overwritten at `CREATED`" in sec
    assert "'QUOTA_EXCEEDED|[Qq]uota.*exceeded'" in sec
    assert '--ssh-key-expiration="$KEY_EXP"' in sec and 'KEY_EXP="$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ)"' in sec
    assert "'QUOTA_EXCEEDED|[Qq]uota.*exceeded'" in SCRIPT.read_text()
    assert "about $0.25, not" not in sec
    l19 = (ROOT / "docs" / "lessons.md").read_text().split("## L-19")[1].split("\n## ")[0]
    assert COST in " ".join(l19.split()) and "$0.30" not in l19  # m3: the same wording everywhere


SOURCE = "source ~/gcs-n51-session.env && "
START_CD = 'cd ~/"AI Inference/gpu-cluster-scheduler" && IN=~/gcs-n51-in-'


def watcher_command() -> str:
    sec = readme_section(RETRY_SECTION)
    return next(ln.strip() for ln in sec.splitlines() if ln.strip().startswith(SOURCE + "until "))


def session_home(tmp_path, log: Path, pid: int) -> dict:
    home = tmp_path / f"home-{log.stem}"
    home.mkdir()
    (home / "gcs-n51-session.env").write_text(f"ZONE=us-central1-a\nVM=gcs-n51\nGUARD_PID={pid}\nGUARD_LOG={log}\n")
    return {"PATH": "/usr/bin:/bin", "HOME": str(home)}


def test_the_readme_watcher_exits_on_every_terminal_token(tmp_path):
    cmd = watcher_command()
    assert "compute instances create" not in cmd
    keeper = subprocess.Popen(["sleep", "60"])
    try:
        for tok in TERMINAL:
            log = tmp_path / f"{tok}.log"
            log.write_text("==> idle guard: 20 min\n==> guard: marker absent\n")
            p = subprocess.Popen(["bash", "-c", cmd], env=session_home(tmp_path, log, keeper.pid),
                                 stdout=subprocess.PIPE, text=True)
            time.sleep(0.5)
            assert p.poll() is None, tok  # no token yet, guard alive: it keeps waiting
            with log.open("a") as fh:
                fh.write(f"{tok} us-central1-a\n")
            out, _ = p.communicate(timeout=30)
            assert p.returncode == 0 and tok in out, tok
    finally:
        keeper.kill()
        keeper.wait()


def test_the_readme_watcher_exits_when_the_guard_process_is_gone(tmp_path):
    cmd = watcher_command()
    log = tmp_path / "guard.log"
    log.write_text("==> guard: marker absent\n")
    keeper = subprocess.Popen(["sleep", "60"])
    p = subprocess.Popen(["bash", "-c", cmd], env=session_home(tmp_path, log, keeper.pid), stdout=subprocess.PIPE,
                         text=True)
    time.sleep(0.5)
    assert p.poll() is None
    keeper.kill()
    keeper.wait()
    p.communicate(timeout=30)
    assert p.returncode == 0


def test_the_unattended_create_is_lesson_l19():
    lessons = (ROOT / "docs" / "lessons.md").read_text()
    assert "## L-19" in lessons
    l19 = " ".join(lessons.split("## L-19")[1].split("\n## ")[0].split())
    for text in ("unattended", "orchestrator", "4 h", "idle guard", "question", "retry-create.sh",
                 "tests/test_n51_retry.py"):
        assert text in l19, text


def test_the_held_created_signal_is_lesson_l20():
    lessons = (ROOT / "docs" / "lessons.md").read_text()
    assert "## L-20" in lessons
    l20 = " ".join(lessons.split("## L-20")[1].split("\n## ")[0].split())
    for text in ("CREATED", "idle-guard.sh", "run_in_background", "~/.gcs-n51-created", "tests/test_n51_retry.py"):
        assert text in l20, text


def test_no_gendered_pronoun_for_the_owner_in_the_new_text():
    lessons = (ROOT / "docs" / "lessons.md").read_text()
    texts = [SCRIPT.read_text(), GUARD.read_text(), readme_section(RETRY_SECTION), lessons.split("## L-19")[1]]
    for t in texts:
        assert not re.search(r"\b(he|she|him|her|his|hers)\b", t, re.IGNORECASE), t[:80]


def test_the_test_environment_reaches_no_real_gcloud(fake):
    found = shutil.which("gcloud", path=fake["env"]["PATH"])
    assert found and Path(found).parent == fake["bin"]
    assert os.environ.get("GCS_FAKE_DIR") is None


# ---- second pre-run review (756bd9a): process groups, the go after a doubtful stop, signals, fresh shells -------

def fresh_ts() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000+00:00", time.gmtime())


def test_the_guard_runs_in_its_own_session_so_a_group_kill_of_the_retry_spares_it(fake):
    # M1: a background task's shell can be stopped with a process-group kill; the guard must not be in that group
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    p = start(fake, "--guard", "30", env={"GCS_MINUTE_S": "1", "GCS_GUARD_POLL_S": "1"})
    r = finish(fake, p)
    assert r.returncode == 0, r.stdout + r.stderr
    pid = int(created(r).group(3))
    assert os.getpgid(pid) != p.pid  # the retry led its own group (start_new_session): the guard is elsewhere
    assert os.getpgid(pid) == pid and os.getsid(pid) == pid  # its own session and group
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass  # nothing left in the retry's group: the point
    time.sleep(0.5)
    assert alive(pid)
    os.kill(pid, signal.SIGTERM)
    assert tokens(wait_guard(r))[0].startswith("GUARD-ABORTED")


def test_the_readme_says_guard_pid_is_the_guards_own_bash():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    assert "GUARD-PID is the guard's own `bash` process" in sec
    assert "GUARD-PID is the `caffeinate` wrapper" not in sec
    assert "its own session and process group" in sec


def test_a_vm_seen_by_the_check_before_the_next_create_is_adopted_and_guarded(fake):
    # M2: a stockout reply hid a VM that landed; the next precheck finds it, new since the first create: adopt it
    plan(fake, "pool+here@1")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    assert created_zones(fake) == ["us-central1-a"]
    assert "CREATED-AFTER-ERROR us-central1-a" in lines(r) and created(r).group(1) == "us-central1-a"
    assert "CREATED=MAYBE" not in gate(fake) and "ZONE=us-central1-a\n" in gate(fake)
    assert tokens(wait_guard(r)) == ["GUARD-RELEASED us-central1-a"]


def test_a_fresh_vm_seen_before_any_create_is_not_adopted(fake):
    (fake["state"] / "instances").write_text(f"gcs-n51\tus-central1-a\t{fresh_ts()}\n")
    r = run(fake)
    assert r.returncode == 3 and "exists" in r.stderr
    assert creates(fake) == [] and guard_starts(fake) == []
    assert gate(fake) == ""  # no create was sent: not this retry's VM, the go is not touched


@pytest.mark.parametrize("outcome", ["permission", "network+elsewhere@1", "network+pending", "network+old@1"])
def test_every_stop_after_a_doubtful_create_writes_the_maybe_gate_which_blocks_a_rerun(outcome, fake):
    plan(fake, outcome)
    r = run(fake)
    assert r.returncode == 1, r.stdout + r.stderr
    g = gate(fake)
    assert "ZONE=us-central1-a\nCREATED=MAYBE\n" in g and f"GO={GO_DATE}\n" in g and "WHY=" in g
    assert any(ln.startswith("MAYBE-GATE us-central1-a: ") for ln in lines(r))
    assert not (fake["home"] / ".gcs-n51-inflight").exists()  # folded into the gate
    n = len(creates(fake))
    r = run(fake)  # without --new-go: refused, no create
    assert r.returncode == 3 and ".gcs-n51-created" in r.stderr and "MAYBE" in r.stderr
    assert len(creates(fake)) == n


def test_the_readme_and_run_state_say_a_doubtful_stop_uses_the_go():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    assert GO_RULE in sec and "CREATED=MAYBE" in sec
    run_state = " ".join((ROOT / "specs" / "N5.1-realvm" / "RUN-STATE.md").read_text().split())
    assert GO_RULE in run_state


def test_a_term_while_a_create_is_in_flight_stops_it_checks_and_writes_the_maybe_gate(fake):
    # M3: no trap meant a stopped retry left an unknown create behind, with no record
    plan(fake, "hang")
    p = start(fake, env={"GCS_MINUTE_S": "1"})
    wait_for(lambda: (fake["state"] / "hang.pids").exists())
    assert (fake["home"] / ".gcs-n51-inflight").exists()  # written before the create was sent
    time.sleep(0.3)
    os.kill(p.pid, signal.SIGTERM)
    r = finish(fake, p, timeout=30)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "CREATE-INTERRUPTED us-central1-a" in lines(r)
    assert "CREATED=MAYBE\n" in gate(fake) and any(ln.startswith("MAYBE-GATE ") for ln in lines(r))
    hung = int((fake["state"] / "hang.pids").read_text().split()[0])
    wait_for(lambda: not alive(hung), timeout=5)  # the create itself was stopped
    after = calls(fake)[calls(fake).index(creates(fake)[0]) + 1:]
    assert any(c.startswith("compute instances list ") for c in after)  # it looked for a VM before stopping
    assert len(creates(fake)) == 1 and not (fake["home"] / ".gcs-n51-inflight").exists()


def test_a_term_while_a_create_is_in_flight_adopts_a_vm_that_landed(fake):
    plan(fake, "hang+here@1")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    p = start(fake, env={"GCS_MINUTE_S": "1"})
    wait_for(lambda: (fake["state"] / "hang.pids").exists())
    time.sleep(0.3)
    os.kill(p.pid, signal.SIGTERM)
    r = finish(fake, p, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "CREATED-AFTER-ERROR us-central1-a" in lines(r) and created(r).group(1) == "us-central1-a"
    assert "CREATED=MAYBE" not in gate(fake)
    assert tokens(wait_guard(r)) == ["GUARD-RELEASED us-central1-a"]


def test_a_create_that_does_not_return_in_time_is_stopped_and_checked(fake):
    plan(fake, "hang")
    t0 = time.monotonic()
    r = run(fake, env={"GCS_CREATE_TIMEOUT_S": "1"})
    assert time.monotonic() - t0 < 15  # not the 30 s the fake create hangs for
    assert r.returncode == 1, r.stdout + r.stderr
    assert "did not return" in r.stderr and "CREATED=MAYBE\n" in gate(fake)
    assert "CREATE-INTERRUPTED" not in r.stdout


def test_a_retry_killed_mid_create_leaves_a_record_that_the_next_start_turns_into_the_maybe_gate(fake, tmp_path):
    plan(fake, "hang")
    p = start(fake)
    wait_for(lambda: (fake["state"] / "hang.pids").exists())
    os.kill(watchdog_pid(fake), signal.SIGKILL)  # the laptop off: the watchdog is gone too
    os.kill(p.pid, signal.SIGKILL)  # no trap can run
    p.communicate(timeout=30)
    inflight = fake["home"] / ".gcs-n51-inflight"
    assert "ZONE=us-central1-a\n" in inflight.read_text() and f"GO={GO_DATE}\n" in inflight.read_text()
    n = len(calls(fake))
    r = run(fake)
    assert r.returncode == 3, r.stdout + r.stderr
    assert "UNGUARDED" in r.stderr and "in flight" in r.stderr and len(calls(fake)) == n  # no gcloud call at all
    assert "ZONE=us-central1-a\nCREATED=MAYBE\n" in gate(fake) and not inflight.exists()
    assert run(fake).returncode == 3 and len(calls(fake)) == n  # and now the gate holds


def test_the_readme_says_never_stop_the_retry_and_what_to_do_if_it_was():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    assert "Never stop the retry task" in sec and "run the three checks at once" in sec
    assert "CREATE-INTERRUPTED <zone>" in sec and "~/.gcs-n51-inflight" in sec


def test_no_timestamp_and_no_launch_record_gives_the_guard_the_create_return_time(fake):
    # m2: the conservative bound: the VM existed when the create returned, so a later-made VM is not deleted
    plan(fake, "ok")
    plan(fake, *(["fail"] * 5), kind="tsread")
    (fake["state"] / "launch_fail").write_text("")
    (fake["state"] / "ssh_mode").write_text("fail")
    (fake["state"] / "ts_now").write_text(OLD_TS + "\n")  # what the guard reads later: made long before the bound
    before = time.time()
    r = run(fake, env={"GCS_MINUTE_S": "1"})
    after = time.time()
    assert r.returncode == 0, r.stdout + r.stderr
    caf = (fake["state"] / "caffeinate.log").read_text()
    stamp = re.search(r"--created-before (\S+)", caf).group(1)
    assert before - 1 <= stamp_epoch(stamp) <= after + 1 and "--created " not in caf
    assert "LAUNCH-CHECK-WRONG" in lines(r)
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-central1-a"]


def test_with_only_the_create_return_time_a_later_made_vm_is_refused(fake):
    plan(fake, "ok")
    plan(fake, *(["fail"] * 5), kind="tsread")
    (fake["state"] / "launch_fail").write_text("")
    (fake["state"] / "ssh_mode").write_text("fail")
    (fake["state"] / "ts_now").write_text("2099-01-01T00:00:00.000-08:00\n")  # a gcs-n51 made after ours
    r = run(fake, env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["GUARD-REFUSED us-central1-a"] and deletes(fake) == []


def test_guard_refuses_a_bad_created_before_and_a_missing_or_double_created(fake):
    base = ["--zone", "us-central1-a", "--vm", "gcs-n51", "--guard", "1", "--key-exp", "2026-12-09T20:00:00Z"]
    for extra in (["--created-before", "yesterday"], [], ["--created", TS, "--created-before", "2026-12-09T20:00:00Z"]):
        r = subprocess.run(["bash", str(GUARD), *base, *extra], cwd=ROOT, env=fake["env"], capture_output=True,
                           text=True, check=False, timeout=30)
        assert r.returncode == 2, extra
        assert any(ln.startswith("GUARD-ABORTED zone=") for ln in r.stdout.splitlines()), extra
    assert calls(fake) == []


def test_guard_cuts_off_a_hung_describe(fake):
    # m3: every gcloud call of the guard has a time-out, or a hang holds the VM past the window
    plan(fake, "ok")
    plan(fake, "ts", *(["hang"] * 5), kind="tsread")
    (fake["state"] / "ssh_mode").write_text("fail")
    t0 = time.monotonic()
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1", "GCS_DESCRIBE_TIMEOUT_S": "1"})
    assert tokens(wait_guard(r, timeout=25)) == ["GUARD-REFUSED us-central1-a"]
    assert time.monotonic() - t0 < 20 and deletes(fake) == []


def test_guard_cuts_off_a_hung_delete_and_tries_again(fake):
    plan(fake, "ok")
    plan(fake, "hang", "ok", kind="delete")
    (fake["state"] / "ssh_mode").write_text("fail")
    t0 = time.monotonic()
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1", "GCS_DELETE_TIMEOUT_S": "1"})
    assert tokens(wait_guard(r, timeout=25)) == ["IDLE-DELETED us-central1-a"]
    assert time.monotonic() - t0 < 20 and len(deletes(fake)) == 2


def test_a_hung_timestamp_read_at_created_is_cut_off(fake):
    plan(fake, "ok")
    plan(fake, "hang", "ts", kind="tsread")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    t0 = time.monotonic()
    r = run(fake, env={"GCS_DESCRIBE_TIMEOUT_S": "1", "GCS_RETRY_PAUSE_S": "0.1"})
    assert time.monotonic() - t0 < 15
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"--created {TS} " in (fake["state"] / "caffeinate.log").read_text()
    wait_guard(r)


def test_guard_handles_a_term_during_a_hung_ssh_poll_at_once(fake):
    # m8: the poll ran in a command substitution, so the TERM trap waited for the ssh (up to 90 s)
    plan(fake, "ok")
    fake_bin = fake["bin"] / "gcloud"
    _exe(fake_bin, fake_bin.read_text().replace('n="$(count ssh)"', 'n="$(count ssh)"; hang'))
    r = run(fake, "--guard", "30", env={"GCS_MINUTE_S": "1", "GCS_SSH_TIMEOUT_S": "60"})
    pid = int(created(r).group(3))
    wait_for(lambda: (fake["state"] / "hang.pids").exists())
    t0 = time.monotonic()
    os.kill(pid, signal.SIGTERM)
    got = tokens(wait_guard(r, timeout=20))
    assert time.monotonic() - t0 < 5
    assert got == ["GUARD-ABORTED zone=us-central1-a: VM is UNGUARDED, delete it by hand (README Step 7)"]


def test_a_later_go_on_the_same_day_passes(fake):
    # m4: a go is a UTC time, so a second go given later the same day is newer
    (fake["home"] / ".gcs-n51-created").write_text(f"ZONE=us-central1-b\nCREATED={TS}\nGO={GO_DATE}\n")
    with fake["run_state"].open("a") as fh:
        fh.write("\n## Owner's go for a third session (2026-12-09T18:00Z)\n- one more.\n")
    r = run(fake, "--new-go", "2026-12-09T18:00Z")
    assert r.returncode == 6, r.stdout + r.stderr
    assert len(creates(fake)) == 11


def test_an_owners_go_heading_without_a_utc_time_stops_the_retry(fake):
    with fake["run_state"].open("a") as fh:
        fh.write("\n## Owner's go for a third session (2026-12-10)\n- one more.\n")
    r = run(fake)
    assert r.returncode == 3 and "YYYY-MM-DDTHH:MMZ" in r.stderr and calls(fake) == []


def test_a_date_only_go_in_an_older_file_needs_a_go_on_a_later_day(fake):
    (fake["home"] / ".gcs-n51-created").write_text(f"ZONE=us-central1-b\nCREATED={TS}\nGO=2026-12-09\n")
    with fake["run_state"].open("a") as fh:
        fh.write("\n## Owner's go (2026-12-09T18:00Z)\n- x.\n")
    r = run(fake, "--new-go", "2026-12-09T18:00Z")
    assert r.returncode == 3 and "not newer" in r.stderr and calls(fake) == []  # cannot tell: fail safe
    with fake["run_state"].open("a") as fh:
        fh.write("\n## Owner's go (2026-12-10T09:00Z)\n- y.\n")
    assert run(fake, "--new-go", "2026-12-10T09:00Z").returncode == 6


def test_the_real_run_state_go_headings_carry_utc_times():
    text = (ROOT / "specs" / "N5.1-realvm" / "RUN-STATE.md").read_text()
    heads = [ln for ln in text.splitlines() if re.match(r"^#{1,6} .*Owner's go", ln)]
    assert len(heads) >= 2
    stamps = []
    for h in heads:
        found = re.findall(r"\d{4}-\d\d-\d\dT\d\d:\d\dZ", h)
        assert found, h
        stamps += found
    assert "## Owner's go for a fallback region (2026-12-08T19:30Z)" in heads
    assert "## Owner's go for a second session (2026-12-09T05:00Z)" in heads
    # the newest go is the third session's (recorded in 27a9580): the only stamp `--new-go` and the gate accept
    assert max(stamps) == "2026-12-10T03:30Z"


def test_the_readme_commands_after_created_read_the_session_file_first():
    # m5: each AI Bash call is a fresh shell; a command that uses a session value sources the file itself
    sections = [readme_section(t) for t in (RETRY_SECTION, "Copy the repo to the VM (laptop)",
                                            "Step 6: copy the results back (laptop, straight away)",
                                            "Step 7: teardown (laptop)", "Step 8: record it (laptop)")]
    checked = 0
    for sec in sections:
        for block in sec.split("```")[1::2]:
            for ln in block.splitlines():
                code = ln.strip()
                if code in ("cd gcs",) or not re.search(r"\$(\{)?(VM|ZONE|IN|KEY_EXP|REGION|SUBNET|GUARD_LOG|GUARD_PID)\b", code):
                    continue
                if code.startswith(("IN=~/gcs-n51-in-", "caffeinate -is bash runbook/retry-create.sh", START_CD)):
                    continue  # before CREATED
                assert code.startswith(SOURCE), code
                checked += 1
    assert checked >= 10


def step6_copy_line() -> str:
    s6 = readme_section("Step 6: copy the results back (laptop, straight away)")
    return next(ln.strip() for ln in s6.split("```")[1].splitlines() if "scp --quiet --recurse" in ln)


@pytest.mark.parametrize("empty", ["IN", "ZONE", None])
def test_the_step6_copy_refuses_an_empty_in_or_zone(empty, fake, tmp_path):
    vals = {"ZONE": "us-central1-a", "VM": "gcs-n51", "KEY_EXP": "2026-12-09T20:00:00Z", "IN": str(fake["in"])}
    if empty:
        vals[empty] = ""
    (fake["home"] / "gcs-n51-session.env").write_text("".join(f"{k}={v}\n" for k, v in vals.items()))
    line = step6_copy_line().replace("<time>", "20261209T120000Z")
    subprocess.run(["bash", "-c", line], env=fake["env"], capture_output=True, text=True, check=False, timeout=30)
    scps = [c for c in calls(fake) if c.startswith("compute scp ")]
    if empty:
        assert scps == [], scps  # nothing is copied to / or to a zone-less VM
    else:
        assert len(scps) == 1 and scps[0].endswith(f" {fake['in']}/") and "--quiet" in scps[0].split()


def test_a_firewall_rule_that_does_not_allow_this_laptops_ip_stops_before_any_create(fake):
    # m6: ssh to a new VM would fail and the guard would delete it 20 min later, a wasted session
    (fake["state"] / "myip").write_text(OTHER_IP)
    r = run(fake)
    assert r.returncode == 3 and "firewall" in r.stderr and creates(fake) == []
    for ip in (MY_IP, OTHER_IP):
        assert ip not in r.stdout + r.stderr + retry_log(fake)  # neither address is printed


@pytest.mark.parametrize("broken", ["fw_fail", "curl"])
def test_a_firewall_check_that_cannot_be_read_stops_before_any_create(broken, fake):
    if broken == "fw_fail":
        (fake["state"] / "fw_fail").write_text("")
    else:
        (fake["state"] / "myip").write_text("fail")
    r = run(fake)
    assert r.returncode == 3 and "firewall" in r.stderr and creates(fake) == []


def test_a_firewall_rule_with_several_ranges_including_this_ip_is_accepted(fake):
    (fake["state"] / "fw").write_text(f"10.0.0.1/32;{MY_IP}/32\n")
    assert run(fake).returncode == 6 and len(creates(fake)) == 11
    assert "-4" in (fake["state"] / "curl.log").read_text().split()


def test_an_ip_change_by_created_warns_and_still_hands_over(fake):
    (fake["state"] / "myip_plan").write_text(f"{MY_IP}\n{OTHER_IP}\n")
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    assert any(ln.startswith("FIREWALL-WARNING: ") for ln in lines(r)) and CREATED_RE.match(lines(r)[-1])
    for ip in (MY_IP, OTHER_IP):
        assert ip not in r.stdout + r.stderr + retry_log(fake)
    wait_guard(r)


def test_the_readme_has_the_firewall_update_the_test_suite_warning_and_the_running_check():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    # m6; the fourth review's minor 3: the owner's own approval and its limits, and a time-out on the curl
    assert ('gcloud compute firewall-rules update gcs-n51-ssh --source-ranges="$(curl -4 -fsS --max-time 20 '
            'https://ifconfig.me)/32"') in sec
    assert "this session's go already covers it" not in sec
    for text in ('"Yes, that rule only (Recommended)"', ("Only gcs-n51-ssh, only its source range, only during this "
                 "session. Recorded in the compute log and RUN-STATE."), "`docs/compute-log.md`"):
        assert text in sec, text
    # m7
    assert "Do not run this repo's test suite while a real retry runs" in sec
    # m9
    assert ('source ~/gcs-n51-session.env && gcloud compute instances describe $VM --zone=$ZONE '
            '--format="value(status)"') in sec
    assert "TERMINATED" in sec and "GUARD-RELEASED" in sec and "every poll" in sec


def test_the_unguarded_hand_off_is_lesson_l21():
    lessons = (ROOT / "docs" / "lessons.md").read_text()
    assert "## L-21" in lessons
    l21 = " ".join(lessons.split("## L-21")[1].split("\n## ")[0].split())
    for text in ("process group", "MAYBE", "signal", "fresh shell", "firewall", "tests/test_n51_retry.py"):
        assert text in l21, text


# ---- third pre-run review (3212e13): the laptop's sleep and its process tree are part of the run (L-22) -----------

def session_vals(fake) -> dict:
    p = fake["home"] / "gcs-n51-session.env"
    if not p.exists():
        return {}
    return dict(ln.split("=", 1) for ln in p.read_text().splitlines() if "=" in ln)


def watchdog_pid(fake, timeout: float = 15) -> int:
    pat = r"WATCHDOG-LAUNCHED pid=(\d+)"
    wait_for(lambda: re.search(pat, retry_log(fake)), timeout=timeout)
    return int(re.search(pat, retry_log(fake)).group(1))


def watchdog_log(fake) -> Path:
    return Path(re.search(r"WATCHDOG-LAUNCHED pid=\d+ log=(\S+)", retry_log(fake)).group(1))


def ppid_of(pid: int) -> int:
    out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True,
                         check=False).stdout.strip()
    return int(out) if out else -1


def kill_ppid_tree(pid: int) -> None:
    """SIGKILL a process and every descendant found by ppid, as some task runners stop a task (it is stopped first,
    so it cannot start a child between the walk and the kill)."""
    os.kill(pid, signal.SIGSTOP)
    tree, todo = [pid], [pid]
    while todo:
        kids = subprocess.run(["pgrep", "-P", str(todo.pop())], capture_output=True, text=True,
                              check=False).stdout.split()
        tree += [int(k) for k in kids]
        todo += [int(k) for k in kids]
    for p in tree:
        try:
            os.kill(p, signal.SIGKILL)
        except ProcessLookupError:
            pass


def finish_or_kill(fake, p: subprocess.Popen, timeout: float) -> subprocess.CompletedProcess:
    try:
        return finish(fake, p, timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate(timeout=10)
        raise AssertionError("the retry did not end in time") from None


def after_create_lists(fake) -> list[str]:
    c = calls(fake)
    if not creates(fake):
        return []
    return [x for x in c[c.index(creates(fake)[0]) + 1:] if x.startswith("compute instances list ")]


def released(fake, r) -> tuple[int, Path]:
    """Wait for GUARD-RELEASED, then for the session watch it starts; returns its pid and log."""
    assert tokens(wait_guard(r)) == ["GUARD-RELEASED us-central1-a"]
    wait_for(lambda: "WATCH_PID" in session_vals(fake) and "WATCH_LOG" in session_vals(fake))
    s = session_vals(fake)
    pid, log = int(s["WATCH_PID"]), Path(s["WATCH_LOG"])
    fake["pids"].append(pid)
    wait_for(lambda: log.exists() and "SESSION-WATCH-START" in log.read_text())
    return pid, log


# B1: after GUARD-RELEASED nothing kept the laptop awake (pmset sleeps after 30 min idle on AC)

def test_guard_released_starts_a_detached_session_watch_that_keeps_the_laptop_awake(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    pid, log = released(fake, r)
    assert alive(pid) and os.getsid(pid) == pid and ppid_of(pid) == 1  # its own session, reparented at once
    caf = (fake["state"] / "caffeinate.log").read_text().splitlines()
    assert f"-is bash {GUARD} --session-watch --zone us-central1-a --vm gcs-n51 --created {TS}" in caf
    glog = Path(created(r).group(4)).read_text().splitlines()
    watch = next(i for i, ln in enumerate(glog) if ln.startswith("SESSION-WATCH pid="))
    assert watch < next(i for i, ln in enumerate(glog) if ln.startswith("GUARD-RELEASED "))  # started first
    assert log.parent == fake["home"] and log.name.startswith("gcs-n51-watch-")


def test_step7_ends_the_session_watch_and_with_it_the_caffeinate(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    pid, log = released(fake, run(fake))
    s7 = readme_section("Step 7: teardown (laptop)").split("```")[1].splitlines()
    line = next(ln.strip() for ln in s7 if "WATCH_PID" in ln)
    assert s7.index(next(ln for ln in s7 if "WATCH_PID" in ln)) > s7.index(
        next(ln for ln in s7 if "instances delete $VM" in ln))  # after the delete: awake until the VM is gone
    assert line.startswith(SOURCE)
    subprocess.run(["bash", "-c", line], env={"PATH": "/usr/bin:/bin", "HOME": str(fake["home"])}, check=True,
                   timeout=30)
    wait_for(lambda: not alive(pid), timeout=10)
    assert "SESSION-WATCH-STOPPED us-central1-a" in log.read_text()
    assert deletes(fake) == []
    # with no session watch (no WATCH_PID, or a pid that is not one), the line does nothing and does not fail
    (fake["home"] / "gcs-n51-session.env").write_text("ZONE=us-central1-a\nVM=gcs-n51\nWATCH_PID=1\n")
    subprocess.run(["bash", "-c", line], env={"PATH": "/usr/bin:/bin", "HOME": str(fake["home"])}, check=True,
                   timeout=30)


@pytest.mark.parametrize("status", ["TERMINATED", "STOPPING", "STOPPED", "SUSPENDING", "SUSPENDED"])
def test_the_session_watch_deletes_a_stopped_vm_within_one_poll_and_keeps_its_disk(status, fake):
    # minor of 3212e13: a stopped VM has lost its 4 h cap: delete it within one poll. MAJOR-2 of 4a3bce3, the owner's
    # answer "Keep its disk (Recommended)": the VM goes, its boot disk stays (results can still be copied off) and is
    # recorded in the session file for step 7
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    (fake["state"] / "disk_name").write_text("gcs-n51-boot\n")  # read from the VM, not assumed
    pid, log = released(fake, run(fake, env={"GCS_WATCH_POLL_S": "1"}))
    time.sleep(1.5)
    assert deletes(fake) == []  # RUNNING: nothing
    (fake["state"] / "status").write_text(f"{status}\n")
    t0 = time.monotonic()
    wait_for(lambda: deletes(fake), timeout=10)
    assert time.monotonic() - t0 < 1 + 2  # one poll, plus the call itself
    wait_for(lambda: "VM-STOPPED-DISK-KEPT us-central1-a" in log.read_text())
    wait_for(lambda: not alive(pid), timeout=10)
    assert deletes(fake) == ["compute instances delete gcs-n51 --zone=us-central1-a --keep-disks=boot --quiet"]
    assert "VM-STOPPED-DISK-KEPT zone=us-central1-a" in retry_log(fake)
    s = session_vals(fake)
    assert s["KEPT_DISK"] == "gcs-n51-boot" and s["KEPT_DISK_ZONE"] == "us-central1-a"
    assert "VM-GONE-EXPECTED" not in log.read_text()


def test_the_session_watch_ends_by_itself_when_the_vm_is_gone(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    pid, log = released(fake, run(fake))
    (fake["state"] / "instances").unlink()  # step 7 deleted it, or the cap did
    wait_for(lambda: "VM-GONE us-central1-a" in log.read_text(), timeout=10)
    wait_for(lambda: not alive(pid), timeout=10)
    assert deletes(fake) == []


def test_the_session_watch_never_deletes_a_stopped_vm_with_another_creation_timestamp(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    _pid, log = released(fake, run(fake))
    (fake["state"] / "ts").write_text("2026-12-09T09:00:00.000-08:00\n")  # not the VM saved at CREATED
    (fake["state"] / "status").write_text("TERMINATED\n")
    wait_for(lambda: "SESSION-WATCH-REFUSED us-central1-a" in log.read_text(), timeout=10)
    assert deletes(fake) == []


# M1: --new-go and the GO in the gate are the newest "Owner's go" stamp, nothing else

def test_new_go_must_be_the_newest_owners_go_stamp_and_nothing_else(fake):
    # the reviewer's two-run case: --new-go with the OLD, used go made one session and then the newest go a second
    plan(fake, "ok", "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake, "--new-go", "2026-12-08T19:30Z")
    assert r.returncode == 3, r.stdout + r.stderr
    assert "newest" in r.stderr and creates(fake) == [] and gate(fake) == ""
    r = run(fake, "--new-go", GO_DATE)  # the newest stamp, while no go has been used: allowed
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"GO={GO_DATE}\n" in gate(fake)
    wait_guard(r)
    (fake["state"] / "instances").unlink(missing_ok=True)
    for q in fake["in"].iterdir():
        q.unlink()
    for stamp in (GO_DATE, "2026-12-08T19:30Z"):
        r = run(fake, "--new-go", stamp)
        assert r.returncode == 3, (stamp, r.stdout + r.stderr)
    assert len(creates(fake)) == 1


# M2: the guard reparented at once (double fork), and a watchdog for a retry that is killed outright

def test_a_ppid_tree_kill_during_the_firewall_recheck_spares_the_guard(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    (fake["state"] / "fw_hang").write_text("2")  # the start check answers; the check at CREATED hangs
    p = start(fake, "--guard", "30", env={"GCS_MINUTE_S": "1", "GCS_GUARD_POLL_S": "1", "GCS_DESCRIBE_TIMEOUT_S": "8"})
    wait_for(lambda: "GUARD-LAUNCHED" in retry_log(fake), timeout=20)
    gpid = int(re.search(r"GUARD-LAUNCHED zone=\S+ pid=(\d+)", retry_log(fake)).group(1))
    fake["pids"].append(gpid)
    assert ppid_of(gpid) == 1  # not a child of the retry: a walk of its children cannot find it
    kill_ppid_tree(p.pid)
    p.communicate(timeout=10)
    time.sleep(1)
    assert alive(gpid)
    os.kill(gpid, signal.SIGTERM)


def test_a_ppid_tree_kill_before_guard_start_spares_the_guard(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    (fake["state"] / "caffeinate_delay").write_text("2")  # the guard is launched but has not logged GUARD-START
    p = start(fake, "--guard", "30", env={"GCS_MINUTE_S": "1", "GCS_GUARD_POLL_S": "1"})
    wait_for(lambda: guard_starts(fake), timeout=20)
    time.sleep(0.3)
    assert "GUARD-START" not in retry_log(fake)
    kill_ppid_tree(p.pid)
    p.communicate(timeout=10)
    wait_for(lambda: "GUARD-START zone=us-central1-a" in retry_log(fake), timeout=15)
    gpid = int(re.search(r"GUARD-START zone=\S+ .* pid=(\d+)", retry_log(fake)).group(1))
    fake["pids"].append(gpid)
    time.sleep(0.5)
    assert alive(gpid) and "GUARD-ABORTED" not in retry_log(fake)
    os.kill(gpid, signal.SIGTERM)


def test_a_watchdog_starts_before_the_first_create_in_its_own_session(fake):
    plan(fake, "hang")
    p = start(fake)
    wait_for(lambda: (fake["state"] / "hang.pids").exists())
    wpid = watchdog_pid(fake)
    fake["pids"].append(wpid)
    assert alive(wpid) and os.getsid(wpid) == wpid and ppid_of(wpid) == 1
    assert f"-is bash {SCRIPT} --watchdog-for {p.pid} " in (fake["state"] / "caffeinate.log").read_text()
    log = retry_log(fake)
    assert log.index("WATCHDOG-LAUNCHED") < log.index("RETRY-START")  # before the first create
    os.kill(p.pid, signal.SIGTERM)
    finish(fake, p, timeout=30)
    wait_for(lambda: not alive(wpid), timeout=10)  # the retry handled its own stop: nothing for the watchdog
    assert "WATCHDOG-TAKEOVER" not in retry_log(fake)


def test_the_watchdog_ends_quietly_when_the_retry_ends_cleanly(fake):
    r = run(fake)
    assert r.returncode == 6
    wpid = watchdog_pid(fake)
    wait_for(lambda: not alive(wpid), timeout=10)
    assert gate(fake) == "" and "WATCHDOG-TAKEOVER" not in retry_log(fake) and "WATCHDOG-END" in retry_log(fake)


def test_a_sigkill_mid_create_is_finished_by_the_watchdog_with_the_maybe_gate(fake):
    plan(fake, "hang")
    p = start(fake)
    wait_for(lambda: (fake["state"] / "hang.pids").exists())
    wpid = watchdog_pid(fake)
    fake["pids"].append(wpid)
    os.killpg(p.pid, signal.SIGKILL)  # the retry's whole group, the create with it: no trap can run
    p.communicate(timeout=30)
    wait_for(lambda: "CREATED=MAYBE\n" in gate(fake), timeout=20)
    wait_for(lambda: not alive(wpid), timeout=10)
    g = gate(fake)
    assert "ZONE=us-central1-a\n" in g and f"GO={GO_DATE}\n" in g
    assert "WATCHDOG-TAKEOVER zone=us-central1-a" in retry_log(fake)
    assert after_create_lists(fake)  # it looked for a VM the kill may have left
    assert not (fake["home"] / ".gcs-n51-inflight").exists() and not (fake["home"] / ".gcs-n51-retry.lock").exists()
    r = run(fake)
    assert r.returncode == 3 and "MAYBE" in r.stderr and len(creates(fake)) == 1


def test_a_sigkill_mid_create_whose_vm_landed_is_adopted_and_guarded_by_the_watchdog(fake):
    plan(fake, "hang+here@1")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    p = start(fake)
    wait_for(lambda: (fake["state"] / "hang.pids").exists())
    watchdog_pid(fake)
    os.killpg(p.pid, signal.SIGKILL)
    p.communicate(timeout=30)
    wait_for(lambda: "GUARD-LAUNCHED" in retry_log(fake), timeout=20)
    wlog = watchdog_log(fake)
    wait_for(lambda: any(CREATED_RE.match(ln) for ln in wlog.read_text().splitlines()), timeout=15)
    m = next(CREATED_RE.match(ln) for ln in wlog.read_text().splitlines() if CREATED_RE.match(ln))
    fake["pids"].append(int(m.group(3)))
    assert m.group(1) == "us-central1-a" and "CREATED-AFTER-ERROR us-central1-a" in wlog.read_text()
    assert "CREATED=MAYBE" not in gate(fake) and f"CREATED={TS}\n" in gate(fake)
    glog = Path(m.group(4))
    wait_for(lambda: "GUARD-RELEASED us-central1-a" in glog.read_text(), timeout=20)


def test_a_term_then_a_sigkill_inside_the_two_minute_check_is_finished_by_the_watchdog(fake):
    plan(fake, "network+pending")  # the create errors and its insert stays pending: the 2-minute check runs
    p = start(fake, env={"GCS_MINUTE_S": "3", "GCS_RETRY_PAUSE_S": "0.2"})
    wait_for(lambda: after_create_lists(fake), timeout=20)
    wpid = watchdog_pid(fake)
    fake["pids"].append(wpid)
    os.kill(p.pid, signal.SIGTERM)
    time.sleep(0.5)
    assert p.poll() is None  # noted: the check goes on
    os.kill(p.pid, signal.SIGKILL)
    p.communicate(timeout=30)
    t0 = time.monotonic()
    wait_for(lambda: "CREATED=MAYBE\n" in gate(fake), timeout=30)
    assert time.monotonic() - t0 >= 5  # the watchdog ran a whole 2-minute check of its own (6 s here)
    assert "WATCHDOG-TAKEOVER zone=us-central1-a" in retry_log(fake) and "UNGUARDED" in retry_log(fake)
    wait_for(lambda: not alive(wpid), timeout=10)


def test_a_term_then_a_sigkill_inside_the_check_adopts_a_vm_that_lands_later(fake):
    plan(fake, "network")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    p = start(fake, env={"GCS_MINUTE_S": "3", "GCS_RETRY_PAUSE_S": "0.2"})
    wait_for(lambda: after_create_lists(fake), timeout=20)
    watchdog_pid(fake)
    os.kill(p.pid, signal.SIGTERM)
    time.sleep(0.3)
    os.kill(p.pid, signal.SIGKILL)
    p.communicate(timeout=30)
    (fake["state"] / "instances").write_text(f"gcs-n51\tus-central1-a\t{fresh_ts()}\n")  # the insert lands now
    wait_for(lambda: "GUARD-LAUNCHED" in retry_log(fake), timeout=20)
    m = None
    for _ in range(200):
        found = [CREATED_RE.match(ln) for ln in watchdog_log(fake).read_text().splitlines() if CREATED_RE.match(ln)]
        if found:
            m = found[0]
            break
        time.sleep(0.05)
    assert m, watchdog_log(fake).read_text()
    fake["pids"].append(int(m.group(3)))
    assert "CREATED=MAYBE" not in gate(fake)


def test_a_rerun_while_the_watchdog_checks_says_so_and_touches_nothing(fake):
    plan(fake, "network+pending")
    p = start(fake, env={"GCS_MINUTE_S": "5", "GCS_RETRY_PAUSE_S": "0.2"})
    wait_for(lambda: after_create_lists(fake), timeout=20)
    wpid = watchdog_pid(fake)
    fake["pids"].append(wpid)
    os.killpg(p.pid, signal.SIGKILL)
    p.communicate(timeout=30)
    wait_for(lambda: "WATCHDOG-TAKEOVER" in retry_log(fake), timeout=10)
    n = len(creates(fake))
    r = run(fake)
    assert r.returncode == 3 and "watchdog" in r.stderr and str(wpid) in r.stderr
    assert (fake["home"] / ".gcs-n51-inflight").exists() and len(creates(fake)) == n
    wait_for(lambda: "CREATED=MAYBE\n" in gate(fake), timeout=30)


# minors

def test_after_a_sigkill_the_next_start_names_the_create_left_in_flight_not_the_lock(fake):
    # the reviewer's E1: a group SIGKILL mid-create left the lock and the inflight file; the rerun spoke of the lock
    plan(fake, "hang")
    p = start(fake)
    wait_for(lambda: (fake["state"] / "hang.pids").exists())
    wd = re.search(r"WATCHDOG-LAUNCHED pid=(\d+)", retry_log(fake))
    if wd:
        os.kill(int(wd.group(1)), signal.SIGKILL)  # the laptop off: the watchdog too
    os.killpg(p.pid, signal.SIGKILL)
    p.communicate(timeout=30)
    assert (fake["home"] / ".gcs-n51-retry.lock").exists() and (fake["home"] / ".gcs-n51-inflight").exists()
    r = run(fake)
    assert r.returncode == 3, r.stdout + r.stderr
    first = next(ln for ln in r.stderr.splitlines() if ln.startswith("STOPPED"))
    assert "in flight" in first and "UNGUARDED" in first and "lock" not in first
    assert "CREATED=MAYBE\n" in gate(fake)


def test_a_hung_instances_list_is_cut_off_and_a_term_to_the_retry_alone_is_handled(fake):
    # the reviewer's E2: a hung list inside the 2-minute check held the retry, and a TERM to its pid, for good
    plan(fake, "network+here@2")
    (fake["state"] / "list_hang").write_text("2")  # the precheck's list answers, every later one hangs
    (fake["state"] / "hang_s").write_text("60")
    p = start(fake, env={"GCS_MINUTE_S": "3", "GCS_DESCRIBE_TIMEOUT_S": "2", "GCS_RETRY_PAUSE_S": "0.2"})
    wait_for(lambda: (fake["state"] / "hang.pids").exists(), timeout=20)
    os.kill(p.pid, signal.SIGTERM)  # to its pid alone: noted at once, the 6 s check goes on
    r = finish_or_kill(fake, p, timeout=25)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "CREATED=MAYBE\n" in gate(fake) and any(ln.startswith("MAYBE-GATE ") for ln in lines(r))
    assert len(after_create_lists(fake)) >= 2  # cut off, then tried again


@pytest.mark.parametrize("kind", ["list", "ops"])
def test_a_hung_list_before_any_create_is_cut_off_and_stops(kind, fake):
    (fake["state"] / f"{kind}_hang").write_text("1")
    (fake["state"] / "hang_s").write_text("20")
    t0 = time.monotonic()
    p = start(fake, env={"GCS_DESCRIBE_TIMEOUT_S": "1"})
    r = finish_or_kill(fake, p, timeout=15)
    assert time.monotonic() - t0 < 10
    assert r.returncode == 1, r.stdout + r.stderr
    assert creates(fake) == [] and gate(fake) == ""


@pytest.mark.parametrize("found", ["none", "new", "old"])
def test_a_term_between_rounds_runs_the_hidden_vm_check(found, fake):
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    p = start(fake, "--every", "1", "--hours", "1", env={"GCS_MINUTE_S": "5"})  # 5 s between rounds
    wait_for(lambda: len(creates(fake)) == 11, timeout=30)
    time.sleep(0.5)  # every zone said stockout: it waits for the next round
    if found == "new":  # a stockout reply hid a VM that landed
        (fake["state"] / "instances").write_text(f"gcs-n51\tus-east1-b\t{fresh_ts()}\n")
    elif found == "old":
        (fake["state"] / "instances").write_text(f"gcs-n51\tus-east1-b\t{OLD_TS}\n")
    n = len(calls(fake))
    os.kill(p.pid, signal.SIGTERM)
    r = finish_or_kill(fake, p, timeout=20)
    assert any(c.startswith("compute instances list ") for c in calls(fake)[n:])  # the final check ran
    assert len(creates(fake)) == 11
    if found == "none":
        assert r.returncode == 3, r.stdout + r.stderr
        assert gate(fake) == "" and "unused" in r.stderr
    elif found == "new":
        assert r.returncode == 0, r.stdout + r.stderr
        assert "CREATED-AFTER-ERROR us-east1-b" in lines(r) and created(r).group(1) == "us-east1-b"
        wait_guard(r)
    else:
        assert r.returncode == 3, r.stdout + r.stderr
        assert "CREATED=MAYBE\n" in gate(fake)


@pytest.mark.parametrize("script", [SCRIPT, GUARD], ids=["retry", "guard"])
def test_test_hook_variables_are_refused_in_a_real_run(script, fake):
    env = {k: v for k, v in fake["env"].items() if k != "GCS_TEST_HOOKS"}
    args = (["--in", str(fake["in"])] if script == SCRIPT else
            ["--zone", "us-central1-a", "--vm", "gcs-n51", "--created", TS, "--guard", "1",
             "--key-exp", "2026-12-09T20:00:00Z"])
    r = subprocess.run(["bash", str(script), *args], cwd=ROOT, env=env, capture_output=True, text=True, check=False,
                       timeout=30)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "GCS_MINUTE_S" in r.stderr and "GCS_TEST_HOOKS" in r.stderr and calls(fake) == []
    if script == SCRIPT:
        assert "GCS_RUN_STATE" in r.stderr and gate(fake) == ""


def test_test_hooks_are_named_at_the_start_of_a_test_run(fake):
    r = run(fake)
    first = r.stderr.splitlines()[0]
    assert first.startswith("retry-create.sh: test hooks in use") and "GCS_MINUTE_S" in first


def test_the_ssh_key_is_pushed_once_at_created_before_the_guard_and_the_copy(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-1")
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    wait_guard(r)
    pushes = [c for c in ssh_calls(fake) if c.endswith("--command=true")]
    assert len(pushes) == 1 and "--quiet" in pushes[0].split() and "--ssh-key-expiration=" in pushes[0]
    assert calls(fake).index(pushes[0]) < calls(fake).index(guard_sshs(fake)[0])
    log = retry_log(fake)
    assert log.index("KEY-PUSH") < log.index("GUARD-START")


def test_a_failed_key_push_does_not_stop_the_hand_off(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "KEY-PUSH-FAILED" in retry_log(fake)
    assert tokens(wait_guard(r)) == ["IDLE-DELETED us-central1-a"]


STEP0_LAPTOP = ('source ~/gcs-n51-session.env && gcloud compute ssh $VM --zone=$ZONE --quiet '
                '--ssh-key-expiration="$KEY_EXP" --command=\'cd gcs && { sudo bash runbook/00-safeguard.sh; '
                'echo "deadline=$(sudo cat /var/lib/gcs-runbook/deadline)"; echo "now=$(date +%s)"; '
                'sudo cat /run/systemd/shutdown/scheduled; } 2>&1 | tee -a ~/step0-safeguard.txt\'')


def test_the_readme_has_the_laptop_side_step0_command_and_its_command_reaches_the_vm_unexpanded(tmp_path):
    # M3: double quotes would run $(sudo cat ...) and $(date +%s) on the laptop, and record the laptop's values
    s0 = readme_section("Step 0: the auto-shutdown (first thing, and again after every reboot)")
    assert STEP0_LAPTOP in [ln.strip() for ln in s0.splitlines()]
    bindir, home = tmp_path / "bin", tmp_path / "home"
    bindir.mkdir()
    home.mkdir()
    _exe(bindir / "gcloud", '#!/bin/bash\nfor a in "$@"; do printf \'%s\\0\' "$a"; done > "$ARGS_FILE"\n')
    (home / "gcs-n51-session.env").write_text("ZONE=us-central1-a\nVM=gcs-n51\nKEY_EXP=2026-12-09T20:00:00Z\n")
    args_file = tmp_path / "args"
    subprocess.run(["bash", "-c", STEP0_LAPTOP], env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(home),
                                                       "ARGS_FILE": str(args_file)}, check=True, timeout=30)
    args = args_file.read_text().split("\0")[:-1]
    assert args[:5] == ["compute", "ssh", "gcs-n51", "--zone=us-central1-a", "--quiet"]
    assert "--ssh-key-expiration=2026-12-09T20:00:00Z" in args
    cmd = next(a for a in args if a.startswith("--command="))
    assert cmd == ('--command=cd gcs && { sudo bash runbook/00-safeguard.sh; '
                   'echo "deadline=$(sudo cat /var/lib/gcs-runbook/deadline)"; echo "now=$(date +%s)"; '
                   'sudo cat /run/systemd/shutdown/scheduled; } 2>&1 | tee -a ~/step0-safeguard.txt')


def test_the_readme_start_is_one_line_for_one_bash_call():
    sec = readme_section(RETRY_SECTION)
    starts = [ln.strip() for b in sec.split("```")[1::2] for ln in b.splitlines()
              if "bash runbook/retry-create.sh --in" in ln]
    want = (START_CD + '$(date -u +%Y%m%dT%H%M%SZ) && mkdir "$IN" && echo "IN=$IN" && caffeinate -is bash '
            'runbook/retry-create.sh --in "$IN" --every 15 --hours 8 --guard 20')
    assert starts == [want]
    assert subprocess.run(["bash", "-n", "-c", want], check=False).returncode == 0


def test_the_readme_documents_the_third_review_fixes():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    for text in ("WATCHDOG-TAKEOVER", "~/gcs-n51-watchdog-", "reparented to launchd at once", "SESSION-WATCH-START",
                 "VM-STOPPED-DISK-KEPT <zone>", "VM-GONE <zone>", "WATCH_PID", "~/gcs-n51-watch-", "KEY-PUSH",
                 "GCS_TEST_HOOKS=1", "up to 5 min", "up to 5 deletes over 10 min", "within one poll",
                 "the newest \"Owner's go\" heading", "between rounds", "about 62 min"):
        assert text in sec, text


def test_the_compute_log_dates_the_fallback_go_in_utc():
    log = (ROOT / "docs" / "compute-log.md").read_text()
    assert "2026-12-09 fallback widget answer" not in log
    assert "2026-12-08T19:30Z fallback widget answer" in log


def test_run_state_records_the_third_review_its_open_questions_and_the_rounded_heading_time():
    text = (ROOT / "specs" / "N5.1-realvm" / "RUN-STATE.md").read_text()
    assert "## Pre-run review of 3212e13 (2026-12-09)" in text
    sec = " ".join(text.split("## Pre-run review of 3212e13 (2026-12-09)")[1].split("\n## ")[0].split())
    assert "04:52" in sec and "04:55Z" in sec and "rounded" in sec
    assert "worst" in sec and "firewall" in sec
    # the two open questions are answered now (fourth review): no item is left awaiting an answer
    assert "awaiting answer" not in text
    flat = " ".join(text.split())
    # the owner's own words stay as given
    assert '"Yes, with guard (Recommended)"' in flat and "Worst case if it is wasted again: about $0.25." in flat


def test_the_laptop_session_is_lesson_l22():
    lessons = (ROOT / "docs" / "lessons.md").read_text()
    assert "## L-22" in lessons
    l22 = " ".join(lessons.split("## L-22")[1].split("\n## ")[0].split())
    for text in ("sleep", "process tree", "caffeinate", "watchdog", "newest", "double fork",
                 "tests/test_n51_retry.py"):
        assert text in l22, text


# ---- fourth pre-run review (4a3bce3): every kill point ends with one guard and a working watcher -------------------
# The reviewer's kill probes (SIGKILL the retry's ppid tree AND its process group at each stage), ported; fakes only.

KILL_ENV = {"GCS_MINUTE_S": "1", "GCS_GUARD_POLL_S": "1"}
STEP7_DISK = ('source ~/gcs-n51-session.env && if [ -n "${KEPT_DISK:-}" ]; then gcloud compute disks delete '
              '"$KEPT_DISK" --zone="$KEPT_DISK_ZONE" --quiet; fi')
STEP7_DISKS_LEFT = 'gcloud compute disks list --filter="name~^gcs-n51"'


def kill_tree_and_group(p: subprocess.Popen) -> None:
    """Stop the retry, walk its ppid tree, SIGKILL its whole process group, then every tree member."""
    os.kill(p.pid, signal.SIGSTOP)
    tree, todo = [p.pid], [p.pid]
    while todo:
        kids = subprocess.run(["pgrep", "-P", str(todo.pop())], capture_output=True, text=True,
                              check=False).stdout.split()
        tree += [int(k) for k in kids]
        todo += [int(k) for k in kids]
    os.killpg(p.pid, signal.SIGKILL)
    for q in tree:
        try:
            os.kill(q, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    p.communicate(timeout=20)


def guard_procs(fake) -> list[int]:
    """This test's idle guards that run (the guard's own bash; not a session watch)."""
    out = subprocess.run(["ps", "-A", "-o", "pid=,command="], capture_output=True, text=True, check=False).stdout
    ours = set(our_script_pids(fake))
    found = []
    for ln in out.splitlines():
        pid, _, cmd = ln.strip().partition(" ")
        if cmd.startswith(f"bash {GUARD} --zone ") and int(pid) in ours:
            found.append(int(pid))
    return found


def key_pushes(fake) -> list[str]:
    return [c for c in ssh_calls(fake) if c.endswith("--command=true")]


def watchdog_hands_over(fake, firewall_warning: bool) -> None:
    """After a kill at CREATED: the watchdog prints the CREATED line with the one guard, the session file names it, and
    the README's watcher, as written, waits on that guard and ends on its token."""
    wlog = watchdog_log(fake)
    wait_for(lambda: any(CREATED_RE.match(ln) for ln in wlog.read_text().splitlines()), timeout=30)
    m = next(CREATED_RE.match(ln) for ln in wlog.read_text().splitlines() if CREATED_RE.match(ln))
    pid, log = int(m.group(3)), Path(m.group(4))
    fake["pids"].append(pid)
    s = session_vals(fake)
    assert s.get("GUARD_PID") == str(pid) and s.get("GUARD_LOG") == str(log), s
    text = (fake["home"] / "gcs-n51-session.env").read_text()
    assert text.count("GUARD_PID=") == 1 and text.count("GUARD_LOG=") == 1, text
    assert len(guard_starts(fake)) == 1 and retry_log(fake).count("GUARD-START zone=") == 1, retry_log(fake)
    assert guard_procs(fake) == [pid]
    assert "GUARD-START us-central1-a" in log.read_text()
    assert ("FIREWALL-WARNING" in wlog.read_text()) is firewall_warning, wlog.read_text()
    assert len(creates(fake)) == 1 and len(key_pushes(fake)) == 1
    w = subprocess.Popen(["bash", "-c", watcher_command()], env={"PATH": "/usr/bin:/bin", "HOME": str(fake["home"])},
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(1.5)
        assert w.poll() is None, w.communicate()  # the guard runs and has no token: the watcher waits on it
        os.kill(pid, signal.SIGTERM)
        out, err = w.communicate(timeout=30)
    finally:
        if w.poll() is None:
            w.kill()
    assert w.returncode == 0 and "GUARD-ABORTED zone=us-central1-a" in out, out + err
    assert not (fake["home"] / ".gcs-n51-inflight").exists()


# MAJOR-1: a kill before GUARD-START or during the firewall re-check left no GUARD_PID or GUARD_LOG and no CREATED line

def test_a_kill_before_guard_start_ends_with_the_watchdogs_created_line_and_a_working_watcher(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    (fake["state"] / "caffeinate_delay").write_text("2")  # the guard is launched but has not logged GUARD-START
    p = start(fake, "--guard", "30", env=KILL_ENV)
    wait_for(lambda: guard_starts(fake), timeout=20)
    time.sleep(0.5)
    assert "GUARD-START" not in retry_log(fake)
    kill_tree_and_group(p)
    watchdog_hands_over(fake, firewall_warning=False)


def test_a_kill_during_the_firewall_recheck_ends_with_the_watchdogs_created_line_and_its_warning(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    (fake["state"] / "fw_hang").write_text("2")  # the start check answers; the check at CREATED hangs, and later ones
    p = start(fake, "--guard", "30", env={**KILL_ENV, "GCS_DESCRIBE_TIMEOUT_S": "3"})
    wait_for(lambda: "GUARD-LAUNCHED" in retry_log(fake), timeout=20)
    time.sleep(0.5)
    kill_tree_and_group(p)
    watchdog_hands_over(fake, firewall_warning=True)  # the cut-off check is not lost: it warns


def test_the_guard_writes_its_own_pid_and_log_to_the_session_file_at_guard_start(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    r = run(fake, "--guard", "30", env=KILL_ENV)
    assert r.returncode == 0, r.stdout + r.stderr
    m = created(r)
    text = (fake["home"] / "gcs-n51-session.env").read_text()
    assert text.count(f"GUARD_PID={m.group(3)}\n") == 1 and text.count(f"GUARD_LOG={m.group(4)}\n") == 1, text
    assert f"--guard-log {m.group(4)}" in guard_starts(fake)[0]
    assert "GUARD-SESSION zone=us-central1-a" in retry_log(fake)  # the guard's own line
    os.kill(int(m.group(3)), signal.SIGTERM)
    wait_guard(r)


def test_the_readme_never_reads_an_empty_guard_log_as_guard_aborted():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    for text in ("An empty `GUARD_LOG` or `GUARD_PID` is never `GUARD-ABORTED`", "~/.gcs-n51-created",
                 "the `GUARD-START` line in `~/gcs-n51-retry.log`", "ls ~/gcs-n51-guard-*.log",
                 "the guard appends its own GUARD_PID and GUARD_LOG to the session file at `GUARD-START`"):
        assert text in sec, text


# minor 1: the double-guard window (the guard forked, its pid not yet recorded)

def test_a_kill_between_the_guard_fork_and_its_pid_record_never_starts_a_second_guard(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    w = fake["bin"].parent / "wrap"
    w.mkdir()
    # the 2nd read of a gcs-retry-pid file (the guard's; the 1st is the watchdog's) is slowed: the kill lands there
    _exe(w / "head", '#!/bin/bash\ncase "$*" in *gcs-retry-pid*) n=$(cat "$GCS_FAKE_DIR/pidread.n" 2>/dev/null '
         '|| echo 0); n=$((n+1)); echo $n > "$GCS_FAKE_DIR/pidread.n"; if [ $n -eq 2 ]; then touch '
         '"$GCS_FAKE_DIR/pidread.slow"; sleep 4; fi ;; esac\nexec /usr/bin/head "$@"\n')
    p = start(fake, "--guard", "30", env={**KILL_ENV, "PATH": f"{w}:{fake['env']['PATH']}"})
    wait_for(lambda: (fake["state"] / "pidread.slow").exists(), timeout=20)
    kill_tree_and_group(p)
    watchdog_hands_over(fake, firewall_warning=False)
    assert "WATCHDOG-TAKEOVER" not in retry_log(fake)
    keys = set(re.findall(r"--ssh-key-expiration=(\S+)", "\n".join(ssh_calls(fake))))
    assert len(keys) == 1


# minor 2: a kill before the watchdog exists left a stale lock

def test_a_kill_during_the_first_firewall_check_leaves_no_stale_lock(fake):
    (fake["state"] / "fw_hang").write_text("1")
    p = start(fake, env=KILL_ENV)
    wait_for(lambda: (fake["state"] / "hang.pids").exists(), timeout=20)
    wpid = watchdog_pid(fake, timeout=5)  # it runs before the firewall check and the lock
    kill_tree_and_group(p)
    wait_for(lambda: not alive(wpid), timeout=20)
    assert not (fake["home"] / ".gcs-n51-retry.lock").exists()
    assert gate(fake) == "" and creates(fake) == []
    (fake["state"] / "fw_hang").unlink()
    r = run(fake)
    assert r.returncode == 6 and "lock" not in r.stderr, r.stdout + r.stderr  # the go unused, a rerun is allowed


# minor 5: on the CREATED-AFTER-ERROR path the VM may still be booting at the key push

@pytest.mark.parametrize("boot", ["late", "never", "plain-create"])
def test_created_after_error_waits_for_running_with_an_external_ip_before_the_key_push(boot, fake):
    plan(fake, "ok" if boot == "plain-create" else "network+here@1")
    if boot == "late":
        plan(fake, "PROVISIONING,", "STAGING,", "RUNNING,", "RUNNING,203.0.113.7", kind="boot")
    elif boot == "never":
        (fake["state"] / "boot_default").write_text("PROVISIONING,\n")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    t0 = time.monotonic()
    r = run(fake, env={"GCS_MINUTE_S": "1", "GCS_RETRY_PAUSE_S": "0.1"})
    assert r.returncode == 0, r.stdout + r.stderr
    c = calls(fake)
    reads = [i for i, x in enumerate(c) if x.startswith("compute instances describe ") and "natIP)" in x]
    push = c.index(key_pushes(fake)[0])
    if boot == "plain-create":
        assert reads == []  # only the CREATED-AFTER-ERROR path waits
    elif boot == "late":
        assert len(reads) == 4 and reads[-1] < push, c
        assert "VM-RUNNING zone=us-central1-a" in retry_log(fake)
    else:
        assert reads and reads[-1] < push and time.monotonic() - t0 >= 3  # 3 min, scaled
        assert "VM-NOT-RUNNING zone=us-central1-a" in retry_log(fake)
    assert "203.0.113.7" not in r.stdout + r.stderr + retry_log(fake)
    wait_guard(r)


# minor 6: the watchdog's wait checks that the pid still runs retry-create.sh

def test_the_watchdog_waits_only_while_its_pid_runs_retry_create(fake):
    other = subprocess.Popen(["sleep", "30"])
    try:
        t0 = time.monotonic()
        r = subprocess.run(["bash", str(SCRIPT), "--watchdog-for", str(other.pid), "--in", str(fake["in"])], cwd=ROOT,
                           env=fake["env"], capture_output=True, text=True, check=False, timeout=20)
        assert time.monotonic() - t0 < 10 and other.poll() is None
        assert r.returncode == 0 and "WATCHDOG-END" in r.stdout, r.stdout + r.stderr
        assert calls(fake) == []
    finally:
        other.kill()
        other.wait()


# MAJOR-2: the VM's own deletion (step 7, or the cap) shows STOPPING first: never taken for a stop

def stub_gcloud(tmp: Path, body: str) -> dict:
    stub = tmp / "stub"
    stub.mkdir(exist_ok=True)
    _exe(stub / "gcloud", "#!/bin/bash\nprintf '%s\\n' \"$*\" >> \"$GCS_FAKE_DIR/stub.log\"\n" + body)
    return stub


@pytest.mark.parametrize("why", ["step7", "cap"])
def test_the_session_watch_takes_a_stopping_vm_after_step7_or_the_cap_for_its_expected_deletion(why, fake, tmp_path):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    env = {"GCS_WATCH_POLL_S": "1"}
    if why == "cap":
        (fake["state"] / "ts").write_text(OLD_TS + "\n")  # made in 2020: its 4 h cap has passed
        env["GCS_CAP_S"] = "14400"
    pid, log = released(fake, run(fake, env=env))
    if why == "step7":  # step 7's delete line, as written: its delete begins and the VM shows STOPPING
        s7 = readme_section("Step 7: teardown (laptop)").split("```")[1].splitlines()
        line = next(ln.strip() for ln in s7 if "instances delete $VM" in ln)
        stub = stub_gcloud(tmp_path, 'echo STOPPING > "$GCS_FAKE_DIR/status"\n')
        subprocess.run(["bash", "-c", line], env={"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(fake["home"]),
                                                  "GCS_FAKE_DIR": str(fake["state"])}, check=True, timeout=30)
        assert "STEP7_AT" in session_vals(fake)
        assert (fake["state"] / "stub.log").read_text().startswith("compute instances delete gcs-n51 ")
    else:
        (fake["state"] / "status").write_text("STOPPING\n")
    wait_for(lambda: "VM-GONE-EXPECTED us-central1-a" in log.read_text(), timeout=10)
    time.sleep(2.5)  # two more polls: still no delete of its own, logged once
    assert deletes(fake) == [] and log.read_text().count("VM-GONE-EXPECTED") == 1 and alive(pid)
    (fake["state"] / "instances").unlink()  # the deletion completes
    wait_for(lambda: "VM-GONE us-central1-a" in log.read_text(), timeout=10)
    wait_for(lambda: not alive(pid), timeout=10)
    assert deletes(fake) == [] and "KEPT_DISK" not in session_vals(fake)


def test_step7_deletes_a_kept_disk_and_checks_no_gcs_n51_disk_is_left(fake, tmp_path):
    s7 = readme_section("Step 7: teardown (laptop)")
    block = [ln.strip() for ln in s7.split("```")[1].splitlines()]
    assert STEP7_DISK in block and STEP7_DISKS_LEFT in block
    assert block.index(STEP7_DISK) < block.index(STEP7_DISKS_LEFT)
    assert block.index(next(ln for ln in block if "instances delete $VM" in ln)) < block.index(STEP7_DISK)
    stub = stub_gcloud(tmp_path, "")
    env = {"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(fake["home"]), "GCS_FAKE_DIR": str(fake["state"])}
    sess = fake["home"] / "gcs-n51-session.env"
    sess.write_text("ZONE=us-east4-c\nVM=gcs-n51\n")  # no disk kept: nothing to delete
    subprocess.run(["bash", "-c", STEP7_DISK], env=env, check=True, timeout=30)
    assert not (fake["state"] / "stub.log").exists()
    sess.write_text("ZONE=us-east4-c\nVM=gcs-n51\nKEPT_DISK=gcs-n51\nKEPT_DISK_ZONE=us-east4-c\n")
    subprocess.run(["bash", "-c", STEP7_DISK], env=env, check=True, timeout=30)
    assert (fake["state"] / "stub.log").read_text() == "compute disks delete gcs-n51 --zone=us-east4-c --quiet\n"
    flat = " ".join(s7.split())
    # minor 7: what "was not found" means once the session watch or the cap deleted the VM
    assert "was not found" in flat and "VM-STOPPED-DISK-KEPT" in flat and "the cloud cap" in flat


def test_the_readme_documents_the_kept_disk_and_its_cost():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    for text in ("VM-STOPPED-DISK-KEPT <zone>", "--keep-disks=boot", "KEPT_DISK", "KEPT_DISK_ZONE",
                 "VM-GONE-EXPECTED <zone>", "STEP7_AT", "about $0.0137/h until step 7",
                 '"Keep its disk (Recommended)"', "only if needed and within the go"):
        assert text in sec, text
    assert "VM-STOPPED-DELETED" not in sec


def test_run_state_records_the_owners_answers_and_the_fourth_review():
    text = (ROOT / "specs" / "N5.1-realvm" / "RUN-STATE.md").read_text()
    flat = " ".join(text.split())
    for answer, option in (
            ("Yes, go stands (Recommended)", ("Same single session at the $2.90 cap, with the corrected worst case "
                                              "recorded. It starts only after the fixes get a READY review.")),
            ("Yes, that rule only (Recommended)", ("Only gcs-n51-ssh, only its source range, only during this "
                                                   "session. Recorded in the compute log and RUN-STATE.")),
            ("Keep its disk (Recommended)", ("Delete the VM but keep its disk, so the results can still be copied "
                                             "off. Step 7 then deletes the disk. Extra cost: pennies.")),
            ("Fix it first (Recommended)", None)):
        assert f'"{answer}"' in flat, answer
        if option:
            assert f'"{option}"' in flat, option
    assert "`gcloud compute firewall-rules update gcs-n51-ssh --source-ranges=<new IP>/32`" in flat
    heads = [ln for ln in text.splitlines() if ln.startswith("#") and "answer" in ln.lower()]
    assert heads and not any("Owner's go" in h for h in heads)  # never a go's identity (the script reads those)
    assert "## Pre-run review of 4a3bce3 (2026-12-09)" in text
    sec = " ".join(text.split("## Pre-run review of 4a3bce3 (2026-12-09)")[1].split("\n## ")[0].split())
    for text_ in ("MAJOR-1", "MAJOR-2", "--keep-disks=boot", "VM-GONE-EXPECTED", "Tests first", "$0.0137/h"):
        assert text_ in sec, text_


# ---- the second session lost unused (2026-12-09): the orchestrator's question check (L-24) ------------------------
# runbook/question-check.sh reads only the process table (a fake pgrep here, except one real-pgrep case that runs a
# harmless sleep under a fake script path) and ~/.gcs-n51-inflight (HOME is a temp folder). It calls no gcloud.

QCHECK = RB / "question-check.sh"
QCHECK_PATTERN = "runbook/(retry-create|idle-guard)[.]sh"
# The flag that makes pgrep print each match's full command line: -l with -f on macOS; procps pgrep (Linux, the CI
# runner) prints only the process name with -l and needs -a, which on macOS means "match the ancestors too" (L-26).
QCHECK_LIST = "-af" if os.uname().sysname == "Linux" else "-lf"
FAKE_PGREP_Q = r'''#!/bin/bash
printf '%s\n' "$*" >> "$QF/pgrep.log"
[ -e "$QF/pgrep.out" ] && cat "$QF/pgrep.out"
exit "$(cat "$QF/pgrep.rc" 2> /dev/null || echo 1)"
'''
FAKE_GCLOUD_Q = '#!/bin/bash\nprintf "%s\\n" "$*" >> "$QF/gcloud.log"\nexit 0\n'


@pytest.fixture()
def qfake(tmp_path):
    bindir, home = tmp_path / "bin", tmp_path / "home"
    bindir.mkdir()
    home.mkdir()
    for name, body in (("pgrep", FAKE_PGREP_Q), ("gcloud", FAKE_GCLOUD_Q)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(home), "QF": str(tmp_path)}
    return {"dir": tmp_path, "home": home, "env": env}


def qrun(qf, *args):
    return subprocess.run(["bash", str(QCHECK), *args], env=qf["env"], capture_output=True, text=True, check=False,
                          timeout=30)


def test_the_question_check_parses_runs_in_strict_mode_and_avoids_bash4_and_zsh_syntax():
    assert subprocess.run(["bash", "-n", str(QCHECK)], capture_output=True, check=False).returncode == 0
    live = [ln.strip() for ln in QCHECK.read_text().splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert live[0] == "set -euo pipefail"
    text = "\n".join(live)
    assert not re.search(r"set -[a-z]*x|set -o xtrace|bash -x", text)
    assert not re.search(r"\$[A-Za-z_][A-Za-z_0-9]*:[a-z]", text)
    for bash4 in ("declare -A", "mapfile", "readarray", "&>>", "|&", "coproc"):
        assert bash4 not in text, bash4
    # read-only: no gcloud, no file written, nothing stopped; and never the phrase the retry's pgrep looks for
    for word in ("gcloud", "kill", "rm ", "> \"", ">>", "touch", "compute instances create"):
        assert word not in text, word


def test_shellcheck_is_clean_on_the_question_check_when_installed():
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck not installed")
    r = subprocess.run(["shellcheck", "-s", "bash", str(QCHECK)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_question_check_says_questions_ok_when_nothing_runs_and_nothing_is_in_flight(qfake):
    r = qrun(qfake)
    assert r.returncode == 0 and r.stdout == "QUESTIONS-OK\n", r.stdout + r.stderr
    assert (qfake["dir"] / "pgrep.log").read_text() == f"{QCHECK_LIST} {QCHECK_PATTERN}\n"
    assert not (qfake["dir"] / "gcloud.log").exists()
    assert sorted(p.name for p in qfake["home"].iterdir()) == []  # it wrote nothing


@pytest.mark.parametrize("lines,kinds", [
    (["40445 bash runbook/retry-create.sh --in /Users/x/gcs-n51-in-1 --every 15 --hours 8 --guard 20"], "retry"),
    (["40471 bash runbook/retry-create.sh --watchdog-for 40445"], "watchdog"),
    (["42861 bash /Users/x/AI Inference/gpu-cluster-scheduler/runbook/idle-guard.sh --zone us-west1-c --vm gcs-n51"],
     "guard"),
    (["43001 bash /Users/x/repo/runbook/idle-guard.sh --session-watch --zone us-west1-c --vm gcs-n51"],
     "session-watch"),
    (["40444 caffeinate -is bash runbook/retry-create.sh --in /Users/x/in", "40445 bash runbook/retry-create.sh --in /Users/x/in",
      "42861 bash /r/runbook/idle-guard.sh --zone z --vm gcs-n51"], "retry,guard"),
], ids=["retry", "watchdog", "guard", "session-watch", "mixed"])
def test_the_question_check_says_question_free_while_any_paid_helper_runs(qfake, lines, kinds):
    (qfake["dir"] / "pgrep.out").write_text("\n".join(lines) + "\n")
    (qfake["dir"] / "pgrep.rc").write_text("0")
    r = qrun(qfake)
    pids = " ".join(ln.split()[0] for ln in lines)
    assert r.returncode == 3 and r.stdout == f"QUESTION-FREE running={kinds} pids={pids}\n", r.stdout + r.stderr
    assert "/Users/x" not in r.stdout + r.stderr and "--zone" not in r.stdout  # pids and kinds only


def test_the_question_check_says_question_free_while_a_create_may_be_in_flight(qfake):
    (qfake["home"] / ".gcs-n51-inflight").write_text("ZONE=us-west1-c\n")
    r = qrun(qfake)
    assert r.returncode == 3 and r.stdout == "QUESTION-FREE inflight\n", r.stdout + r.stderr
    assert (qfake["home"] / ".gcs-n51-inflight").read_text() == "ZONE=us-west1-c\n"  # untouched


@pytest.mark.parametrize("rc", ["2", "3", "127"])
def test_the_question_check_fails_closed_when_pgrep_cannot_answer(qfake, rc):
    (qfake["dir"] / "pgrep.rc").write_text(rc)
    r = qrun(qfake)
    assert r.returncode == 3 and r.stdout == f"QUESTION-FREE pgrep-failed exit={rc}\n", r.stdout + r.stderr


def test_the_question_check_refuses_arguments(qfake):
    r = qrun(qfake, "--force")
    assert r.returncode == 2 and "usage" in r.stderr and not (qfake["dir"] / "pgrep.log").exists()


def test_the_question_check_sees_a_real_process_named_like_the_guard(tmp_path):
    """The real pgrep -lf (macOS: extended regex, full argument list) matches the helpers' command lines."""
    if shutil.which("pgrep") is None:
        pytest.skip("pgrep not installed")
    fake_rb = tmp_path / "x" / "runbook"
    fake_rb.mkdir(parents=True)
    (fake_rb / "idle-guard.sh").write_text("sleep 30\n")
    home = tmp_path / "home"
    home.mkdir()
    proc = subprocess.Popen(["bash", str(fake_rb / "idle-guard.sh"), "--zone", "z"], start_new_session=True)
    try:
        time.sleep(0.3)
        r = subprocess.run(["bash", str(QCHECK)], env={**os.environ, "HOME": str(home)}, capture_output=True,
                           text=True, check=False, timeout=30)
        assert r.returncode == 3 and r.stdout.startswith("QUESTION-FREE running="), r.stdout + r.stderr
        assert "guard" in r.stdout and str(proc.pid) in r.stdout.split("pids=")[1].split()
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def test_the_readme_has_the_orchestrators_question_check_before_any_widget():
    sec = " ".join(readme_section(RETRY_SECTION).split())
    for text in ("bash runbook/question-check.sh", "QUESTION-FREE", "QUESTIONS-OK",
                 "including a follow-up to a question the owner asked for", "plain text",
                 "second session was lost this way (L-24)"):
        assert text in sec, text


def test_the_lost_second_session_is_lesson_l24():
    lessons = (ROOT / "docs" / "lessons.md").read_text()
    assert "## L-24" in lessons
    l24 = " ".join(lessons.split("## L-24")[1].split("\n## ")[0].split())
    for text in ("2026-12-09", "us-west1-c", "IDLE-DELETED", "question widget", "follow-up", "plain text",
                 "runbook/question-check.sh", "tests/test_n51_retry.py", "Follow-up", "PreToolUse"):
        assert text in l24, text


SECOND_NOLANDING = "realvm-gcp-g2-standard-4-20261209T183248Z-nolanding"
THIRD_RUN = "realvm-gcp-g2-standard-4-20261210T084152Z"


def test_the_second_session_is_logged_and_both_cap_counters_count_every_paid_row():
    """The nolanding row of 2026-12-09 is in the compute log, its hours and cost are plain numbers (creationTimestamp
    to the delete's end at us-west1's D-27 rate), and the landing tool's and the GC-05 contract test's cap sums both
    read every realvm- row: a cost that is not a plain number is never left out of the $10."""
    import importlib.util
    import sys
    from datetime import datetime

    from gcs import landvm

    spec = importlib.util.spec_from_file_location("n51_real_run", ROOT / "tests" / "test_n51_real_run.py")
    contract = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("n51_real_run", contract)
    spec.loader.exec_module(contract)

    rows = landvm.compute_log_rows(ROOT)
    assert rows == contract.compute_log_rows(ROOT)
    mine = [r for r in rows if r[6] == SECOND_NOLANDING]
    assert len(mine) == 1
    cost = landvm.session_cost(datetime.fromisoformat("2026-12-09T10:32:48.805-08:00"),
                               datetime.fromisoformat("2026-12-09T18:54:41+00:00"), "us-west1")
    assert (mine[0][3], mine[0][4]) == (f"{cost['row_hours']:.2f}", f"{cost['usd']:.2f}") == ("0.36", "0.26")
    paid = [r for r in rows if "realvm-" in r[6]]
    for r in paid:
        assert float(r[3]) >= 0 and float(r[4]) >= 0, r  # both counters do float(cell); a ValueError is the bug
    third = [r for r in rows if r[6] == THIRD_RUN]  # the third session, landed (README step 8)
    assert len(third) == 1
    cost3 = landvm.session_cost(datetime.fromisoformat("2026-12-10T00:13:59.727-08:00"),
                                datetime.fromisoformat("2026-12-10T09:15:46+00:00"), "us-central1")
    assert (third[0][3], third[0][4]) == (f"{cost3['row_hours']:.2f}", f"{cost3['usd']:.2f}") == ("1.03", "0.75")
    total = round(sum(float(r[4]) for r in paid), 2)
    assert total == round(2.90 + 0.26 + 0.75, 2) == 3.91 and total <= contract.CAP_USD == landvm.REPO_CAP_USD == 10.0


def test_run_state_records_the_second_session_lost_unused_and_the_used_go():
    text = (ROOT / "specs" / "N5.1-realvm" / "RUN-STATE.md").read_text()
    assert "## Second session: retry started (2026-12-09T15:50Z)" in text
    assert "## Second session: lost unused (2026-12-09)" in text
    sec = " ".join(text.split("## Second session: lost unused (2026-12-09)")[1].split("\n## ")[0].split())
    for text_ in ("us-west1-c", "2026-12-09T10:32:48.805-08:00", "IDLE-DELETED", "GUARD-EXIT code=4",
                  "--delete-disks=all", "orchestrator", "question widget", "against the owner's condition",
                  "used up", "new \"Owner's go\" heading", SECOND_NOLANDING, "$0.26", "$3.16", "$6.84",
                  "gcs-n51-net", "gcs-n51-ssh", "subnets", "free", "2026-12-10T02:32:57Z"):
        assert text_ in sec, text_
    # the used go keeps its stamped heading, and every go heading carries a stamp the script can read
    heads = re.findall(r"^#{1,6} .*Owner's go.*$", text, flags=re.MULTILINE)
    assert any(h.endswith("(2026-12-09T05:00Z)") for h in heads), heads
    assert all(re.search(r"\(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z\)$", h) for h in heads), heads


def test_the_readme_failures_and_fixes_has_both_lost_sessions():
    sec = readme_section("Failures and fixes")
    assert "Empty until the run" not in sec
    for text in ("2026-12-08", "2026-12-09", "IDLE-DELETED", "question widget", "L-19", "L-24",
                 "runbook/question-check.sh"):
        assert text in sec, text


# ---- portability: the laptop is macOS (BSD date, BSD pgrep), the CI runner Linux (uutils date, procps pgrep) -------
# CI run 48762713084 (L-26): `date -v` and `date -j -f` are BSD-only, so on the runner every create ended as
# CREATED-UNGUARDED and every stamp read came back empty. The BSD forms stay what the laptop runs; the others must give
# the same answers and refuse what the BSD forms refuse.

def _stamp_helpers(script: Path) -> str:
    text = script.read_text()
    probe = re.search(r"^BSD_DATE=0\nif date -j -f %s 0 \+%s > /dev/null 2>&1; then BSD_DATE=1; fi\n", text, re.MULTILINE)
    assert probe, f"{script.name} has no BSD-date probe"
    funcs = [re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.MULTILINE | re.DOTALL) for name in ("utc_epoch", "ts_epoch")]
    assert all(funcs), f"{script.name} lacks utc_epoch or ts_epoch"
    return probe.group(0) + "".join(f.group(0) for f in funcs)


def _call(script: Path, fn: str, *args: str) -> str:
    r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + _stamp_helpers(script) + f'{fn} "$@"', "_", *args],
                       capture_output=True, text=True, check=False, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_both_scripts_carry_the_same_stamp_helpers():
    assert _stamp_helpers(SCRIPT) == _stamp_helpers(GUARD)


@pytest.mark.parametrize("script", [SCRIPT, GUARD], ids=["retry", "guard"])
def test_the_stamp_reads_give_the_true_epoch_and_refuse_a_bad_stamp_on_this_platform(script):
    utc = lambda y, mo, d, h, mi, s: str(calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0)))
    assert _call(script, "ts_epoch", TS) == utc(2026, 12, 9, 13, 10, 0)  # -08:00
    assert _call(script, "ts_epoch", "2026-12-09T05:10:00.000+05:30") == utc(2026, 12, 8, 23, 40, 0)
    assert _call(script, "ts_epoch", "2026-12-09T05:10:00Z") == utc(2026, 12, 9, 5, 10, 0)
    assert _call(script, "utc_epoch", "%Y-%m-%dT%H:%M:%SZ", "2026-12-09T20:00:00Z") == utc(2026, 12, 9, 20, 0, 0)
    # unreadable is empty, never "now" or midnight (GNU and uutils `date -d ''` give today's midnight)
    for bad in ("", "yesterday", "2026-12-09T05:10:00", "2026-13-09T05:10:00.000-08:00", "now"):
        assert _call(script, "ts_epoch", bad) == "", bad
    for bad in ("", "yesterday", "2026-12-09T20:00:00", "2026-13-09T20:00:00Z", "@0", "now"):
        assert _call(script, "utc_epoch", "%Y-%m-%dT%H:%M:%SZ", bad) == "", bad
    assert _call(script, "utc_epoch", "%s", "0") == ""  # only the two stamp formats the scripts read


def test_the_bsd_forms_are_what_the_laptop_runs():
    text = SCRIPT.read_text()
    branch = re.search(r'if \[ "\$BSD_DATE" = 1 \]; then\n\s*KEY_EXP="\$\(date -u -v\+8H \+%Y-%m-%dT%H:%M:%SZ\)"\n'
                       r'\s*else\n\s*KEY_EXP="\$\(date -u -d "@\$\(\(\$\(date \+%s\) \+ 8 \* 3600\)\)" '
                       r'\+%Y-%m-%dT%H:%M:%SZ\)"\n\s*fi\n', text)
    assert branch, "KEY_EXP: the README's BSD line when BSD_DATE=1, else the same time with date -d"
    if os.uname().sysname == "Darwin":
        r = subprocess.run(["bash", "-c", _stamp_helpers(SCRIPT) + 'echo "$BSD_DATE"'], capture_output=True,
                           text=True, check=True, timeout=30)
        assert r.stdout.strip() == "1", "on macOS the BSD forms must run"
