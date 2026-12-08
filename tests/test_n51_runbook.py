"""N5.1: the real-VM runbook scripts, checked on a machine with no GPU.

Every script runs here against a stub PATH: each tool that could change a machine (sudo, apt-get, dpkg, curl, wget,
docker, systemctl, shutdown, reboot, git, cmake, make, nvidia-ctk) is a stub that logs its call. So a broken guard
or dry-run calls only stubs, never the real tool on this laptop or a CI runner.
"""
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RB = ROOT / "runbook"
STEPS = ["00-safeguard.sh", "01-driver.sh", "02-cuda.sh", "03-container-toolkit.sh", "04-dcgm-exporter.sh",
         "05-workloads.sh"]
SCRIPTS = STEPS + ["runbook-check.sh"]
MUTATING = ["sudo", "apt-get", "apt", "apt-mark", "dpkg", "curl", "wget", "docker", "systemctl", "shutdown", "reboot", "git",
            "cmake", "make", "nvidia-ctk", "install", "tee", "usermod", "sha256sum", "tar", "uv", "modprobe"]
FAKE_SECRETS = {"HF_TOKEN": "hf_FAKEfakeFAKEfake1234567890", "IBENCH_API_KEY": "ibk-FAKE-0987654321",
                "AWS_SECRET_ACCESS_KEY": "FAKEsecretFAKEsecretFAKEsecret1234567890"}  # secret-scan: allow (fake)


def versions() -> dict[str, str]:
    out = {}
    for line in (RB / "versions.env").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k] = v
    return out


V = versions()


