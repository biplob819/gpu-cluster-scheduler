"""N5.1: the laptop capacity retry and its idle guard (runbook/retry-create.sh; L-19), against a fake gcloud.

The fake `gcloud` is the only gcloud on PATH: it logs every call and answers from files in a state folder, so no test
can reach the real project. Its `compute ssh` runs the guard's --command with bash, the VM's marker path mapped into
the state folder, so the guard's shell logic is tested as written. Time is scaled with GCS_MINUTE_S (seconds per
minute) so a 2-minute guard takes 2 s here.
"""
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RB = ROOT / "runbook"
SCRIPT = RB / "retry-create.sh"
MARKER = "/var/lib/gcs-runbook/deadline"
TS = "2026-12-09T05:10:00.000-08:00"
D27_ZONES = ["us-central1-a", "us-central1-b", "us-central1-c", "us-east4-a", "us-east4-c", "us-east1-b",
             "us-east1-c", "us-east1-d", "us-west1-a", "us-west1-b", "us-west1-c"]
CAP_FLAGS = ["--max-run-duration=4h", "--instance-termination-action=DELETE", "--no-restart-on-failure",
             "--maintenance-policy=TERMINATE", "--no-service-account", "--no-scopes", "--boot-disk-auto-delete"]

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
    "exists": "ERROR: (gcloud.compute.instances.create) The resource 'projects/p/zones/@Z@/instances/gcs-n51' "
              "already exists",
    "network": "ERROR: gcloud crashed (ConnectionError): connection reset by peer",
}

FAKE_GCLOUD = r'''#!/bin/bash
F="$GCS_FAKE_DIR"
printf '%s\n' "$*" >> "$F/calls.log"
zone="" cmd=""
for a in "$@"; do
  case "$a" in --zone=*) zone="${a#--zone=}" ;; --command=*) cmd="${a#--command=}" ;; esac
done
count() { local n; n="$(cat "$F/$1.n" 2> /dev/null || echo 0)"; n=$((n + 1)); echo "$n" > "$F/$1.n"; echo "$n"; }
case "$*" in
  "compute instances list "*) cat "$F/instances" 2> /dev/null; echo "Listed 0 items." >&2; exit 0 ;;
  "compute operations list "*) cat "$F/operations" 2> /dev/null; exit 0 ;;
  "compute instances create "*)
    n="$(count create)"
    outcome="$(sed -n "${n}p" "$F/create_plan" 2> /dev/null)"
    [ -n "$outcome" ] || outcome=stockout
    case "$outcome" in
      ok)
        printf 'gcs-n51\t%s\n' "$zone" > "$F/instances"
        echo "Created [https://www.googleapis.com/compute/v1/projects/p/zones/$zone/instances/gcs-n51]."
        exit 0 ;;
      *) sed "s/@Z@/$zone/g" "$F/msg_$outcome" >&2; exit 1 ;;
    esac ;;
  "compute instances describe "*)
    case "$*" in
      *"value(creationTimestamp)"*)  # the first read is the one saved at CREATED; ts_now answers later reads
        n="$(count tsread)"
        if [ "$n" -gt 1 ] && [ -e "$F/ts_now" ]; then cat "$F/ts_now"; else cat "$F/ts"; fi
        exit 0 ;;
      *"--format=yaml("*)
        printf "creationTimestamp: '%s'\n" "$(cat "$F/ts")"
        printf 'machineType: https://www.googleapis.com/compute/v1/projects/p/zones/%s/machineTypes/g2-standard-4\n' "$zone"
        printf "scheduling:\n  automaticRestart: false\n  instanceTerminationAction: DELETE\n"
        printf "  maxRunDuration:\n    seconds: '14400'\n  onHostMaintenance: TERMINATE\n  provisioningModel: STANDARD\n"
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
  "compute instances delete "*) rm -f "$F/instances"; echo "Deleted [gcs-n51]."; exit 0 ;;
esac
echo "fake gcloud: unexpected call: $*" >&2
exit 99
'''.replace("$MARKER", MARKER)


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def fake(tmp_path):
    bindir, state, home, inc = tmp_path / "bin", tmp_path / "state", tmp_path / "home", tmp_path / "in"
    for d in (bindir, state, home, inc):
        d.mkdir()
    _exe(bindir / "gcloud", FAKE_GCLOUD)
    (state / "ts").write_text(TS + "\n")
    for name, msg in {**STOCKOUTS, **ERRORS}.items():
        (state / f"msg_{name}").write_text(msg + "\n")
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(home), "GCS_FAKE_DIR": str(state),
           "TMPDIR": str(tmp_path), "GCS_MINUTE_S": "0", "GCS_GUARD_POLL_S": "0", "GCS_SSH_TIMEOUT_S": "10"}
    return {"state": state, "home": home, "in": inc, "env": env}


