# Lessons

<!-- One entry per mistake that reached review. Say what happened, why, and the control that now prevents it (a gate, a test, a principle). A lesson without a control is a wish. -->

## L-1: (example) A test passed because it was skipped

**What happened:** A row flipped green while its proof test carried a skip marker.
**Why:** Nothing checked that a cited test actually runs.
**Control:** `node_converge.py` gate `proofs` fails any skipped test it is pointed at.

## L-2: A guard test passed because its condition was never true (carried over from inference-bench W0.1)

**What happened:** In W0.1 the only prereg check asserted only when `results/raw/` had files, so putting `[X]` back into prereg still passed every test. The test cited as its safety proof checked the helpers, not the guard. Two more tests (hook installed, CI triggers) passed on a hidden `return` in CI and on substring matches that a commented-out line still satisfied. The verifier caught all four by breaking the guarded thing and re-running.
**Why:** The tests were written to pass, not run against a broken input to see them fail.
**Control:** Every proof test is checked against a deliberate break before its row flips green: break the guarded thing, confirm the test fails, restore. Conditional guards get an unconditional twin (`test_prereg_has_no_placeholders_now`), and environment exits use `pytest.skip` so they show as skipped, never as passed.

## L-4: The hook test accepted a hook that could never run, and the proof gate missed runtime skips

**What happened:** The gpu-cluster-scheduler W0.1 verifier found two gaps.
- The pre-push hook test passed for a hook whose command was commented out (`exit 0` after it), and for a hook that was not executable, which git never runs.
- The `proofs` gate only read decorators, so a cited proof that called `pytest.skip()` at runtime still counted as "proven".
- Smaller gaps: `[XX]`, `[n]` and `___` slipped past the prereg check; `shell:` overrides and `PYTEST_ADDOPTS` in CI could stop pytest from really running; and the PRDs still showed `[X]` where the prereg had values.
**Why:** The tests checked that the right words were present, not that the thing would work.
**Control:**
- The hook test requires an executable hook whose last live line is the `exec python3 ... node_converge.py --pre-push` command.
- A new closing gate, `proofs-run`, runs every cited proof test with `-rs` and fails on any runtime skip.
- The prereg pattern is widened, and CI lines are checked for `shell:` and `PYTEST_ADDOPTS`.
- The PRDs quote the prereg values.

## L-5: Checks that look at text can be fooled by text; check behaviour and exact values

**What happened:** The train-to-serve and voice-rag-reference W0.1 verifiers fooled the L-4 checks:
- A hook with `exec true` or `[ 1 ] && exit 0` before the real line, a `#!/usr/bin/false` shebang, a wrong script path, or `core.hooksPath=/dev/null`.
- `addopts = "--collect-only"` in pyproject, which made every gate "pass" with LICENSE deleted.
- An empty prereg, or one with a threshold line deleted.
- Data-card licences of `TBD`, `-` or `http`.
- A truncated LICENSE.
- Writes to `GITHUB_ENV` in CI.
- A missing record of the NVIDIA service terms (voice-rag).
**Why:** The tests matched patterns in files instead of running the thing or comparing it with the exact value it must have.
**Control:**
- The hook test runs the real hook with a stand-in `python3` and asserts the exact call and the exit code passed through.
- `proofs-run` overrides `addopts` and requires a passed count of at least the number of cited tests, with no failures.
- The owner's threshold strings must appear verbatim in prereg, and the PRD must quote them.
- LICENSE is pinned by sha256.
- Data-card rows need `https://`, a recognised licence and "No" weights redistributed.
- CI bans `GITHUB_ENV`, `GITHUB_PATH`, `defaults:` and pytest `addopts`.
- The data-card and threshold tests are cited as proofs.

## L-6: Counting passes is not checking proofs; config files can empty a test run

**What happened:** In the second verifier round:
- A `tests/conftest.py` that deselected the cited proofs still passed `proofs-run`, because parametrized tests made up the count.
- A `pytest.ini` with `addopts = --co` turned the plain test gate into a no-op.
- The voice-rag service-terms check looked at the first matching line only, so whole bullets, or their links, could go.
- The licence allowlist matched substrings.
- The promotion rule wording was not pinned.
**Control:**
- `proofs-run` writes a JUnit report and checks every cited test by name: each must have run, and every parametrized case must have passed.
- The test command everywhere is `uv run pytest -q -c pyproject.toml -o addopts=`, so no other config file or addopts applies.
- Pyproject pytest options are allowlisted.
- CI steps must equal an exact list.
- Service terms are checked per bullet, with the official link.
- Licence cells must match exactly.
- The promotion rule strings are pinned.

## L-7: Code inside the test run can lie about the results; pin it

