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


## L-13: A decision promised an output that was never published

**What happened:** D-19 ("Why it loses", objection 1) and the N3.1 spec said the down-time split (down before bind, and from bind to start) was published. It was not in any run summary, set summary, verdict file or README line until the N3.1 verifier found the gap.
**Why:** The promise was written while the model was designed. Tests checked the outputs that the code produced, not the claims made in the prose, so nothing linked the two.
**Control:**
- Every "is published", "shows" or "is reported" claim in a decision or spec gets a test that finds it in the outputs: the field in the committed results and, where the claim says so, the line in the README (as `tests/test_n31_results.py::test_the_readme_publishes_the_down_split_for_every_policy`).
- When such a claim is reworded, the test changes in the same commit.

## L-14: A mutation count was claimed for a guard that had an untested key

**What happened:** N3.1's RUN-STATE said "64 of 64 mutations caught". Dropping only `inqueue` from the Volcano queue refusal (`running`, `pending`, `inqueue`, `unknown`) survived the full suite. The listed mutation had dropped three keys at once, and the `running` case caught it.
**Why:** The mutations were written per guard, not per key. A mutation that removes several keys is caught by any one of them, so it hides the keys that have no test.
**Control:**
- A mutation count is claimed only after a single-key mutation for every key in every refusal set (every tuple or set a guard loops over).
- The parametrised refusal tests list one case per key (`tests/test_n31_policies.py::test_each_leftover_state_is_refused`).

## L-15: A reviewer's numbers went into the repo without being reproduced

**What happened:** The first N3.1 review said the strict bind rule changes no committed number. It moves one job (j013-train in quota-preempt r1). The same review's placement counts (22/30, 15/32, 11/21) could not be reproduced and were quoted in the README. The re-review's explanation of the long quota-preempt admission waits ("victims terminating") did not hold either: the victims' pods were gone within 1.8 trace s.
**Why:** Numbers from a reviewer were treated as checked because a reviewer wrote them.
**Control:**
- A reviewer's number, count or explanation goes into the repo only after the builder reproduces it from the committed events with a test (as `tests/test_n31_results.py::test_quota_preempt_inference_waits_are_admission_and_post_preemption_delays` and `tests/test_n31_metrics.py::test_27_committed_gang_runs_were_never_all_bound_at_one_moment`).
- A number that cannot be reproduced is left out, and the report says so.

## L-16: A per-job metric was cut off for jobs that ran more than once

**What happened:** Partial-gang GPU time was defined in N2.1 as "GPUs held by members while another member waited". When N3.1 added re-run jobs, the code stopped counting at the first full placement, so a gang partly placed again after a Kueue re-admission added nothing (quota-preempt r1 j013-train: 1684.856 GPU-s missing, the 1684.56 GPU-s re-admission interval plus a 0.296 GPU-s eviction-teardown sliver). The median moved from 0.35 to 0.81 GPU-h once it was corrected.
**Why:** The N2.1 formula assumed one attempt per pod. The N3.1 extension kept that formula's cut-off and wrote a test ("later attempts add nothing") that pinned the gap as intended behaviour.
**Control:**
- Every per-job metric states, in the spec, what it does for retried, preempted or re-admitted jobs (N3.1 spec, "Metric extensions").
- A test with a re-admitted gang checks each per-job metric (`tests/test_n31_metrics.py::test_a_gang_waits_for_a_whole_placement_and_every_partial_interval_counts`), and a committed-events test lists exactly which jobs a change moves.

## L-17: A fake apt cannot reveal a missing compiler

