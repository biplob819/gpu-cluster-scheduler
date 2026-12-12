"""W0.1 checks: harness self-tests pass, the pre-push hook can really run the gates, CI runs ruff and pytest."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script", ["node_start.py", "node_converge.py", "secret_scan.py"])
def test_harness_self_tests_pass(script):
    proc = subprocess.run([sys.executable, str(ROOT / "harness" / script), "--self-test"],
                          check=False, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "self-test PASSED" in proc.stdout


def test_pre_push_hook_runs_the_gates(tmp_path):
    """Run the real hook with a stand-in python3 that records how it was called."""
    hook = ROOT / ".git" / "hooks" / "pre-push"
    if os.environ.get("CI") == "true" and not hook.exists():
        pytest.skip("a CI checkout never has local hooks; the same gates run as CI steps")
    assert hook.is_file(), "pre-push hook is not installed"
    assert os.access(hook, os.X_OK), "pre-push hook is not executable, so git would never run it"
    hooks_path = subprocess.run(["git", "config", "--get", "core.hooksPath"], cwd=ROOT, check=False,
                                capture_output=True, text=True).stdout.strip()
    assert not hooks_path, f"core.hooksPath={hooks_path!r} means git ignores .git/hooks"
    live = [ln.strip() for ln in hook.read_text().splitlines()[1:] if ln.strip() and not ln.strip().startswith("#")]
    assert len(live) == 1, f"the hook must do nothing but run the gates, found {live}"
    fake = tmp_path / "bin"
    fake.mkdir()
    log = tmp_path / "called"
    (fake / "python3").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{log}"\nexit 7\n')
    (fake / "python3").chmod(0o755)
    env = {**os.environ, "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}
    proc = subprocess.run([str(hook), "origin", "https://example.invalid/repo.git"], cwd=ROOT, env=env, input="",
                          check=False, capture_output=True, text=True, timeout=60)
    assert log.is_file(), f"the hook never ran python3: {proc.stdout}{proc.stderr}"
    args = log.read_text().split("\n")[:2]
    assert Path(args[0]).resolve() == (ROOT / "harness" / "node_converge.py").resolve() and args[1] == "--pre-push", args
    assert proc.returncode == 7, "the hook must return the gates' exit code"


def test_secret_scan_finds_nothing_in_the_repo():
    proc = subprocess.run([sys.executable, str(ROOT / "harness" / "secret_scan.py")],
                          check=False, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _live_lines(text: str) -> list[str]:
    """Workflow lines with comments removed (whole-line and trailing)."""
    out = []
    for line in text.splitlines():
        code = line.split(" #", 1)[0].rstrip()
        if code.strip() and not code.lstrip().startswith("#"):
            out.append(code)
    return out


# Plugins never autoload (an installed pytest11 plugin could rewrite outcomes); needed ones are named with -p.
PLUGINS = " -p pytest_asyncio.plugin" if "pytest-asyncio" in (ROOT / "pyproject.toml").read_text() else ""
TEST_CMD = f"PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml -o addopts={PLUGINS}"

ALLOWED_CI_STEPS = [
    "- uses: actions/checkout@v4",
    "- uses: astral-sh/setup-uv@v3",
    "- run: uv sync",
    "- run: uv run ruff check .",
    f"- run: {TEST_CMD}",
    ("- run: python3 harness/node_start.py --self-test && python3 harness/node_converge.py --self-test && "
     "python3 harness/secret_scan.py --self-test"),
]


# The one input any step may take: the checkout's full history and tags. The results tests read the prereg at each
# run's commit and check that commit is in main's history (tests/test_n21_results.py, tests/test_n41_results.py),
# which a one-commit clone cannot do (CI run 48762713084). This input only adds history; it cannot skip, filter or
# change a step.
CHECKOUT_INPUT = ["with:", "fetch-depth: 0"]


def _check_ci(text: str) -> None:
    lines = _live_lines(text)
    on = [ln for ln in lines if ln.startswith("on:")]
    assert len(on) == 1, "ci.yml needs a single top-level on: line"
    triggers = on[0].split(":", 1)[1].strip()
    assert triggers.startswith("[") and "push" in [t.strip() for t in triggers.strip("[]").split(",")], \
        f"push must be an unfiltered trigger, got {triggers!r}"
    assert not any(ln.strip().startswith(("branches", "paths", "branches-ignore", "paths-ignore"))
                   for ln in lines), "push must not be filtered by branch or path"
    assert not any(ln.strip().startswith(("continue-on-error", "if:", "- if:", "shell:")) for ln in lines), \
        "no step or job may be allowed to fail, be switched off, or run under another shell"
    for banned in ("PYTEST_ADDOPTS", "GITHUB_ENV", "GITHUB_PATH", "defaults:"):
        assert not any(banned in ln for ln in lines), f"{banned} in ci.yml could stop the steps from really running"
    assert [ln.strip() for ln in lines if ln.strip().startswith("runs-on:")] == ["runs-on: ubuntu-latest"]
    steps = [ln.strip() for ln in lines if ln.strip().startswith("- ")]
    assert steps == ALLOWED_CI_STEPS, f"ci.yml steps must be exactly the allowed list, got {steps}"
    assert not any(ln.strip().startswith(("env:", "run: |", "run: >")) for ln in lines), \
        "no env or multi-line scripts in ci.yml"
    # Inputs: exactly `with:` / `fetch-depth: 0` under the checkout step, and no other `with:` anywhere.
    assert sum(1 for ln in lines if ln.strip().startswith("with:")) == 1, "only the checkout step may take an input"
    at = [ln.strip() for ln in lines].index(ALLOWED_CI_STEPS[0])
    block = lines[at:at + 4]
    assert [ln.strip() for ln in block] == [ALLOWED_CI_STEPS[0], *CHECKOUT_INPUT, ALLOWED_CI_STEPS[1]], \
        f"the checkout step's only input must be fetch-depth: 0, got {block}"
    indent = [len(ln) - len(ln.lstrip()) for ln in block]
    assert indent[1] == indent[0] + 2 and indent[2] > indent[1] and indent[3] == indent[0], \
        f"fetch-depth: 0 must sit under the checkout step's with:, got {block}"


def test_ci_runs_ruff_and_pytest_on_every_push():
    _check_ci((ROOT / ".github" / "workflows" / "ci.yml").read_text())


@pytest.mark.parametrize("change", [
    ("      - uses: astral-sh/setup-uv@v3\n", "      - uses: astral-sh/setup-uv@v3\n        with:\n          version: x\n"),
    ("          fetch-depth: 0\n", "          fetch-depth: 1\n"),
    ("          fetch-depth: 0\n", "          fetch-depth: 0\n          ref: some-branch\n"),
    ("          fetch-depth: 0\n", "          ref: some-branch\n"),
    ("          fetch-depth: 0\n", "          fetch-depth: 0\n          fetch-tags: false\n"),
    ("        with:\n          fetch-depth: 0\n", ""),
    ("        with:\n          fetch-depth: 0\n", "    with:\n      fetch-depth: 0\n"),
    ("      - run: uv sync\n", "      - run: uv sync\n        env:\n          X: y\n"),
    ("      - run: uv run ruff check .\n", ""),
    ("    runs-on: ubuntu-latest\n", "    runs-on: ubuntu-latest\n    continue-on-error: true\n"),
])
def test_the_ci_guard_refuses_any_other_input_or_change(change):
    """The guard allows the checkout's fetch-depth: 0 and nothing else: each change here must still fail it."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    old, new = change
    assert old in text, f"the fixture no longer matches ci.yml: {old!r}"
    with pytest.raises(AssertionError):
        _check_ci(text.replace(old, new, 1))


ALLOWED_PYTEST_OPTIONS = {"testpaths", "asyncio_mode", "asyncio_default_fixture_loop_scope"}


def test_the_test_command_ignores_other_pytest_config_files():
    """Plugins off, `-c pyproject.toml -o addopts=`: a plugin, a pytest.ini, tox.ini or setup.cfg, or addopts, cannot make the run a no-op."""
    gates = (ROOT / "harness" / "gates.tsv").read_text().splitlines()
    assert f"tests\tboth\t{TEST_CMD}" in gates
    assert f"- run: {TEST_CMD}" in ALLOWED_CI_STEPS
    assert "pytest11" not in (ROOT / "pyproject.toml").read_text(), "a pytest11 entry point is a plugin in disguise"
    cfg = (ROOT / "pyproject.toml").read_text().split("[tool.pytest.ini_options]", 1)[1].split("\n[", 1)[0]
    keys = [ln.split("=", 1)[0].strip() for ln in cfg.splitlines() if "=" in ln and not ln.lstrip().startswith("#")]
    assert set(keys) <= ALLOWED_PYTEST_OPTIONS, f"unexpected pytest options in pyproject: {keys}"
    assert 'testpaths = ["tests"]' in cfg