**What happened:** In the third train-to-serve round, a 7-line, ruff-clean `tests/conftest.py` with a `pytest_runtest_makereport` hookwrapper forced every outcome to "passed". Both the test gate and `proofs-run` passed with LICENSE deleted. A `runs-on:` pointing at a runner that does not exist would also have meant CI never ran.
**Control:**
- A new structural gate, `conftest`, requires every conftest.py to be pinned by sha256 in `harness/conftest.sha256`, so a new or changed conftest fails converge until its pin changes in review.
- The CI test pins `runs-on: ubuntu-latest`.
- Licence cells allow only a link, "HF metadata" or the Llama notice inside parentheses, and need at least one real licence.

## L-8: Installed pytest plugins load themselves; turn autoload off

**What happened:** In the fourth train-to-serve round, the same outcome-forcing hook, registered as a `pytest11` entry point, passed every gate.
**Control:**
- Every test command (gates.tsv, CI, and so proofs-run) runs with `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` and names any needed plugin with `-p` (inference-bench: `-p pytest_asyncio.plugin`).
- The `conftest` gate and the harness test fail on any `pytest11` in pyproject.toml.
- The bar for the gates is honest mistakes and cheap shortcuts. Code written to forge results is for diff review, which every push gets from the owner.

## L-9: Review the run before spending the GPU hours

**What happened:** A fresh pre-run review of N2.1, done before any Kaggle time was spent, found two problems:
- The CUDA 12 fallback (`vllm==0.32.0` from PyPI) would have pulled a CUDA 13 torch and failed to start.
- vLLM turns prefix caching on by default, so repeats of the same prompts would have hit the cache while every run recorded `prefix_cache=false`.

It also found:
- NaN GPU readings that broke the build
- an engine that could be orphaned when start was interrupted
- NaN in spread.json
**Why:** Mocks cannot show an engine's defaults or a wheel index's CUDA build. Those only show on the real stack.
**Control:**
- Every GPU node gets a pre-run review before the owner spends GPU hours.
- Engine features the run records (prefix cache, quantisation) are set explicitly in both directions, never left to the engine's defaults.

## L-10: Guards and caveats need tests, not just code and prose

**What happened:** The N4.1 verifier reproduced every number but failed the node:
- Deleting any of `run_set`'s refusals (busy cluster, GPU mix, prereg, jobcomp coverage) broke no test. One guard was also weaker than its message: a run whose jobcomp file lacked a polled job still passed.
- The fake SLURM listed finished jobs without `squeue -t all`, so the agent's flag was untested. Nothing asserted `poll_p50_s`.
- D-13 said the time limits overestimate runs "2x to 6x"; the subset gives 1.41x to 4.0x. The README credited SLURM's higher p50 to priority, when it is the 1 s scheduling tick compressed 30x. It did not say that backfill depends on the declared limits. An annotation still said that no second set had started, and it claimed load alone made the set fail.
**Why:** Mutation checks were run only on the cited proofs. Prose numbers were written from memory of the analysis, not recomputed, and nobody reread them after D-15 changed the facts.
**Control:**
- Every refusal in a run path gets a test that removes nothing else (stub cluster, as in `tests/test_n41_run_set.py`).
- Fakes reproduce the flags the real tool needs.
- Numbers quoted in caveats and decisions are checked against the results by a test (`tests/test_n41_caveats.py`).
- After an owner decision changes the facts, reread the annotations and decisions it touches.

## L-11: Vendor output was assumed, not read from the vendor's source

**What happened:** The N5.1 pre-run review found that `runbook-check.sh`, `02-cuda.sh`, the README and the test fake all expected cuda-samples' vectorAdd to print "Test PASSED". At the pinned tag (v13.5) it prints "Unified Memory: CPU and GPU answers match" (vectorAdd.cu line 128). On the real VM a working CUDA install would have failed runbook-check, and the paid session would have stopped before measuring anything. The same review found that the exporter's host label has been `hostname`, not `Hostname`, since 4.8.3.
**Why:** The expected strings came from memory of older samples, and the fake was written from the same memory, so the test agreed with the bug.
**Control:**
- Every expected output of a vendor tool comes from the vendor's source at the pinned version, and the README cites the file and line.
- `tests/test_n51_runbook.py::test_expected_sample_output_is_the_vendors_and_cited` pins each string with its source path and line, checks that the scripts and README use it, and fails on the old string.
- Fakes copy the vendor's strings from that table, never from memory.

## L-12: A safeguard was lost to a step of the runbook it protects

**What happened:** The auto-shutdown lived only in systemd's schedule, which is under `/run` and is cleared by the reboot that step 1 itself requires. Re-running step 0 would then have armed a fresh 240 min, so the stated $3.28 worst case did not hold. The pre-run review caught it.
**Why:** The safeguard was tested on its own, not across the steps of the runbook that run after it.
**Control:**
- The deadline is absolute and kept on disk (`/var/lib/gcs-runbook/deadline`); step 0 re-arms to it, never later, and powers off once it has passed. Tests drive it with a fake clock across a simulated reboot.
- Step 1 and the README say to re-run step 0 after the reboot, and a test checks both.
- A safeguard is checked against every later step that restarts, reboots or replaces what it relies on.