**What happened:** Step 1 installed everything with `--no-install-recommends`, and every test passed against a fake apt-get. The pre-run review of a8de0db found that NVIDIA's `dkms` only Recommends `gcc | c-compiler` (it Depends on `kmod, dpkg-dev, make | build-essential, pahole, patch`), and the plain Ubuntu 24.04 cloud image has no compiler, so on the real VM the DKMS build of the driver module would have failed and the reboot would have brought back no driver.
**Why:** A stub that logs its argv and exits 0 shows which packages were asked for, never what installing them pulls in. `--no-install-recommends` turns every Recommends into "not installed", and only the package metadata says which of a package's needs are Recommends.
**Control:**
- When a step uses `--no-install-recommends`, read each package's Depends and Recommends in the repo's own Packages index and name what the step needs from Recommends explicitly (step 1 now installs `gcc` and `make`).
- Check the outcome a fake cannot fake before acting on it: step 1 stops before the reboot unless `dkms status` shows the nvidia module `installed` for the running kernel, and a test covers each way that line can be wrong (`tests/test_n51_runbook.py::test_driver_step_fails_clearly_when_the_module_is_not_installed_for_this_kernel`).

## L-18: A runbook gcloud command was never run before review

**What happened:** a7a0a8a added a regional L4 quota check to the runbook's fallback steps: `gcloud compute regions describe us-east4 --flatten=quotas --filter=... --format=...`. The pre-run review found that gcloud rejects `--filter` on a `describe` command, so the first command of a fallback launch would have failed on the day. Every test passed: they pinned the text of the line, not whether gcloud accepts it.
**Why:** The line was written from memory of the flags and went into a READY candidate without being run. A string test cannot tell a command gcloud accepts from one it refuses.
**Control:**
- Every new or changed gcloud line in the runbook is run read-only (a `describe`, `list` or `--help` against the real project) before the pre-run review is asked for READY, or it is marked untested in the README and the review is told so. A line that creates, changes or deletes anything is never run to test it; its flags are checked against `gcloud <command> --help` instead.
- The quota check is now `gcloud compute regions describe $REGION --flatten=quotas --format="csv[no-heading](quotas.metric,quotas.limit,quotas.usage)" | grep '^NVIDIA_L4_GPUS,'`, and a test fails if any `gcloud ... describe` line in the README carries `--filter` (`tests/test_n51_land.py::test_the_readme_regional_quota_check_is_a_command_gcloud_accepts`).

## L-19: An unattended create outlived the orchestrator's attention

**What happened:** On 2026-12-08 the orchestrator started an unattended laptop loop that retried the create over all 11 D-27 zones every 15 min. At 21:54Z it created `gcs-n51` in us-central1-b. The orchestrating session was blocked on an open question to the owner (about another repo) and handled no events for about 7 h. Nobody copied the repo or ran step 0, and at 01:54Z Compute Engine deleted the VM at its 4 h cap. The cap worked: about $2.90 was spent, not more. But the one approved session was lost, with nothing measured.
**Why:** The loop's job ended at the create. Nothing watched the paid VM after that except the 4 h cloud cap, which bounds the cost but cannot save the session. A blocking question stopped the orchestrator acting on what the loop did.
**Control:**
- The capacity retry is `runbook/retry-create.sh`, never a hand-made loop. After `CREATED` it hands over at once to an idle guard: if step 0's deadline file is not on the VM within 20 min (ssh never working counts as not found), the guard deletes the VM it created (checked by `creationTimestamp`) and logs `IDLE-DELETED <zone>`. An idle VM then costs about $0.26 typical, about $0.75 at worst, instead of $2.90; it runs to the $2.90 cap whenever the guard cannot delete it. The 4 h cap stays the outer bound.
- The orchestrator asks the owner no question while a paid retry or guard runs (runbook/README.md, "Retry for capacity (laptop, unattended)").
- Tests: `tests/test_n51_retry.py` (zone order and subnets, every stop and continue case, the session file and launch check, each guard outcome, the cap flags on every create, and the README rule).

## L-20: The guard held back the CREATED signal it was built to give

