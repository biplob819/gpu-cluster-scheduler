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
GO_DATE = "2026-12-09"
D27_ZONES = ["us-central1-a", "us-central1-b", "us-central1-c", "us-east4-a", "us-east4-c", "us-east1-b",
             "us-east1-c", "us-east1-d", "us-west1-a", "us-west1-b", "us-west1-c"]
CAP_FLAGS = ["--max-run-duration=4h", "--instance-termination-action=DELETE", "--no-restart-on-failure",
             "--maintenance-policy=TERMINATE", "--no-service-account", "--no-scopes", "--boot-disk-auto-delete"]
TERMINAL = ("GUARD-RELEASED", "IDLE-DELETED", "GONE", "GUARD-REFUSED", "GUARD-DELETE-FAILED", "GUARD-ABORTED")
B2_RULE = ("Any `CREATED` uses the owner's one-session go, whatever follows. `IDLE-DELETED` (about $0.25, at most "
           "about $0.30) is that session, wasted. Log it with step 7's nolanding row, still run step 7's cleanup, and "
           "do not run the script again without a new go recorded in RUN-STATE. The same applies to any guard exit "
           "after CREATED.")
CREATED_RE = re.compile(r"^CREATED (\S+) IN=(\S+) GUARD-PID=(\d+) GUARD-LOG=(\S+)$")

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
case "$*" in
  "compute instances list "*)
    if [ -e "$F/appear_after" ]; then
      left=$(($(cat "$F/appear_after") - 1))
      if [ "$left" -le 0 ]; then mv "$F/appear_line" "$F/instances"; rm -f "$F/appear_after"; else echo "$left" > "$F/appear_after"; fi
    fi
    cat "$F/instances" 2> /dev/null; echo "Listed 0 items." >&2; exit 0 ;;
  "compute operations list "*) cat "$F/operations" 2> /dev/null; exit 0 ;;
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
      ok)
        printf 'gcs-n51\t%s\t%s\n' "$zone" "$(cat "$F/ts")" > "$F/instances"
        echo "Created [https://www.googleapis.com/compute/v1/projects/p/zones/$zone/instances/gcs-n51]."
        exit 0 ;;
      *) sed "s/@Z@/$zone/g" "$F/msg_$msg" >&2; exit 1 ;;
    esac ;;
  "compute instances describe "*)
    case "$*" in
      *"value(creationTimestamp)"*)  # by default the first read is the one saved at CREATED; ts_now answers later
        n="$(count tsread)"
        case "$(pick tsread "$n" default)" in
          ts) cat "$F/ts" ;;
          now) cat "$F/ts_now" ;;
          empty) ;;
          fail) echo "ERROR: (gcloud.compute.instances.describe) Could not fetch resource: - Internal error" >&2; exit 1 ;;
          gone) printf "ERROR: (gcloud.compute.instances.describe) Could not fetch resource:\n - The resource 'projects/p/zones/%s/instances/gcs-n51' was not found\n" "$zone" >&2; exit 1 ;;
          *) if [ "$n" -gt 1 ] && [ -e "$F/ts_now" ]; then cat "$F/ts_now"; else cat "$F/ts"; fi ;;
        esac
        exit 0 ;;
      *"--format=yaml("*)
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

FAKE_CAFFEINATE = r'''#!/bin/bash
printf '%s\n' "$*" >> "$GCS_FAKE_DIR/caffeinate.log"
if [ -e "$GCS_FAKE_DIR/caffeinate_broken" ]; then echo "caffeinate: broken" >&2; exit 127; fi
while [ $# -gt 0 ]; do case "$1" in -*) shift ;; *) break ;; esac; done
exec "$@"
'''