def plan(fake, *outcomes: str) -> None:
    (fake["state"] / "create_plan").write_text("".join(o + "\n" for o in outcomes))


def run(fake, *args: str, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    argv = ["bash", str(SCRIPT), "--in", str(fake["in"]), *args]
    return subprocess.run(argv, cwd=ROOT, env={**fake["env"], **(env or {})}, capture_output=True, text=True,
                          check=False, timeout=timeout)


def calls(fake) -> list[str]:
    log = fake["state"] / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def creates(fake) -> list[str]:
    return [c for c in calls(fake) if c.startswith("compute instances create ")]


def created_zones(fake) -> list[str]:
    return [re.search(r"--zone=(\S+)", c).group(1) for c in creates(fake)]


def deletes(fake) -> list[str]:
    return [c for c in calls(fake) if c.startswith("compute instances delete ")]


def lines(r: subprocess.CompletedProcess) -> list[str]:
    return r.stdout.splitlines()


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


# ---- the script itself ------------------------------------------------------------------------------------------

def test_the_script_parses_runs_in_strict_mode_and_never_traces():
    assert subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, check=False).returncode == 0
    live = [ln.strip() for ln in SCRIPT.read_text().splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert live[0] == "set -euo pipefail"
    assert not re.search(r"set -[a-z]*x|set -o xtrace|bash -x", "\n".join(live))


def test_shellcheck_is_clean_on_the_retry_script_when_installed():
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck not installed")
    r = subprocess.run(["shellcheck", "-s", "bash", str(SCRIPT)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr


def test_usage_is_printed_and_bad_arguments_are_refused(fake):
    r = subprocess.run(["bash", str(SCRIPT), "--help"], env=fake["env"], capture_output=True, text=True, check=False)
    assert r.returncode == 2
    assert r.stderr.splitlines()[0] == ("usage: bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] "
                                        "[--guard MIN]")
    for args in ([], ["--in", str(fake["in"]), "--every", "0"], ["--in", str(fake["in"]), "--guard", "x"],
                 ["--in", str(fake["in"]), "--hours", "-1"], ["--in", str(fake["in"] / "missing")],
                 ["--in", str(fake["in"]), "--bogus"]):
        r = subprocess.run(["bash", str(SCRIPT), *args], env=fake["env"], capture_output=True, text=True, check=False)
        assert r.returncode == 2, args
    assert calls(fake) == []


def test_a_folder_that_is_not_empty_is_refused_so_a_launch_record_is_never_overwritten(fake):
    (fake["in"] / "launch-check.yaml").write_text("creationTimestamp: 'old'\n")
    r = run(fake)
    assert r.returncode == 2 and "not empty" in r.stderr
    assert calls(fake) == []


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
    assert "CREATED us-central1-c" in lines(r)


def test_a_round_that_finds_nothing_waits_and_starts_again_at_the_first_zone(fake):
    plan(fake, *(["pool"] * 11), "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    t0 = time.monotonic()
    r = run(fake, "--every", "1", env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert created_zones(fake) == D27_ZONES + ["us-central1-a"]
    assert time.monotonic() - t0 >= 1  # the round interval was waited
    assert "CREATED us-central1-a" in lines(r)


def test_it_stops_before_any_create_when_a_gcs_n51_vm_exists(fake):
    (fake["state"] / "instances").write_text("gcs-n51\tus-east1-b\n")
    r = run(fake)
    assert r.returncode == 3 and "gcs-n51" in r.stderr and "exists" in r.stderr
    assert creates(fake) == [] and deletes(fake) == []


def test_it_stops_before_any_create_when_an_insert_operation_is_not_done(fake):
    (fake["state"] / "operations").write_text("operation-123\thttps://x/zones/us-central1-a/instances/gcs-n51\n")
    r = run(fake)
    assert r.returncode == 3 and "insert" in r.stderr
    assert creates(fake) == []


def test_each_create_is_preceded_by_both_checks(fake):
    run(fake)
    seq = [c.split(" --")[0] for c in calls(fake)]
    for i, c in enumerate(seq):
        if c.startswith("compute instances create"):
            assert seq[i - 2:i] == ["compute instances list", "compute operations list"], seq[i - 2:i]
    listing = next(c for c in calls(fake) if c.startswith("compute instances list "))
    assert "--filter=name=gcs-n51" in listing.split()
    ops = next(c for c in calls(fake) if c.startswith("compute operations list "))
    assert "--filter=operationType=insert AND status!=DONE" in ops


def test_a_vm_that_appears_mid_round_stops_the_next_create(fake):
    # another actor's create lands between two of ours: the next check must see it
    plan(fake, "pool")
    fake_bin = Path(fake["env"]["PATH"].split(":")[0]) / "gcloud"
    _exe(fake_bin, fake_bin.read_text().replace(
        'sed "s/@Z@/$zone/g" "$F/msg_$outcome" >&2; exit 1',
        'printf "gcs-n51\\tus-west1-a\\n" > "$F/instances"; sed "s/@Z@/$zone/g" "$F/msg_$outcome" >&2; exit 1'))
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


def test_on_success_the_session_file_and_the_launch_check_are_written(fake):
    plan(fake, "pool", "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "CREATED us-central1-b" in lines(r)
    session = (fake["home"] / "gcs-n51-session.env").read_text()
    assert session == "ZONE=us-central1-b\nVM=gcs-n51\nREGION=us-central1\nSUBNET=gcs-n51-subnet\n"
    out = subprocess.run(["bash", "-c", '. ~/gcs-n51-session.env; echo "$ZONE $VM $REGION $SUBNET"'],
                         env={"PATH": "/usr/bin:/bin", "HOME": str(fake["home"])}, capture_output=True, text=True,
                         check=True).stdout
    assert out == "us-central1-b gcs-n51 us-central1 gcs-n51-subnet\n"
    assert [p.name for p in fake["in"].iterdir()] == ["launch-check.yaml"]
    yaml = (fake["in"] / "launch-check.yaml").read_text()
    assert f"creationTimestamp: '{TS}'" in yaml and "instanceTerminationAction: DELETE" in yaml
    describe = next(c for c in calls(fake) if c.startswith("compute instances describe ") and "yaml(" in c)
    readme_fmt = re.search(r'--format="(yaml\([^"]+\))"', readme_section("Launch")).group(1)
    assert f"--format={readme_fmt}" in describe and "--zone=us-central1-b" in describe


def test_a_fallback_region_success_names_that_regions_subnet(fake):
    plan(fake, *(["pool"] * 4), "ok")  # us-central1 a/b/c and us-east4-a out; us-east4-c works
    (fake["state"] / "ssh_mode").write_text("marker-after-0")
    r = run(fake)
    assert "CREATED us-east4-c" in lines(r)
    session = (fake["home"] / "gcs-n51-session.env").read_text()
    assert session == "ZONE=us-east4-c\nVM=gcs-n51\nREGION=us-east4\nSUBNET=gcs-n51-subnet-us-east4\n"


# ---- the idle guard -------------------------------------------------------------------------------------------

def guard_log(fake) -> str:
    log = fake["home"] / "gcs-n51-retry.log"
    return log.read_text() if log.exists() else ""


def test_guard_deletes_the_vm_when_the_marker_is_not_there_after_g_minutes(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")  # ssh works; step 0 never ran
    t0 = time.monotonic()
    r = run(fake, "--guard", "2", env={"GCS_MINUTE_S": "1"})
    assert time.monotonic() - t0 >= 2  # it waited the whole G before deleting
    assert r.returncode == 4, r.stdout + r.stderr
    assert lines(r)[-1] == "IDLE-DELETED us-central1-a"
    assert deletes(fake) == ["compute instances delete gcs-n51 --zone=us-central1-a --delete-disks=all --quiet"]
    log = guard_log(fake)
    assert "IDLE-DELETED" in log and "us-central1-a" in log and TS in log and "marker" in log
    assert "GUARD-RELEASED" not in r.stdout


def test_guard_deletes_the_vm_when_ssh_fails_throughout(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("fail")
    r = run(fake, "--guard", "2", env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 4, r.stdout + r.stderr
    assert lines(r)[-1] == "IDLE-DELETED us-central1-a"
    assert len([c for c in calls(fake) if c.startswith("compute ssh ")]) >= 2  # it kept trying
    assert len(deletes(fake)) == 1 and "ssh" in guard_log(fake)


def test_guard_deletes_the_vm_when_ssh_hangs(fake):
    plan(fake, "ok")
    fake_bin = Path(fake["env"]["PATH"].split(":")[0]) / "gcloud"
    _exe(fake_bin, fake_bin.read_text().replace('n="$(count ssh)"', 'n="$(count ssh)"; sleep 30'))
    t0 = time.monotonic()
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1", "GCS_SSH_TIMEOUT_S": "2"})
    assert time.monotonic() - t0 < 20  # a hung ssh is cut off; the guard is not held past G by it
    assert r.returncode == 4 and lines(r)[-1] == "IDLE-DELETED us-central1-a"


def test_guard_releases_when_the_marker_appears(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("marker-after-2")  # step 0 runs while the guard watches
    r = run(fake, "--guard", "30", env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert lines(r)[-1] == "GUARD-RELEASED"
    assert int((fake["state"] / "ssh.n").read_text()) == 3
    assert deletes(fake) == []
    ssh = next(c for c in calls(fake) if c.startswith("compute ssh "))
    assert "--quiet" in ssh.split() and "--zone=us-central1-a" in ssh and f"test -f {MARKER}" in ssh


def test_guard_refuses_to_delete_a_vm_with_a_different_creation_timestamp(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("fail")
    (fake["state"] / "ts_now").write_text("2026-12-09T06:00:00.000-08:00\n")  # another gcs-n51 took the name
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 5, r.stdout + r.stderr
    assert deletes(fake) == []
    assert "IDLE-DELETED" not in r.stdout and "GUARD-REFUSED us-central1-a" in lines(r)
    assert "creationTimestamp" in r.stderr and "GUARD-REFUSED" in guard_log(fake)


def test_guard_refuses_to_delete_when_it_cannot_read_the_creation_timestamp(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("fail")
    (fake["state"] / "ts_now").write_text("")
    r = run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    assert r.returncode == 5 and deletes(fake) == []


def test_no_gcloud_call_but_the_fakes_answers_was_made(fake):
    plan(fake, "ok")
    (fake["state"] / "ssh_mode").write_text("vm")
    run(fake, "--guard", "1", env={"GCS_MINUTE_S": "1"})
    verbs = {" ".join(c.split()[:3]) for c in calls(fake)}
    assert verbs <= {"compute instances list", "compute operations list", "compute instances create",
                     "compute instances describe", "compute ssh gcs-n51", "compute instances delete"}, verbs


# ---- README and lesson ----------------------------------------------------------------------------------------

def test_the_readme_has_the_unattended_retry_section_with_the_guard_and_the_no_question_rule():
    sec = " ".join(readme_section("Retry for capacity (laptop, unattended)").split())
    for text in ("bash runbook/retry-create.sh --in", "idle guard", "CREATED <zone>", "IDLE-DELETED <zone>",
                 "GUARD-RELEASED", MARKER, "--delete-disks=all --quiet", "creationTimestamp",
                 "~/gcs-n51-session.env", "launch-check.yaml", "4 h cap", "L-19",
                 "the orchestrator asks the owner no question while a paid retry or guard runs"):
        assert text in sec, text
    for zone in D27_ZONES:
        assert zone in sec, zone
    readme = (RB / "README.md").read_text()
    assert readme.index("## Launch") < readme.index("## Retry for capacity") < readme.index("## Copy the repo")


def test_the_unattended_create_is_lesson_l19():
    lessons = (ROOT / "docs" / "lessons.md").read_text()
    assert "## L-19" in lessons
    l19 = " ".join(lessons.split("## L-19")[1].split("\n## ")[0].split())
    for text in ("unattended", "orchestrator", "4 h", "idle guard", "question", "retry-create.sh",
                 "tests/test_n51_retry.py"):
        assert text in l19, text


def test_no_gendered_pronoun_for_the_owner_in_the_new_text():
    texts = [SCRIPT.read_text(), readme_section("Retry for capacity (laptop, unattended)"),
             (ROOT / "docs" / "lessons.md").read_text().split("## L-19")[1]]
    for t in texts:
        assert not re.search(r"\b(he|she|him|her|his|hers)\b", t, re.IGNORECASE), t[:80]


def test_the_test_environment_reaches_no_real_gcloud(fake):
    found = shutil.which("gcloud", path=fake["env"]["PATH"])
    assert found and Path(found).parent == Path(fake["env"]["PATH"].split(":")[0])
    assert os.environ.get("GCS_FAKE_DIR") is None