**What happened:** d3f09df ran the idle guard inside `retry-create.sh`, after `CREATED <zone>`. The pre-run review found that a background task tells the orchestrator nothing until it exits, so the orchestrator would have learned of the VM only when the guard ended, up to 20 min later, with the VM already deleted: the L-19 failure again, at a smaller price. It also found no mechanical one-session limit (an `IDLE-DELETED` session could be followed by a second paid create under the same go), single tries where gcloud often fails once (the `creationTimestamp` read, the describe, the delete), no record of a guard killed mid-window, a laptop free to sleep, an insert that errors but still lands left unguarded, and a key expiry recomputed on every ssh.
**Why:** The script was designed as one process with one exit, and the hand-off to the orchestrator was assumed rather than traced through how a `run_in_background` task reports. Every outcome was tested, but only in that one-process shape.
**Control:**
- `retry-create.sh` starts `runbook/idle-guard.sh` as its own detached process (`nohup caffeinate -is`), prints `CREATED <zone> IN=<dir> GUARD-PID=<pid> GUARD-LOG=<file>` and exits 0 at once; the orchestrator then arms a `run_in_background` watcher on the guard log, which ends on any terminal token or when the guard PID is gone (runbook/README.md, "Retry for capacity (laptop, unattended)").
- One session per go is enforced: `~/.gcs-n51-created` is written at `CREATED` and the script refuses to start while it exists, unless `--new-go` names a newer "Owner's go" heading in RUN-STATE.
- Retries on the reads and the delete, an EXIT trap that logs `GUARD-ABORTED`, `CREATED-AFTER-ERROR` after a create error, one `KEY_EXP` per session, and a hermetic suite (fake gcloud, pgrep and caffeinate): `tests/test_n51_retry.py`.

## L-21: The hand-off was tested for how the scripts end, not for how the session around them stops

**What happened:** the second pre-run review of 756bd9a found that the detached guard still shared the background task's process group, so the process-group kill that ends a task's shell would have killed it and left the VM to run to the 4 h cap. It also found: stops after a doubtful create (an error, a VM seen afterwards, a pending insert) that neither adopted the VM nor counted the go as used; no trap and no time-out while a create was in flight, so a stopped retry left an insert of unknown outcome with no record; an ssh poll inside a command substitution that held the guard's TERM trap for up to 90 s; a guard given an empty creationTimestamp behind a normal `CREATED`; date-only go headings that a later go on the same day could not pass; commands after `CREATED` that assumed one long-lived shell, while each of the orchestrator's Bash calls is a fresh shell; and a /32 firewall rule never compared with the laptop's current IP.
**Why:** every outcome was tested as the script's own control flow (exit codes, tokens, files). What was not modelled is the environment that stops or outlives it: how a background task is killed (signal, process group), how the orchestrator runs commands (a fresh shell each time), and what on the cloud side a laptop change breaks (the firewall's source range).
**Control:**
- The guard starts in its own session and process group (perl `POSIX::setsid`); a test kills the retry's whole process group and checks the guard lives on and has its own pgid.
- Once a create has been sent, every stop that may have left a VM writes the MAYBE gate (`~/.gcs-n51-created` with `CREATED=MAYBE`); a signal mid-create is trapped, the create stopped and checked; each create has a 10-minute time-out; `~/.gcs-n51-inflight` covers a copy killed outright.
- Every gcloud call of the guard is cut off by a time-out and runs in the guard's own shell, so its traps fire at once.
- Every laptop command after `CREATED` that uses a session value starts with `source ~/gcs-n51-session.env &&` (a fresh shell has none), and the session file holds IN and the guard's pid and log.
- The firewall rule's /32 is compared with the laptop's public IPv4 before any create and again at `CREATED`.
- Tests: `tests/test_n51_retry.py` (group kill, MAYBE gate, signal and time-out mid-create, killed copy, hung describe, delete and ssh, stamps in go headings, the session file, the firewall check).

## L-22: The agent's session ends, not just the scripts: the laptop's sleep and its process tree are part of the run