def _stub(bindir: Path, name: str, body: str) -> None:
    p = bindir / name
    p.write_text("#!/bin/bash\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def sandbox(tmp_path):
    """A stub bin dir first on PATH; every mutating tool logs its argv to calls.log and succeeds."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    for name in MUTATING:
        _stub(bindir, name, f'echo "{name} $*" >> "{log}"; exit 0')
    os_release = tmp_path / "os-release"
    os_release.write_text('ID=ubuntu\nVERSION_ID="24.04"\n')
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path), "GCS_OS_RELEASE": str(os_release),
           "GCS_SHUTDOWN_SCHEDULED_FILE": str(tmp_path / "no-schedule"), "GCS_STATE_DIR": str(tmp_path / "state"),
           "GCS_NVIDIA_PROC_VERSION": str(tmp_path / "no-proc"), "GCS_DEADLINE_FILE": str(tmp_path / "deadline"),
           "GCS_APT_CONF_DIR": str(tmp_path / "apt.conf.d"), "GCS_EFIVARS_DIR": str(tmp_path / "no-efivars"), **FAKE_SECRETS}
    return {"bin": bindir, "log": log, "env": env, "tmp": tmp_path}


def run(script: str, *args: str, env: dict, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(RB / script), *args], cwd=ROOT, env=env, capture_output=True, text=True, check=False,
                          timeout=timeout)


def calls(sb) -> str:
    return sb["log"].read_text() if sb["log"].exists() else ""


# Read-only queries a script may make even in --dry-run, to decide what is already done.
READONLY = re.compile(r"^(docker (inspect|image inspect) |git -C \S+ describe |uv --version|nvidia-ctk --version)")


def mutating_calls(sb) -> list[str]:
    return [ln for ln in calls(sb).splitlines() if not READONLY.match(ln)]


# ---- every script: syntax, strict mode, no xtrace -------------------------------------------------------------

@pytest.mark.parametrize("script", SCRIPTS + ["lib.sh"])
def test_every_script_parses_and_runs_in_strict_mode(script):
    path = RB / script
    assert subprocess.run(["bash", "-n", str(path)], capture_output=True, check=False).returncode == 0
    live = [ln.strip() for ln in path.read_text().splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if script != "lib.sh":  # lib.sh is sourced; each entry script sets strict mode as its first live line
        assert live[0] == "set -euo pipefail", f"{script}: first live line must be set -euo pipefail"
        assert any(re.fullmatch(r'(source|\.) "\$\(dirname "\$0"\)/lib\.sh"', ln) or
                   re.fullmatch(r'(source|\.) "\$HERE/lib\.sh"', ln) for ln in live), f"{script} must source lib.sh"
    assert not re.search(r"set -[a-z]*x|set -o xtrace|bash -x", "\n".join(live)), f"{script}: xtrace echoes secrets"


def test_shellcheck_is_clean_when_installed():
    """shellcheck is not installed on the build laptop (noted in RUN-STATE); CI's ubuntu-latest image has it."""
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck not installed")
    files = [str(RB / s) for s in SCRIPTS + ["lib.sh"]]
    r = subprocess.run(["shellcheck", "-x", "-s", "bash", *files], cwd=RB, capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr


# ---- dry-run: prints commands, runs none ----------------------------------------------------------------------

EXPECT = {
    "00-safeguard.sh": [f"shutdown -h +{V['GCS_AUTOSHUTDOWN_MIN']}"],
    "01-driver.sh": [V["GCS_CUDA_KEYRING_DEB"], V["GCS_CUDA_KEYRING_SHA256"], V["GCS_DRIVER_PINNING_PKG"],
                     f"apt-get install -y --no-install-recommends {V['GCS_DRIVER_PKG']}",
                     f"apt-get install -y --no-install-recommends {V['GCS_DRIVER_PINNING_PKG']}",
                     "apt-get install -y --no-install-recommends linux-headers-", "dkms status -m nvidia -k "],
    "02-cuda.sh": [f"{V['GCS_CUDA_TOOLKIT_PKG']}={V['GCS_CUDA_TOOLKIT_VERSION']}", V["GCS_CUDA_SAMPLES_TAG"],
                   "deviceQuery", "vectorAdd", "CMAKE_CUDA_ARCHITECTURES"],
    "03-container-toolkit.sh": [f"nvidia-container-toolkit={V['GCS_NCT_VERSION']}",
                                f"nvidia-container-toolkit-base={V['GCS_NCT_VERSION']}",
                                f"libnvidia-container-tools={V['GCS_NCT_VERSION']}",
                                f"libnvidia-container1={V['GCS_NCT_VERSION']}", "docker.io",
                                "nvidia-ctk runtime configure --runtime=docker"],
    "04-dcgm-exporter.sh": [f"{V['GCS_DCGM_EXPORTER_IMAGE']}@{V['GCS_DCGM_EXPORTER_DIGEST']}",
                            f"127.0.0.1:{V['GCS_DCGM_EXPORTER_PORT']}:9400", "--cap-add SYS_ADMIN",
                            f"DCGM_EXPORTER_INTERVAL={V['GCS_DCGM_COLLECT_MS']}"],
    "05-workloads.sh": ["gcs.realvm capture", f"{V['GCS_PYTORCH_IMAGE']}@{V['GCS_PYTORCH_DIGEST']}",
                        f"{V['GCS_VLLM_IMAGE']}@{V['GCS_VLLM_DIGEST']}", V["GCS_VLLM_MODEL"],
                        "--no-enable-prefix-caching", f"--gpu-memory-utilization {V['GCS_VLLM_GPU_MEM_UTIL']}",
                        "--dtype float16", "ibench run", "--engine-version " + V["GCS_VLLM_VERSION"],
                        "train_synthetic.py", "127.0.0.1:8000", "gce_machine_type=", "gce_zone="],
    "runbook-check.sh": ["nvidia-smi", "deviceQuery", "vectorAdd", f"{V['GCS_UBUNTU_IMAGE']}@{V['GCS_UBUNTU_DIGEST']}",
                         f"127.0.0.1:{V['GCS_DCGM_EXPORTER_PORT']}/metrics"],
}


@pytest.mark.parametrize("script", SCRIPTS)
def test_dry_run_prints_the_pinned_commands_and_runs_none(script, sandbox):
    r = run(script, "--dry-run", env=sandbox["env"])
    assert r.returncode == 0, r.stdout + r.stderr
    printed = [ln[2:] for ln in r.stdout.splitlines() if ln.startswith("+ ")]
    assert printed, "dry-run printed no commands"
    joined = "\n".join(printed)
    for want in EXPECT[script]:
        assert want in joined, f"{script} --dry-run does not print {want!r}"
    assert mutating_calls(sandbox) == [], f"dry-run called a tool: {calls(sandbox)}"
    assert "DRY RUN" in r.stdout


@pytest.mark.parametrize("script", SCRIPTS)
def test_no_script_prints_a_secret_from_the_environment(script, sandbox):
    r = run(script, "--dry-run", env=sandbox["env"])
    for value in FAKE_SECRETS.values():
        assert value not in r.stdout + r.stderr


def test_dry_run_needs_no_root_no_ubuntu_and_no_gpu(sandbox):
    env = dict(sandbox["env"], GCS_OS_RELEASE=str(sandbox["tmp"] / "missing-os-release"))
    for script in SCRIPTS:
        r = run(script, "--dry-run", env=env)
        assert r.returncode == 0, f"{script}: {r.stdout}{r.stderr}"
    assert mutating_calls(sandbox) == []


def test_unknown_arguments_are_refused(sandbox):
    for script in SCRIPTS:
        r = run(script, "--dryrun", env=sandbox["env"])
        assert r.returncode == 2, script
        assert "usage" in (r.stdout + r.stderr).lower()
    assert calls(sandbox) == ""


# ---- guards on a real (non-dry) run --------------------------------------------------------------------------

@pytest.mark.parametrize("script", STEPS)
def test_install_steps_refuse_without_root(script, sandbox):
    if os.geteuid() == 0:
        pytest.skip("running as root")
    r = run(script, env=sandbox["env"])
    assert r.returncode != 0
    assert "must run as root" in r.stderr
    assert calls(sandbox) == ""


def _fake_root(sandbox) -> dict:
    """`id -u` says 0, so the OS guard is the one under test (no tool runs as real root: they are stubs)."""
    _stub(sandbox["bin"], "id", 'if [ "$1" = "-u" ]; then echo 0; else /usr/bin/id "$@"; fi')
    return sandbox["env"]


@pytest.mark.parametrize("release", ['ID=debian\nVERSION_ID="12"\n', 'ID=ubuntu\nVERSION_ID="22.04"\n', None])
def test_install_steps_refuse_anything_but_ubuntu_2404(release, sandbox):
    env = _fake_root(sandbox)
    if release is None:
        env = dict(env, GCS_OS_RELEASE=str(sandbox["tmp"] / "missing"))
    else:
        (sandbox["tmp"] / "os-release").write_text(release)
    for script in STEPS:
        r = run(script, env=env)
        assert r.returncode != 0, script
        assert "Ubuntu 24.04" in r.stderr, script
    assert calls(sandbox) == ""


# ---- idempotency: an installed step is skipped -----------------------------------------------------------------

def test_driver_step_skips_when_the_pinned_driver_is_loaded(sandbox):
    _stub(sandbox["bin"], "nvidia-smi", f'echo "{V["GCS_DRIVER_VERSION"]}"')
    r = run("01-driver.sh", "--dry-run", env=sandbox["env"])
    assert r.returncode == 0
    assert "already loaded" in r.stdout
    assert "apt-get install" not in r.stdout


def test_driver_step_installs_when_another_driver_is_loaded(sandbox):
    _stub(sandbox["bin"], "nvidia-smi", 'echo "580.196.11"')
    r = run("01-driver.sh", "--dry-run", env=sandbox["env"])
    assert r.returncode == 0
    assert f"apt-get install -y --no-install-recommends {V['GCS_DRIVER_PINNING_PKG']}" in r.stdout
    assert "580.196.11" in r.stdout  # it says what it found


def test_cuda_step_skips_install_and_build_when_done(sandbox):
    state = Path(sandbox["env"]["GCS_STATE_DIR"])
    nvcc = sandbox["tmp"] / "cuda" / "bin" / "nvcc"
    nvcc.parent.mkdir(parents=True)
    nvcc.write_text(f'#!/bin/bash\necho "Cuda compilation tools, release {V["GCS_CUDA_RELEASE"]}, V13.5.79"\n')
    nvcc.chmod(0o755)
    for b in ("deviceQuery", "vectorAdd"):
        p = state / "cuda-samples-build" / b
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/bash\n")
        p.chmod(0o755)
    env = dict(sandbox["env"], GCS_CUDA_HOME=str(sandbox["tmp"] / "cuda"))
    r = run("02-cuda.sh", "--dry-run", env=env)
    assert r.returncode == 0, r.stderr
    assert "apt-get install" not in r.stdout and "git clone" not in r.stdout and "cmake" not in r.stdout
    assert "already installed" in r.stdout and "already built" in r.stdout


def test_dcgm_step_keeps_a_running_exporter_with_the_pinned_image(sandbox):
    pinned = f"{V['GCS_DCGM_EXPORTER_IMAGE']}@{V['GCS_DCGM_EXPORTER_DIGEST']}"
    _stub(sandbox["bin"], "docker", f'if [ "$1" = inspect ]; then echo "true {pinned}"; exit 0; fi; '
                                    f'echo "docker $*" >> "{sandbox["log"]}"')
    r = run("04-dcgm-exporter.sh", "--dry-run", env=sandbox["env"])
    assert r.returncode == 0
    assert "already running" in r.stdout and "docker run" not in r.stdout


def test_dcgm_step_replaces_an_exporter_with_another_image(sandbox):
    _stub(sandbox["bin"], "docker", 'if [ "$1" = inspect ]; then echo "true nvcr.io/nvidia/k8s/dcgm-exporter:4.9.0";'
                                    ' exit 0; fi; exit 0')
    r = run("04-dcgm-exporter.sh", "--dry-run", env=sandbox["env"])
    assert "docker rm -f gcs-dcgm-exporter" in r.stdout and "docker run" in r.stdout


T0 = 1_800_000_000  # fake clock, epoch seconds


def _clock(sandbox, now: int) -> dict:
    """Fake root and a fake `date +%s`; shutdown is a logging stub. The deadline file is real, in tmp."""
    env = _fake_root(sandbox)
    _stub(sandbox["bin"], "date", f'if [ "$1" = "+%s" ]; then echo {now}; else /bin/date "$@"; fi')
    return env


def _schedule(sandbox, usec: int, mode: str = "poweroff") -> dict:
    sched = sandbox["tmp"] / "scheduled"
    sched.write_text(f"USEC={usec}\nWARN_WALL=1\nMODE={mode}\n")
    return {"GCS_SHUTDOWN_SCHEDULED_FILE": str(sched)}


def test_safeguard_arms_once_and_writes_the_deadline(sandbox):
    env = _clock(sandbox, T0)
    r = run("00-safeguard.sh", env=env)
    assert r.returncode == 0, r.stderr
    deadline = T0 + int(V["GCS_AUTOSHUTDOWN_MIN"]) * 60
    assert (sandbox["tmp"] / "deadline").read_text().strip() == str(deadline)
    assert f"shutdown -h +{V['GCS_AUTOSHUTDOWN_MIN']}" in calls(sandbox)


def test_safeguard_says_an_os_power_off_only_stops_a_gcp_vm(sandbox):
    """D-25: on Compute Engine a power-off from the guest STOPS the VM (its disk is still billed); the cloud-side
    --max-run-duration with DELETE set at launch is what ends billing. Step 0 says so every time it arms."""
    r = run("00-safeguard.sh", env=_clock(sandbox, T0))
    assert r.returncode == 0, r.stderr
    assert "STOPS" in r.stdout and "disk is still billed" in r.stdout, r.stdout
    assert "--max-run-duration=4h" in r.stdout and "--instance-termination-action=DELETE" in r.stdout, r.stdout


def test_safeguard_rearms_to_the_same_deadline_after_a_reboot(sandbox):
    """/run is cleared on reboot, so the systemd schedule is gone; the deadline on disk is not. Re-arming uses the
    time left, rounded down, never a fresh window, whatever GCS_AUTOSHUTDOWN_MIN now says."""
    deadline = T0 + 240 * 60
    (sandbox["tmp"] / "deadline").write_text(f"{deadline}\n")
    env = dict(_clock(sandbox, T0 + 100 * 60 + 30), GCS_AUTOSHUTDOWN_MIN="300")
    r = run("00-safeguard.sh", env=env)
    assert r.returncode == 0, r.stderr
    assert "shutdown -h +139 " in calls(sandbox)  # 139.5 min left, rounded down
    assert (sandbox["tmp"] / "deadline").read_text().strip() == str(deadline)


def test_safeguard_keeps_a_schedule_at_or_before_the_deadline(sandbox):
    deadline = T0 + 240 * 60
    (sandbox["tmp"] / "deadline").write_text(f"{deadline}\n")
    env = dict(_clock(sandbox, T0 + 60), **_schedule(sandbox, (deadline - 30) * 10**6))
    r = run("00-safeguard.sh", env=env)
    assert r.returncode == 0 and "already scheduled" in r.stdout
    assert "shutdown" not in calls(sandbox)


def test_safeguard_pulls_a_later_schedule_back_to_the_deadline(sandbox):
    deadline = T0 + 240 * 60
    (sandbox["tmp"] / "deadline").write_text(f"{deadline}\n")
    env = dict(_clock(sandbox, T0 + 60), **_schedule(sandbox, (deadline + 3600) * 10**6))
    r = run("00-safeguard.sh", env=env)
    assert r.returncode == 0
    assert "shutdown -h +239 " in calls(sandbox)


def test_safeguard_shuts_down_now_once_the_deadline_has_passed(sandbox):
    (sandbox["tmp"] / "deadline").write_text(f"{T0}\n")
    r = run("00-safeguard.sh", env=_clock(sandbox, T0 + 5))
    assert "shutdown -h now" in calls(sandbox)
    assert "deadline" in r.stdout + r.stderr
    # even with a stale schedule on record that claims to be at or before the deadline
    sandbox["log"].unlink()
    env = dict(_clock(sandbox, T0 + 5), **_schedule(sandbox, (T0 - 60) * 10**6))
    r = run("00-safeguard.sh", env=env)
    assert "shutdown -h now" in calls(sandbox) and "has passed" in r.stdout


@pytest.mark.parametrize("content,why", [("", "unreadable"), ("soon\n", "unreadable"),
                                         (f"{T0 + 270 * 60}\n", "more than"),
                                         (f"{T0 + 400 * 60}\n", "more than")])
def test_safeguard_never_exits_unarmed_on_a_bad_deadline_file(content, why, sandbox):
    """An unreadable or implausible deadline still arms a power-off: at most now + 240 min, and never later than a
    readable stored deadline. The file is rewritten to what was armed, so a re-run cannot start a fresh window."""
    (sandbox["tmp"] / "deadline").write_text(content)
    r = run("00-safeguard.sh", env=_clock(sandbox, T0))
    assert r.returncode == 0, r.stderr
    assert f"shutdown -h +{V['GCS_AUTOSHUTDOWN_MIN']} " in calls(sandbox)
    assert why in r.stdout and "remove" not in (r.stdout + r.stderr).lower()
    armed = T0 + int(V["GCS_AUTOSHUTDOWN_MIN"]) * 60
    assert (sandbox["tmp"] / "deadline").read_text().strip() == str(armed)
    sandbox["log"].unlink()  # a re-run 10 min later keeps that deadline: 230 min left, not a fresh 240
    run("00-safeguard.sh", env=_clock(sandbox, T0 + 600))
    assert "shutdown -h +230 " in calls(sandbox)


def test_safeguard_with_the_clock_two_hours_behind_still_arms_within_the_stored_deadline(sandbox):
    stored = T0 + 240 * 60
    (sandbox["tmp"] / "deadline").write_text(f"{stored}\n")
    now = T0 - 2 * 3600  # 360 min before the stored deadline: implausible for a 240 min session
    r = run("00-safeguard.sh", env=_clock(sandbox, now))
    assert r.returncode == 0, r.stderr
    assert "shutdown -h +240 " in calls(sandbox)  # min(now + 240 min, stored deadline)
    assert int((sandbox["tmp"] / "deadline").read_text()) == now + 240 * 60 <= stored


def test_safeguard_rearms_over_a_reboot_schedule(sandbox):
    """A pending MODE=reboot is not a power-off: it would bring the VM back up, still billing."""
    deadline = T0 + 240 * 60
    (sandbox["tmp"] / "deadline").write_text(f"{deadline}\n")
    env = dict(_clock(sandbox, T0 + 60), **_schedule(sandbox, (deadline - 30) * 10**6, mode="reboot"))
    r = run("00-safeguard.sh", env=env)
    assert r.returncode == 0
    assert "shutdown -h +239 " in calls(sandbox) and "already scheduled" not in r.stdout


def test_safeguard_powers_off_now_with_under_a_minute_left(sandbox):
    (sandbox["tmp"] / "deadline").write_text(f"{T0 + 30}\n")
    r = run("00-safeguard.sh", env=_clock(sandbox, T0))
    assert "shutdown -h now" in calls(sandbox) and "+0" not in calls(sandbox)
    assert "under a minute" in r.stdout


def test_safeguard_dry_run_prints_the_deadline_it_would_write(sandbox):
    r = run("00-safeguard.sh", "--dry-run", env=sandbox["env"])
    assert r.returncode == 0
    assert f"+ write {sandbox['tmp'] / 'deadline'}" in r.stdout
    assert f"+ shutdown -h +{V['GCS_AUTOSHUTDOWN_MIN']}" in r.stdout
    assert not (sandbox["tmp"] / "deadline").exists()


def test_step_1_and_the_readme_say_to_rerun_step_0_after_the_reboot(sandbox):
    r = run("01-driver.sh", "--dry-run", env=sandbox["env"])
    tail = r.stdout[r.stdout.index("REBOOT REQUIRED"):]
    assert "00-safeguard.sh" in tail
    readme = (RB / "README.md").read_text()
    step1 = readme[readme.index("## Step 1"):readme.index("## Step 2")]
    assert "sudo bash runbook/00-safeguard.sh" in step1.split("sudo reboot", 1)[1]


def test_safeguard_refuses_a_window_beyond_the_budget(sandbox):
    env = dict(sandbox["env"], GCS_AUTOSHUTDOWN_MIN="600")
    r = run("00-safeguard.sh", "--dry-run", env=env)
    assert r.returncode != 0
    assert "budget" in r.stderr


def _keyring_env(sandbox, content: bytes) -> dict:
    """A real run of step 1 (fake root, stub apt/dpkg) whose curl writes CONTENT as the keyring; sha256sum is real."""
    env = _fake_root(sandbox)
    _stub(sandbox["bin"], "curl", f'echo "curl $*" >> "{sandbox["log"]}"; while [ $# -gt 0 ]; do '
                                  f'if [ "$1" = -o ]; then printf "%s" "{content.decode()}" > "$2"; fi; shift; done')
    _stub(sandbox["bin"], "sha256sum", 'shasum -a 256 "$@"')
    (sandbox["tmp"] / "apt.conf.d").mkdir()  # exists on any Ubuntu
    return dict(env, GCS_STATE_DIR=str(sandbox["tmp"] / "state"))


def test_driver_step_dies_on_a_keyring_with_the_wrong_hash(sandbox):
    (sandbox["tmp"] / "state").mkdir()
    r = run("01-driver.sh", env=_keyring_env(sandbox, b"not the keyring"))
    assert r.returncode != 0
    assert "sha256" in r.stderr and "refusing to install" in r.stderr
    assert "dpkg -i" not in calls(sandbox) and "nvidia-open" not in calls(sandbox)


KVER = "6.14.0-1021-gcp"  # a Google Cloud Ubuntu kernel name, for the stub uname


def _dkms(sandbox, status: str) -> None:
    """Stub `uname -r` and `dkms status`: the module build is what a fake apt can never show (L-17)."""
    _stub(sandbox["bin"], "uname", f'if [ "$1" = -r ]; then echo {KVER}; else /usr/bin/uname "$@"; fi')
    _stub(sandbox["bin"], "dkms", f'echo "dkms $*" >> "{sandbox["log"]}"; printf "%b" "{status}"')


def _driver_real_run(sandbox, status: str) -> subprocess.CompletedProcess:
    import hashlib
    (sandbox["tmp"] / "state").mkdir()
    env = dict(_keyring_env(sandbox, b"fake keyring"), GCS_CUDA_KEYRING_SHA256=hashlib.sha256(b"fake keyring").hexdigest())
    _dkms(sandbox, status)
    return run("01-driver.sh", env=env)


def test_driver_step_installs_a_keyring_whose_hash_matches(sandbox):
    r = _driver_real_run(sandbox, f"nvidia/{V['GCS_DRIVER_VERSION']}, {KVER}, x86_64: installed\\n")
    assert r.returncode == 0, r.stderr
    assert "dpkg -i" in calls(sandbox) and f"--no-install-recommends {V['GCS_DRIVER_PKG']}" in calls(sandbox)
    assert "REBOOT REQUIRED" in r.stdout and f"dkms status -m nvidia -k {KVER}" in calls(sandbox)


def test_driver_step_installs_a_compiler_and_make_for_the_dkms_build(sandbox):
    """B1: NVIDIA's dkms only Recommends gcc, and --no-install-recommends skips Recommends, so the DKMS build had no
    compiler on the plain cloud image. Step 1 installs gcc and make itself, on the same line as the kernel headers."""
    r = run("01-driver.sh", "--dry-run", env=sandbox["env"])
    line = next(x for x in r.stdout.splitlines() if x.startswith("+ apt-get install") and "linux-headers-" in x)
    assert set(line.split()) >= {"gcc", "make", "--no-install-recommends"}, line
    driver = next(x for x in r.stdout.splitlines() if x.endswith(f"--no-install-recommends {V['GCS_DRIVER_PKG']}"))
    assert r.stdout.index(line) < r.stdout.index(driver)  # the compiler is there before the module is built


def test_the_missing_compiler_is_a_lesson():
    lessons = (ROOT / "docs" / "lessons.md").read_text()
    l17 = " ".join(lessons.split("## L-17")[1].split("\n## ")[0].split())
    for text in ("fake apt", "compiler", "Depends", "Recommends", "--no-install-recommends", "dkms status"):
        assert text in l17, text


@pytest.mark.parametrize("status,why", [
    ("", "nothing"),
    (f"nvidia/{V['GCS_DRIVER_VERSION']}, 6.8.0-1015-gcp, x86_64: installed\\n", "another kernel"),
    (f"nvidia/{V['GCS_DRIVER_VERSION']}: added\\n", "added, never built"),
    (f"nvidia/{V['GCS_DRIVER_VERSION']}, {KVER}, x86_64: built\\n", "built, not installed"),
])
def test_driver_step_fails_clearly_when_the_module_is_not_installed_for_this_kernel(status, why, sandbox):
    r = _driver_real_run(sandbox, status)
    assert r.returncode != 0, why
    assert f"not installed for kernel {KVER}" in r.stderr and "dkms status" in r.stderr, r.stderr
    assert "REBOOT REQUIRED" not in r.stdout, why  # no reboot into a machine with no driver


@pytest.mark.parametrize("value,refused", [(b"\x06\x00\x00\x00\x01", True), (b"\x06\x00\x00\x00\x00", False)])
def test_driver_step_reads_secure_boot_from_efivars_without_mokutil(value, refused, sandbox):
    efi = sandbox["tmp"] / "efivars"
    efi.mkdir()
    (efi / "SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c").write_bytes(value)
    _stub(sandbox["bin"], "mokutil", "exit 127")  # absent or unusable: the efivars file decides
    r = run("01-driver.sh", "--dry-run", env=dict(sandbox["env"], GCS_EFIVARS_DIR=str(efi)))
    if refused:
        assert r.returncode != 0 and "Secure Boot is enabled" in r.stderr
    else:
        assert r.returncode == 0 and "Secure Boot is off" in r.stdout


def test_driver_step_says_when_it_cannot_tell_the_secure_boot_state(sandbox):
    _stub(sandbox["bin"], "mokutil", "exit 127")
    r = run("01-driver.sh", "--dry-run", env=sandbox["env"])
    assert r.returncode == 0 and "Secure Boot state unknown" in r.stdout + r.stderr


def _in_multiplexer() -> bool:
    if os.environ.get("TMUX") or os.environ.get("STY"):
        return True
    pid = os.getpid()
    while pid > 1:
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True,
                             check=False).stdout.split(None, 1)
        if len(out) < 2:
            return False
        if re.search(r"(^|/)(tmux|screen)", out[1]):
            return True
        pid = int(out[0])
    return False


def test_workloads_warn_outside_tmux_or_screen(sandbox):
    r = run("05-workloads.sh", "--dry-run", env=sandbox["env"])
    if not _in_multiplexer():
        assert "not inside tmux or screen" in r.stderr
    r = run("05-workloads.sh", "--dry-run", env=dict(sandbox["env"], TMUX="/tmp/tmux-1/default,1,0"))
    assert "not inside tmux or screen" not in r.stderr
    readme = (RB / "README.md").read_text()
    step5 = readme[readme.index("## Step 5"):readme.index("## Step 6")]
    assert "tmux new -s gcs" in step5 and "tmux attach -t gcs" in step5


@pytest.mark.parametrize("key,answer,want", [
    ("machine-type", "projects/123456789012/machineTypes/g2-standard-4", "g2-standard-4"),
    ("zone", "projects/123456789012/zones/us-central1-b", "us-central1-b"),
    ("zone", "", "unknown"), ("machine-type", "<html>404 not found</html>", "unknown")])
def test_the_vm_records_its_machine_type_and_zone_from_the_metadata_server(sandbox, key, answer, want):
    """D-26: run.json carries what the VM itself says it is, for the landing tool to cross-check against the cloud's
    launch record. Only the basename is kept: the project number in the answer stays off the public record."""
    log_file = sandbox["log"]
    _stub(sandbox["bin"], "curl", f'echo "curl $*" >> "{log_file}"; printf "%s" "{answer}"')
    r = subprocess.run(["bash", "-c", '. "$0/lib.sh"; gce_meta "$1"', str(RB), key], env=sandbox["env"],
                       capture_output=True, text=True, check=False, timeout=30)
    assert (r.returncode, r.stdout) == (0, want + "\n"), r.stderr
    assert "123456789012" not in r.stdout
    log = calls(sandbox)
    assert f"http://metadata.google.internal/computeMetadata/v1/instance/{key}" in log
    assert "Metadata-Flavor: Google" in log and "--max-time" in log
    script = (RB / "05-workloads.sh").read_text()
    assert '"gce_machine_type=$(q gce_meta machine-type)"' in script and '"gce_zone=$(q gce_meta zone)"' in script


def test_workloads_refuse_without_the_session_facts(sandbox):
    """A measured run must say where it ran and what it cost per hour; nothing starts without them."""
    env = _fake_root(sandbox)
    r = run("05-workloads.sh", env=env)
    assert r.returncode != 0
    assert "GCS_PROVIDER" in r.stderr and "GCS_HOURLY_USD" in r.stderr
    assert calls(sandbox) == ""


def test_workloads_refuse_without_a_scheduled_shutdown(sandbox):
    env = dict(_fake_root(sandbox), GCS_PROVIDER="gcp", GCS_INSTANCE_TYPE="g2-standard-4", GCS_REGION="us-central1",
               GCS_HOURLY_USD="0.7068")
    r = run("05-workloads.sh", env=env)
    assert r.returncode != 0
    assert "00-safeguard.sh" in r.stderr
    assert not_metadata(calls(sandbox)) == []  # only the read-only metadata query (the D-27 zone check) ran


def not_metadata(log: str) -> list[str]:
    return [ln for ln in log.splitlines() if "http://metadata.google.internal/computeMetadata/v1/" not in ln]


@pytest.mark.parametrize("zone,region,refused", [
    ("us-east4-a", "us-central1", True),   # launched in a fallback region, exported the plan's values
    ("us-central1-b", "us-east4", True),
    ("us-east4-a", "us-east4", False),
    ("us-central1-a", "us-central1", False),
    ("", "us-central1", False)])           # no metadata answer: "unknown", left to step 8's launch-record check
def test_workloads_refuse_a_region_that_is_not_the_vms(sandbox, zone, region, refused):
    """M1 (review of a7a0a8a): step 5 compares GCS_REGION with the zone the metadata server reports (D-27)."""
    log_file = sandbox["log"]
    answer = f"projects/123456789012/zones/{zone}" if zone else ""
    _stub(sandbox["bin"], "curl", f'echo "curl $*" >> "{log_file}"; printf "%s" "{answer}"')
    env = dict(_fake_root(sandbox), GCS_PROVIDER="gcp", GCS_INSTANCE_TYPE="g2-standard-4", GCS_REGION=region,
               GCS_HOURLY_USD="0.7068")
    r = run("05-workloads.sh", env=env)
    assert r.returncode != 0
    if refused:
        assert f"GCS_REGION={region} but this VM is in {zone}" in r.stderr and "D-27" in r.stderr, r.stderr
        assert "00-safeguard.sh" not in r.stderr
    else:  # it got past the region check, to the next guard
        assert "but this VM is in" not in r.stderr and "00-safeguard.sh" in r.stderr, r.stderr
    assert "123456789012" not in r.stderr + r.stdout
    log = calls(sandbox)
    assert "http://metadata.google.internal/computeMetadata/v1/instance/zone" in log
    assert not_metadata(log) == []
    script = (RB / "05-workloads.sh").read_text()
    block = script[script.index('if [ "$DRY_RUN" -eq 0 ]; then'):]
    assert block.index('[ -z "$missing" ]') < block.index('z="$(gce_meta zone)"') \
        < block.index('[ -e "$GCS_SHUTDOWN_SCHEDULED_FILE" ]')


# ---- make runbook-check ---------------------------------------------------------------------------------------

def test_runbook_check_refuses_without_an_nvidia_gpu(sandbox):
    """GC-05 safety proof: on a machine with no NVIDIA GPU, runbook-check checks nothing, says why, exits 2.
    Each guard has its own case and reason (L-10), so removing any one guard fails this test: no nvidia-smi; an
    nvidia-smi that cannot reach a driver; one that exits 0 but lists no GPU; a GPU listed but no kernel module."""
    msg = "runbook-check: no NVIDIA GPU on this machine"

    def refused(reason: str) -> None:
        r = run("runbook-check.sh", env=sandbox["env"])
        assert r.returncode == 2, r.stdout + r.stderr
        assert f"{msg} ({reason}" in r.stderr and "only on the rented GPU VM" in r.stderr, r.stderr
        assert "PASS" not in r.stdout and "FAIL" not in r.stdout

    refused("nvidia-smi not found")  # no nvidia-smi on the stub PATH (this Mac, CI)
    _stub(sandbox["bin"], "nvidia-smi", 'echo "NVIDIA-SMI has failed because it couldn\'t communicate with the '
                                        'NVIDIA driver." >&2; exit 9')
    refused("nvidia-smi -L failed: NVIDIA-SMI has failed")
    _stub(sandbox["bin"], "nvidia-smi", 'echo "No devices were found"; exit 0')
    refused("nvidia-smi lists no GPU")
    _stub(sandbox["bin"], "nvidia-smi", 'echo "GPU 0: NVIDIA L4 (UUID: GPU-x)"')  # but no /proc/driver/nvidia
    refused(f"{sandbox['env']['GCS_NVIDIA_PROC_VERSION']} is missing")
    assert calls(sandbox) == ""
    # the real tree, no stubs: this machine (laptop or CI runner) has no NVIDIA GPU either
    real = subprocess.run(["make", "-s", "runbook-check"], cwd=ROOT, capture_output=True, text=True, timeout=60,
                          check=False, env={"PATH": "/usr/bin:/bin", "HOME": str(sandbox["tmp"]),
                                            # macOS: /usr/bin/make is a shim that needs the developer tools' path
                                            **{k: os.environ[k] for k in ("DEVELOPER_DIR",) if k in os.environ}})
    if shutil.which("nvidia-smi") is None:
        assert real.returncode != 0 and f"{msg} (nvidia-smi not found)" in real.stderr


# What the pinned cuda-samples print on success, read from NVIDIA's source at the tag (L-11), never assumed.
VENDOR_OUTPUT = {
    "deviceQuery": ("Result = PASS", "cpp/1_Utilities/deviceQuery/deviceQuery.cpp", 331),
    "vectorAdd": ("Unified Memory: CPU and GPU answers match", "cpp/0_Introduction/vectorAdd/vectorAdd.cu", 128),
}
VECTORADD_FAIL = "Unified Memory: Error - CPU and GPU answers do not match"  # vectorAdd.cu line 132


def test_expected_sample_output_is_the_vendors_and_cited():
    readme = (RB / "README.md").read_text()
    check = (RB / "runbook-check.sh").read_text()
    cuda = (RB / "02-cuda.sh").read_text()
    for name, (text, path, line) in VENDOR_OUTPUT.items():
        assert text in check and text in cuda and text in readme, name
        url = f"https://github.com/NVIDIA/cuda-samples/blob/{V['GCS_CUDA_SAMPLES_TAG']}/{path}#L{line}"
        assert url in readme, f"README must cite {url}"
    for f in (readme, check, cuda):
        assert "Test PASSED" not in f  # what older vectorAdd printed; v13.5 does not


def _gpu_vm(sandbox, *, driver=None, device_query="Result = PASS",
            vector_add="Unified Memory: CPU and GPU answers match",
            container_gpu="GPU 0: NVIDIA L4 (UUID: GPU-x)", metrics=None) -> dict:
    driver = driver or V["GCS_DRIVER_VERSION"]
    proc = sandbox["tmp"] / "proc-version"
    proc.write_text(f"NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  {driver}\n")
    _stub(sandbox["bin"], "nvidia-smi", f'''case "$*" in
  "-L") echo "GPU 0: NVIDIA L4 (UUID: GPU-x)";;
  *driver_version*) echo "{driver}";;
  *) echo "NVIDIA-SMI {driver}";;
esac''')
    build = Path(sandbox["env"]["GCS_STATE_DIR"]) / "cuda-samples-build"
    build.mkdir(parents=True, exist_ok=True)
    for name, out in (("deviceQuery", device_query), ("vectorAdd", vector_add)):
        _stub(build, name, f'echo "{out}"')
    _stub(sandbox["bin"], "docker", f'echo "docker $*" >> "{sandbox["log"]}"; echo "{container_gpu}"')
    _stub(sandbox["bin"], "sudo", 'exec "$@"')  # the check may call docker through sudo
    body = sandbox["tmp"] / "metrics.txt"
    body.write_text(metrics if metrics is not None else
                    '# HELP DCGM_FI_DEV_GPU_UTIL_RATIO GPU utilization as a ratio.\n'
                    'DCGM_FI_DEV_GPU_UTIL_RATIO{gpu="0",UUID="GPU-x",modelName="NVIDIA L4"} 0\n'
                    'DCGM_FI_DEV_FB_USED_BYTES{gpu="0",UUID="GPU-x",modelName="NVIDIA L4"} 0\n')
    _stub(sandbox["bin"], "curl", f'echo "curl $*" >> "{sandbox["log"]}"; cat "{body}"')
    return dict(sandbox["env"], GCS_NVIDIA_PROC_VERSION=str(proc))


def test_runbook_check_passes_on_a_vm_that_has_everything(sandbox):
    r = run("runbook-check.sh", env=_gpu_vm(sandbox))
    assert r.returncode == 0, r.stdout + r.stderr
    for check in ("nvidia-smi", "cuda-samples", "gpu-container", "dcgm-exporter"):
        assert re.search(rf"^PASS {check}\b", r.stdout, re.MULTILINE), check
    assert "ALL 4 CHECKS PASSED" in r.stdout
    log = calls(sandbox)
    assert f"{V['GCS_UBUNTU_IMAGE']}@{V['GCS_UBUNTU_DIGEST']}" in log and "--gpus all" in log
    assert f"127.0.0.1:{V['GCS_DCGM_EXPORTER_PORT']}/metrics" in log


@pytest.mark.parametrize("broken,check", [
    ({"driver": "580.196.11"}, "nvidia-smi"),
    ({"device_query": "Result = FAIL"}, "cuda-samples"),
    ({"vector_add": VECTORADD_FAIL}, "cuda-samples"),
    ({"vector_add": "Test PASSED"}, "cuda-samples"),  # an old sample's output is not this tag's success line
    ({"container_gpu": "Failed to initialize NVML: Unknown Error"}, "gpu-container"),
    ({"metrics": "# no metrics"}, "dcgm-exporter"),
    ({"metrics": 'DCGM_FI_DEV_GPU_UTIL_RATIO{gpu="0"} 0\n'}, "dcgm-exporter"),  # memory metric missing
    ({"metrics": '# HELP DCGM_FI_DEV_GPU_UTIL_RATIO x\n# HELP DCGM_FI_DEV_FB_USED_BYTES y\n'}, "dcgm-exporter"),
    ({"metrics": 'DCGM_FI_DEV_GPU_UTIL_RATIO{gpu="0"} 0\n# HELP DCGM_FI_DEV_FB_USED_BYTES y\n'}, "dcgm-exporter"),
    ({"metrics": '# HELP DCGM_FI_DEV_GPU_UTIL_RATIO x\nDCGM_FI_DEV_FB_USED_BYTES{gpu="0"} 0\n'}, "dcgm-exporter"),
])
def test_runbook_check_fails_the_broken_check_and_exits_nonzero(broken, check, sandbox):
    r = run("runbook-check.sh", env=_gpu_vm(sandbox, **broken))
    assert r.returncode == 1, r.stdout + r.stderr
    assert re.search(rf"^FAIL {check}\b", r.stdout, re.MULTILINE), r.stdout
    assert "ALL 4 CHECKS PASSED" not in r.stdout


def test_runbook_check_accepts_the_pre_4_9_metric_names(sandbox):
    legacy = 'DCGM_FI_DEV_GPU_UTIL{gpu="0"} 3\nDCGM_FI_DEV_FB_USED{gpu="0"} 400\n'
    r = run("runbook-check.sh", env=_gpu_vm(sandbox, metrics=legacy))
    assert r.returncode == 0, r.stdout


def test_make_runbook_check_runs_the_script():
    mk = (ROOT / "Makefile").read_text()
    m = re.search(r"^runbook-check:.*\n((?:\t.*\n)+)", mk, re.MULTILINE)
    assert m and "bash runbook/runbook-check.sh" in m.group(1)