RUN_STATE = f"""# N5.1 run state

## Owner's go for a fallback region (2026-12-08)
- one session.

## Owner's go for a second session ({GO_DATE}, about 05:00Z)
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
    (state / "ts").write_text(TS + "\n")
    for name, msg in {**STOCKOUTS, **ERRORS}.items():
        (state / f"msg_{name}").write_text(msg + "\n")
    run_state = tmp_path / "RUN-STATE.md"
    run_state.write_text(RUN_STATE)
    env = {"PATH": f"{bindir}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(home), "GCS_FAKE_DIR": str(state),
           "TMPDIR": str(tmp_path), "GCS_MINUTE_S": "0", "GCS_GUARD_POLL_S": "0", "GCS_SSH_TIMEOUT_S": "10",
           "GCS_RETRY_PAUSE_S": "0", "GCS_DELETE_PAUSE_S": "0", "GCS_RUN_STATE": str(run_state)}
    f = {"state": state, "home": home, "in": inc, "env": env, "bin": bindir, "run_state": run_state, "pids": []}
    yield f
    for pid in f["pids"]:  # never leave a guard behind a failed test
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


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
                                        "[--guard MIN] [--new-go YYYY-MM-DD]")
    for args in ([], ["--in", str(fake["in"]), "--every", "0"], ["--in", str(fake["in"]), "--guard", "x"],
                 ["--in", str(fake["in"]), "--hours", "-1"], ["--in", str(fake["in"] / "missing")],
                 ["--in", str(fake["in"]), "--bogus"], ["--in", str(fake["in"]), "--new-go", "2026-12-9"],
                 ["--in", str(fake["in"]), "--new-go", "tomorrow"]):
        r = subprocess.run(["bash", str(SCRIPT), *args], env=fake["env"], capture_output=True, text=True, check=False)
        assert r.returncode == 2, args
    assert calls(fake) == []


def test_a_folder_that_is_not_empty_is_refused_so_a_launch_record_is_never_overwritten(fake):
    (fake["in"] / "launch-check.yaml").write_text("creationTimestamp: 'old'\n")
    r = run(fake)
    assert r.returncode == 2 and "not empty" in r.stderr
    assert calls(fake) == []


def test_the_suite_is_hermetic_every_tool_that_reaches_out_is_a_fake(fake):
    for tool in ("gcloud", "pgrep", "caffeinate"):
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


@pytest.mark.parametrize("kind", sorted(ERRORS))
def test_any_other_create_error_stops_the_retry(kind, fake):
    plan(fake, kind)
    r = run(fake)
    assert r.returncode == 1, r.stdout + r.stderr
    assert created_zones(fake) == ["us-central1-a"]
    assert "STOPPED" in r.stderr and deletes(fake) == []
    assert not any(CREATED_RE.match(ln) for ln in lines(r))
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
    assert deletes(fake) == [] and not (fake["state"] / "caffeinate.log").exists()


def test_an_old_vm_in_the_zone_after_a_create_error_is_not_taken(fake):
    plan(fake, "network+old@1")
    r = run(fake)
    assert r.returncode == 1 and not any(CREATED_RE.match(ln) for ln in lines(r))
    assert not (fake["state"] / "caffeinate.log").exists()


def test_after_a_create_error_it_polls_for_two_minutes_while_an_insert_is_pending(fake):
    plan(fake, "network+pending")
    t0 = time.monotonic()
    r = run(fake, env={"GCS_MINUTE_S": "2", "GCS_RETRY_PAUSE_S": "0.2"})
    took = time.monotonic() - t0
    assert r.returncode == 1, r.stdout + r.stderr
    assert took >= 4  # 2 min, scaled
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
    caf = (fake["state"] / "caffeinate.log").read_text().splitlines()
    assert len(caf) == 1
    assert caf[0].startswith(f"-is bash {GUARD} --zone ")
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
    assert session == ("ZONE=us-central1-b\nVM=gcs-n51\nREGION=us-central1\nSUBNET=gcs-n51-subnet\n"
                       f"KEY_EXP={key_exp}\n")
    out = subprocess.run(["bash", "-c", '. ~/gcs-n51-session.env; echo "$ZONE $VM $REGION $SUBNET $KEY_EXP"'],
                         env={"PATH": "/usr/bin:/bin", "HOME": str(fake["home"])}, capture_output=True, text=True,
                         check=True).stdout
    assert out == f"us-central1-b gcs-n51 us-central1 gcs-n51-subnet {key_exp}\n"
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


def test_an_unreadable_creation_timestamp_after_5_tries_still_starts_the_guard_which_will_not_delete(fake):
    plan(fake, "ok")
    plan(fake, *(["fail"] * 5), kind="tsread")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "creationTimestamp" in r.stderr
    assert tokens(wait_guard(r)) == ["GUARD-REFUSED us-central1-a"]
    assert deletes(fake) == []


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


def test_new_go_needs_an_owners_go_heading_in_run_state_with_that_date(fake):
    (fake["home"] / ".gcs-n51-created").write_text(f"ZONE=us-central1-b\nCREATED={TS}\nGO={GO_DATE}\n")
    r = run(fake, "--new-go", "2026-12-10")
    assert r.returncode == 3, r.stdout + r.stderr
    assert "RUN-STATE" in r.stderr and calls(fake) == []
    with fake["run_state"].open("a") as fh:  # a date in the text but not in an "Owner's go" heading
        fh.write("\n## Notes (2026-12-10)\n- Owner's go 2026-12-10 is not a heading here.\n")
    assert run(fake, "--new-go", "2026-12-10").returncode == 3 and calls(fake) == []


def test_new_go_must_be_newer_than_the_go_in_the_file(fake):
    (fake["home"] / ".gcs-n51-created").write_text(f"ZONE=us-central1-b\nCREATED={TS}\nGO={GO_DATE}\n")
    r = run(fake, "--new-go", GO_DATE)  # the heading exists, but it is the go already used
    assert r.returncode == 3, r.stdout + r.stderr
    assert "newer" in r.stderr and calls(fake) == []
    r = run(fake, "--new-go", "2026-12-08")
    assert r.returncode == 3 and calls(fake) == []


def test_a_newer_recorded_go_lets_it_run_and_is_written_at_the_next_created(fake):
    (fake["home"] / ".gcs-n51-created").write_text(f"ZONE=us-central1-b\nCREATED={TS}\nGO={GO_DATE}\n")
    with fake["run_state"].open("a") as fh:
        fh.write("\n## Owner's go for a third session (2026-12-10, about 09:00Z)\n- one more.\n")
    r = run(fake, "--new-go", "2026-12-10")
    assert r.returncode == 6, r.stdout + r.stderr  # it ran; every zone was out
    assert len(creates(fake)) == 11
    plan(fake, "ok")
    (fake["state"] / "create.n").unlink()
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake, "--new-go", "2026-12-10")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "GO=2026-12-10\n" in (fake["home"] / ".gcs-n51-created").read_text()
    wait_guard(r)
    (fake["in"] / "launch-check.yaml").unlink()
    r = run(fake, "--new-go", "2026-12-10")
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
    ssh = ssh_calls(fake)[0]
    assert "--quiet" in ssh.split() and "--zone=us-central1-a" in ssh and f"test -f {MARKER}" in ssh


def test_guard_refuses_to_delete_a_vm_with_a_different_creation_timestamp(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("fail")
    (fake["state"] / "ts_now").write_text("2026-12-09T06:00:00.000-08:00\n")  # another gcs-n51 took the name
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["GUARD-REFUSED us-central1-a"]
    assert deletes(fake) == [] and guard_exit(fake) == 5
    assert "GUARD-REFUSED" in retry_log(fake)


def test_guard_retries_the_describe_up_to_5_times_then_refuses(fake):
    plan(fake, "ok")
    plan(fake, "ts", *(["fail"] * 5), kind="tsread")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["GUARD-REFUSED us-central1-a"]
    assert len(ts_reads(fake)) == 6 and deletes(fake) == []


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


def test_guard_reports_delete_failed_after_3_tries(fake):
    plan(fake, "ok")
    plan(fake, "fail", "fail", "fail", "fail", kind="delete")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert tokens(wait_guard(r)) == ["GUARD-DELETE-FAILED us-central1-a"]
    assert len(deletes(fake)) == 3 and guard_exit(fake) == 1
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
                     "compute instances describe", "compute ssh gcs-n51", "compute instances delete"}, verbs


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
                 "run_in_background", "nohup caffeinate -is", "LAUNCH-CHECK-OK", "LAUNCH-CHECK-WRONG",
                 "~/.gcs-n51-created", "--new-go <YYYY-MM-DD>",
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
    assert "the laptop stays open and on power until the guard ends" in sec
    assert "about $0.25, at most about $0.30" in sec
    assert "No concurrent command line may contain the literal phrase" in sec and "[c]reate" in sec
    assert "before stopping first-boot apt jobs or waiting on cloud-init" in sec
    assert "right after extracting" in sec
    assert "must not be sourced before then" in sec and "overwritten at `CREATED`" in sec
    assert "'QUOTA_EXCEEDED|[Qq]uota.*exceeded'" in sec
    assert '--ssh-key-expiration="$KEY_EXP"' in sec and 'KEY_EXP="$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ)"' in sec
    assert "'QUOTA_EXCEEDED|[Qq]uota.*exceeded'" in SCRIPT.read_text()
    assert "about $0.25, not" not in sec


def watcher_command() -> str:
    sec = readme_section(RETRY_SECTION)
    return next(ln.strip() for ln in sec.splitlines() if ln.strip().startswith("until "))


def test_the_readme_watcher_exits_on_every_terminal_token(tmp_path):
    cmd = watcher_command()
    assert "compute instances create" not in cmd
    keeper = subprocess.Popen(["sleep", "60"])
    try:
        for tok in TERMINAL:
            log = tmp_path / f"{tok}.log"
            log.write_text("==> idle guard: 20 min\n==> guard: marker absent\n")
            p = subprocess.Popen(["bash", "-c", cmd], env={"PATH": "/usr/bin:/bin", "GUARD_LOG": str(log),
                                                         "GUARD_PID": str(keeper.pid)},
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
    p = subprocess.Popen(["bash", "-c", cmd], env={"PATH": "/usr/bin:/bin", "GUARD_LOG": str(log),
                                                 "GUARD_PID": str(keeper.pid)}, stdout=subprocess.PIPE, text=True)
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