**What happened:** the third pre-run review of 3212e13 found that after `GUARD-RELEASED` nothing kept the laptop awake (the guard's `caffeinate` ends with the guard, and pmset sleeps the laptop after 30 min idle on AC), so a session left to run steps 1 to 6 could stall with the VM billing. It also found: a guard started with `perl setsid` but as a child of the retry, so a task runner that kills a task by walking its children by ppid (not by process group) killed the guard in the window between its launch and the retry's exit; no one to finish the check when the retry itself was SIGKILLed mid-create (the next start only read the inflight file, and only after the lock, so its message spoke of the lock, not of a VM that may exist); `--new-go` accepting any "Owner's go" stamp, so the old, used go of 2026-12-08T19:30Z could open a session and the newest go a second one; untimed instances and operations lists that held the retry, and a TERM to it, for good; a TERM between rounds that skipped the hidden-VM check; a step-0 line from the laptop whose `$(...)` would have run on the laptop; the guard's describe and delete giving up after 5 and 3 quick tries; test-hook variables a real run would have obeyed silently; and the guard's first ssh racing the orchestrator's first scp to push the same key into the project metadata.
**Why:** L-21 modelled how a background task is stopped (a signal, a process-group kill) but still assumed the orchestrating session stays alive and attentive between events. It need not: the agent's turn ends, its tool can kill a task's whole process tree, and the laptop can sleep. Each of those ends the run as surely as a script's own exit, and none of them runs a trap.
**Control:**
- Every long-lived helper (the watchdog, the guard, the session watch) is started by a double fork (perl forks, the child calls setsid and execs, the parent exits at once), so it is reparented to launchd at once; tests SIGKILL the retry's ppid tree during the firewall re-check and before `GUARD-START`, and the guard lives on.
- A watchdog, started the same way before the first create, finishes what a SIGKILLed retry left: the 2-minute check (adopt a VM that landed, else the MAYBE gate) or the hidden-VM check, and removes the dead retry's lock; tested with a SIGKILL mid-create and with a TERM then a SIGKILL inside the 2-minute check.
- After `GUARD-RELEASED` the session watch holds `caffeinate -is` until step 7 ends it or the VM is gone, and deletes a stopped VM within one poll.
- `--new-go`, and the GO in the gate, is the newest "Owner's go" stamp in RUN-STATE and nothing else.
- Every gcloud call of the retry has a time-out, a noted signal at any point after a create runs the hidden-VM check, test hooks are refused unless `GCS_TEST_HOOKS=1`, and the key is pushed once at `CREATED`.
- Tests: `tests/test_n51_retry.py` (the third-review block).

## L-23: A kill was tested for whether the guard survived, not for whether the next reader could still find it

**What happened:** the fourth pre-run review of 4a3bce3 (READY) killed the retry's ppid tree and process group at every stage. The guard survived each kill, but a kill before `GUARD-START` or during the firewall re-check left a session file with no GUARD_PID or GUARD_LOG and no `CREATED` line anywhere, so the README's watcher ended at once and the runbook would have read a healthy guarded VM as `GUARD-ABORTED`. A kill between the guard's fork and its pid record let the watchdog start a second guard and push a second key. A kill during the first firewall check left a stale lock, because the watchdog started after it. The session watch deleted a stopped VM with its disk, where the owner wanted the disk kept to copy results off, and it would have taken the VM's own step-7 or cap deletion (which shows `STOPPING`) for a stop.
**Why:** L-22's tests asserted that a helper process lives on after the kill. They did not assert what the orchestrator needs next: the files it reads (the session file, the `CREATED` line) and the one guard it watches. A survivor nobody can find is no better than a dead guard.
**Control:**
- Each helper records itself where it will be looked for: the guard appends its own GUARD_PID and GUARD_LOG to the session file at `GUARD-START`; the fork's parent records the guard's pid in the inflight file before the guard may exec; the inflight file stays until the `CREATED` line is printed, and the watchdog prints that line itself after a kill.
- Every helper that cleans up starts before the state it cleans up (the watchdog before the lock).
- A delete that the owner did not ask for in full (the disk) follows the owner's answer, and a state the VM's own deletion also shows is never treated as a fault.
- Tests: `tests/test_n51_retry.py` (the fourth-review block): each kill point ends with one guard, the watchdog's `CREATED` line and a README watcher that waits on that guard.

## L-24: The orchestrator opened a question widget while a paid retry ran, and the second session was lost unused

**What happened:** on 2026-12-09 the orchestrating session started `runbook/retry-create.sh` at 15:50:36Z under the owner's go of 2026-12-09T05:00Z, whose condition was no question to the owner while a paid retry or guard runs. At about 17:50Z the orchestrator itself opened a question widget to the owner about another repo. The retry got capacity in us-west1-c in round 11 (creationTimestamp 18:32:48Z), passed the launch check, pushed the key and handed the VM to the idle guard at 18:33:34Z, all as designed. The orchestrator was blocked on the widget until about 03:20Z on 2026-12-10, so nobody copied the repo or ran step 0. At 20 min the guard deleted the VM with its disk (`IDLE-DELETED`, 18:54:42Z). The guard worked: $0.26 was spent, not $2.90. The session the owner approved was used up all the same, with nothing measured. The first session (L-19) was lost to a blocking question too.
**Why:** the no-question rule lived only in the README and RUN-STATE as prose for the orchestrator to remember. Nothing checked it at the moment a question was opened. The question was about another repo, so the orchestrator did not link it to this repo's paid retry. A question widget blocks the session until the owner answers, whatever it is about, including a follow-up to a question the owner asked for.
**Control:**
- While a paid retry, its watchdog, the idle guard or the session watch runs, the orchestrator opens no question widget, including a follow-up to one the owner asked for. It puts questions in plain text in its reply and goes on handling events.
- Before any question widget, the orchestrator runs `bash runbook/question-check.sh` (runbook/README.md, "Retry for capacity", "No question while it runs"). It is read-only and free: it reads the laptop's process table (`pgrep -lf 'runbook/(retry-create|idle-guard)[.]sh'`) and whether `~/.gcs-n51-inflight` exists. It prints `QUESTION-FREE ...` and exits 3 while any of them runs or a create may be in flight (it fails closed if pgrep cannot answer), and `QUESTIONS-OK` (exit 0) otherwise. It does not change the create, guard or delete logic.
- Tests: `tests/test_n51_retry.py` (the L-24 block: each helper kind, the in-flight file, pgrep failing, a real process named like the guard, read-only, the README and RUN-STATE text, and the compute-log row counted by both cap counters).
- Follow-up, recorded and not done: a checklist only helps when the orchestrator runs it. The control the session cannot forget is a Claude Code `PreToolUse` hook on the question tool that runs `runbook/question-check.sh` and blocks the call on exit 3. It changes the owner's Claude Code settings, so the owner sets it up or approves it. Also not done: a "question-free" reminder line printed at `CREATED`, because it would change the reviewed `retry-create.sh`; the check above covers the same moment.
- Also found while logging this session: the first session's compute-log row had text in its hours and cost cells, so `make land-vm` (`gcs.landvm`) skipped its $2.90 without a word, and the GC-05 contract test would have failed on it as "not a number". The cells are plain numbers now, and a test reads every `realvm-` row with both counters. Follow-up for the engineering manager: `gcs.landvm` should refuse or warn on a `realvm-` cost that is not a number, not skip it.

## L-25: The image's kernel moved under a pinned driver, and nothing checked the kernel before the build

**What happened:** the runbook pinned every NVIDIA package (driver 620.70.10, CUDA 13.5.1-1, the container toolkit, the exporter by digest) but took the kernel from the image family `ubuntu-2404-lts-amd64` on the day. On 2026-12-10 that image booted 7.0.0-1021-gcp. Step 1 installed the pinned driver, and its DKMS build failed for that kernel (`nvidia-uvm/uvm_dmabuf_test.c:291`, implicit declaration of `dma_buf_move_notify`, `-Werror`); 620.70.10 is the newest `nvidia-open` in NVIDIA's repository, so no pinned driver could fix it. Step 1's dkms check stopped the run before the reboot (L-17), and the orchestrating session then changed the kernel to 6.8.0-1077-gcp mid-session, by hand and without a review. That hand fix had two faults of its own: its purge line named a package that does not exist (`linux-gcp-headers-7.0.0-1021`; the real one is `linux-gcp-7.0-headers-7.0.0-1021`), so apt refused the whole line and purged nothing while `|| true` hid it, and it held `linux-headers-gcp` and `linux-gcp`, which then had to be unheld before they could be purged.
**Why:** a pin holds only what it names. The kernel was listed in `versions.env` as "not pinned (from the provider's image on the day)", and the pre-run reviews noted that Ubuntu's noble GCP kernel was now 7.0 but checked only which compiler it needed, not whether the pinned driver builds for it. The laptop tests stub `uname -r` with any kernel name, so no test could see the difference between a tested kernel and an untested one.
**Control:**
- The kernel is a pin like the others: `GCS_KERNEL_SERIES=6.8` and `GCS_KERNEL_VERSION=6.8.0-1077-gcp` in `runbook/versions.env` (D-28).
- Step 1 checks the kernel before it installs anything: it refuses a running kernel outside the series, and headers installed for a kernel outside it (DKMS builds for every kernel with headers), and says to run step 1a.
- Step 1a (`runbook/01a-kernel.sh`) installs the pinned kernel, purges only packages dpkg reports as present (never a name it guessed; for the driver, only packages not in dpkg's `installed` state), holds only `linux-image-gcp`, purges the `linux-gcp` and `linux-headers-gcp` metas and every other headers package, points GRUB at the pinned kernel and checks `grub.cfg` has its entry and the `Advanced options for Ubuntu` submenu before asking for the reboot; it refuses `GRUB_DISABLE_SUBMENU=y` or `true`.
- After each reboot (step 1a, step 1) the README checks the reconnect reached the rebooted system before step 0 runs again: the boot id changed and `uname -r` is the pinned kernel. In the third session a retried ssh reached the old system after `systemctl reboot`, and a step-0 run went on the old kernel (RUN-STATE).
- A fix made on a paid VM mid-session is recorded as a deviation from the reviewed runbook, with its exact commands and log, and goes back into the scripts with tests and a fresh review before the next session.
- Tests: `tests/test_n51_runbook.py` (the L-25 block: the refusal in step 1 for each kernel and headers case, step 1a on the day's package state, its idempotency, its GRUB check, and the README and versions.env text).

## L-26: The laptop scripts were tested only on the laptop's tools, and CI runs Linux

**What happened:** CI run 48762713084 on main ac87b7b failed 70 tests. 68 were in `tests/test_n51_retry.py`. The runner (Ubuntu 26.04) has uutils `date` and procps `pgrep`, and the runbook's laptop scripts used BSD forms only. `date -u -v+8H` (the ssh key's expiry) failed under `set -e`, so every create in the suite ended as `CREATED-UNGUARDED`. `date -j -u -f` (reading a creationTimestamp or `--created-before`) returned nothing, so on Linux the guard could not tell its own VM by a bound and the session watch could not tell the 4 h cap had passed. procps `pgrep -lf` prints the process name, not the command line, so `question-check.sh` still said `QUESTION-FREE` but named every helper `retry`. The other two failures were the results tests reading old commits from a one-commit clone.
**Why:** the scripts were written for and run on macOS. The suite passed there and nobody ran it where CI runs it, and the CI checkout's depth was never compared with what the results tests read.
**Control:**
- `retry-create.sh` and `idle-guard.sh` detect BSD `date` once (`BSD_DATE`). On macOS they run the same BSD commands as before. Elsewhere `utc_epoch` checks the stamp's exact shape before `date -d` (which reads `''` as today's midnight), so an unreadable stamp stays empty, and the key expiry is `date -d "@<now + 8 h>"`. `question-check.sh` uses `pgrep -af` on Linux and `-lf` elsewhere (on macOS `-a` means "match the ancestors too").
- Tests: `tests/test_n51_retry.py` (the portability block: both scripts carry the same helpers, true epochs and empty for bad stamps on the platform the suite runs on, the BSD forms are what macOS runs). The question-check tests expect the platform's pgrep flag.
- ci.yml's checkout takes `fetch-depth: 0`, and the W0.1 guard allows that one input and no other (`test_the_ci_guard_refuses_any_other_input_or_change`).
- A script that runs on the laptop and is tested in CI is run on Linux (ubuntu:26.04 in Docker on the `colima-gcs` context) before it is called done.
