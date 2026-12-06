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
           "GCS_NVIDIA_PROC_VERSION": str(tmp_path / "no-proc"), **FAKE_SECRETS}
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
                     f"apt-get install -y {V['GCS_DRIVER_PKG']}", "linux-headers-"],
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
                        "train_synthetic.py", "127.0.0.1:8000"],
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
    assert f"apt-get install -y {V['GCS_DRIVER_PINNING_PKG']}" in r.stdout
    assert "580.196.11" in r.stdout  # it says what it found


def test_cuda_step_skips_install_and_build_when_done(sandbox):
    state = Path(sandbox["env"]["GCS_STATE_DIR"])
    nvcc = sandbox["tmp"] / "cuda" / "bin" / "nvcc"
    nvcc.parent.mkdir(parents=True)
    nvcc.write_text(f'#!/bin/bash\necho "Cuda compilation tools, release {V["GCS_CUDA_RELEASE"]}, V13.5.37"\n')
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


def test_safeguard_never_extends_an_existing_shutdown(sandbox):
    sched = sandbox["tmp"] / "scheduled"
    sched.write_text("USEC=1765000000000000\nWARN_WALL=1\nMODE=poweroff\n")
    env = dict(sandbox["env"], GCS_SHUTDOWN_SCHEDULED_FILE=str(sched))
    r = run("00-safeguard.sh", "--dry-run", env=env)
    assert r.returncode == 0
    assert "already scheduled" in r.stdout
    assert "shutdown -h" not in r.stdout
    r = run("00-safeguard.sh", "--dry-run", env=sandbox["env"])  # no schedule yet: schedules one
    assert f"+ shutdown -h +{V['GCS_AUTOSHUTDOWN_MIN']}" in r.stdout


def test_safeguard_refuses_a_window_beyond_the_budget(sandbox):
    env = dict(sandbox["env"], GCS_AUTOSHUTDOWN_MIN="600")
    r = run("00-safeguard.sh", "--dry-run", env=env)
    assert r.returncode != 0
    assert "budget" in r.stderr


def test_workloads_refuse_without_the_session_facts(sandbox):
    """A measured run must say where it ran and what it cost per hour; nothing starts without them."""
    env = _fake_root(sandbox)
    r = run("05-workloads.sh", env=env)
    assert r.returncode != 0
    assert "GCS_PROVIDER" in r.stderr and "GCS_HOURLY_USD" in r.stderr
    assert calls(sandbox) == ""


def test_workloads_refuse_without_a_scheduled_shutdown(sandbox):
    env = dict(_fake_root(sandbox), GCS_PROVIDER="aws", GCS_INSTANCE_TYPE="g6.xlarge", GCS_REGION="us-east-1",
               GCS_HOURLY_USD="0.8048")
    r = run("05-workloads.sh", env=env)
    assert r.returncode != 0
    assert "00-safeguard.sh" in r.stderr
    assert calls(sandbox) == ""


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
                          check=False, env={"PATH": "/usr/bin:/bin", "HOME": str(sandbox["tmp"])})
    if shutil.which("nvidia-smi") is None:
        assert real.returncode != 0 and f"{msg} (nvidia-smi not found)" in real.stderr


def _gpu_vm(sandbox, *, driver=None, device_query="Result = PASS", vector_add="Test PASSED",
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
    ({"vector_add": "Test FAILED"}, "cuda-samples"),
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
