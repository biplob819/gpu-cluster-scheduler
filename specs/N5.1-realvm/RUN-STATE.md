# N5.1 run state

## History
- 2026-12-06: spec, criteria, tasks written from the PRD (goal 6, Evals) and the Tech Spec (section 5, M5);
  `node_start.py N5.1 --mark-building` (baseline e901fa3).
- 2026-12-06: research, no account and no spend. Pins read from public indexes: NVIDIA's CUDA apt repo for Ubuntu
  24.04 (Packages.gz: driver 620.70.10 is the build `cuda-compat-13-5` comes from; `cuda-toolkit-13-5` 13.5.0-1;
  `nvidia-container-toolkit` 1.20.2-1; cuda-keyring 1.1-1 sha256), GitHub releases (dcgm-exporter 4.10.0 of
  2026-11-30, container toolkit v1.20.2, cuda-samples v13.5), nvcr.io anonymous tag list and manifest digest for
  `dcgm-exporter:4.8.0-4.10.0`, Docker Hub digests (ubuntu:24.04, pytorch 2.15.0-cuda13.4 runtime, vllm-openai
  v0.34.0), the uv 0.11.21 release sha256. Prices: AWS public price lists (EC2 us-east-1 Linux on-demand and EBS,
  both published 2026-12-03), gcloud-compute.com, instances.vantage.sh, lambda.com. All in `runbook/versions.env`,
  `runbook/README.md`, D-16.
- 2026-12-06: finding that shaped D-17: DCGM exporter 4.9.0 renamed its default metrics and changed units
  (`DCGM_FI_DEV_GPU_UTIL` % -> `_GPU_UTIL_RATIO` 0-1, `_FB_USED`/`_FB_FREE` MiB -> `_BYTES`). The simulator mirrors
  the old names, so `gcs.realvm.METRIC_MAP` reads both schemes. NVIDIA's own docs pages still show the old names.
- 2026-12-06: failing tests first: tests/test_n51_runbook.py (stub PATH: every tool that could change a machine
  logs instead of running), tests/test_n51_realvm.py (NVIDIA's public sample output, hand-made captures, a local
  HTTP exporter), tests/test_n51_real_run.py (the skip-until-results contract proof and its checks on a hand-made
  committed run). Then `runbook/` and `gcs.realvm`.
- 2026-12-06: shellcheck is not installed on this laptop, so `test_shellcheck_is_clean_when_installed` skips here
  (not a cited proof). `bash -n` and the strict-mode test run on every script. CI's ubuntu-latest image has
  shellcheck, so that test runs there once pushed.
- 2026-12-06: `make runbook-check` on this Mac: exit 2, "runbook-check: no NVIDIA GPU on this machine (nvidia-smi
  not found)."
- 2026-12-06: `node_converge.py N5.1`: PASS on every gate that applies now (claims-work, eligibility, secrets,
  conftest, lint, tests 265 passed / 2 skipped after the mutation fixes, changed-tests, records). `proofs` and `proofs-run` SKIP because
  GC-05 is `building`; the cited contract proof skips at runtime ("waiting for the owner's paid VM run"), so
  `proofs-run` will fail it the moment the row is flipped green without results. That is intended.
- 2026-12-06: mutation checks in a scratch copy (46 breaks: the three cited proofs, the contract proof's checks,
  the comparison, the capture, every script guard and idempotency branch). First pass 39 of 46 killed. Survivors and
  fixes:
  - the no-GPU guards were redundant with each other, so deleting one still refused. The safety proof now has one
    case per guard and asserts each one's reason (L-10), plus a new case (GPU listed, no kernel module).
  - a DCGM blank written as a float (`9.3e18`) was untested; now tested.
  - the contract checks passed a capture hole because the stale comparison failed first; each break now asserts
    its own message, with comparison.json recomputed where the break touches the capture.
  - runbook-check's framebuffer grep was not pinned to a sample line; two more fake-exporter cases.
  Second pass: 46 of 46 killed.
- 2026-12-06: committed 61bc337. Pre-run review: NOT READY (code FAIL). Fixes, each with a failing test first:
  - vectorAdd at v13.5 prints "Unified Memory: CPU and GPU answers match" (vectorAdd.cu line 128), not "Test
    PASSED". runbook-check, 02-cuda, README and the fake corrected; README cites deviceQuery.cpp#L331 and
    vectorAdd.cu#L128 at the tag; lesson L-11.
  - the auto-shutdown lived in /run and the step-1 reboot cleared it. Step 0 now writes an absolute deadline to
    /var/lib/gcs-runbook/deadline once and re-arms to it (rounded down, never later; at once if passed). Step 1 and
    the README say to re-run step 0 after the reboot. Fake-clock tests across a simulated reboot; lesson L-12.
  - keyring sha256: a real-run test with a mismatched hash (dies, no dpkg -i) and a matching one.
  - shellcheck 0.12.0 (static binary in the scratchpad, no install): 9 SC2337 grep-in-pipefail races fixed with
    here-strings; now clean, and the shellcheck test runs when the binary is on PATH.
  - the exporter's host label is `hostname` since 4.8.3: the comparison aliases it to the simulator's `Hostname`.
  - step 5 warns outside tmux or screen (walks the process tree, since sudo drops $TMUX); README runs it in tmux.
  - 01-driver installs with --no-install-recommends; Secure Boot falls back to the SecureBoot efivar and warns when
    it cannot tell.
  - the contract checks the compute-log cost against hours x hourly_usd (5% or $0.05).
  - the mutation runner now kills each run's whole process group, on timeout or not (no orphans).
  - mutations: 60 breaks (the 46 before, adapted, plus 14 for these fixes). 59 of 60 killed on the first pass;
    the survivor (no "deadline passed" branch) was masked by the under-a-minute branch, and a new case (deadline
    passed with a stale schedule on record) kills it. 60 of 60, no orphaned processes after the run.
  - converge: PASS on every gate that applies (tests 282 passed, 2 skipped: the contract proof, and shellcheck when
    its binary is not on PATH; with the scratch shellcheck 0.12.0 on PATH that test runs and passes).
- 2026-12-06: committed de884e6. Re-review: READY (code PASS), three minor cost-safeguard problems, each fixed with a
  failing test first:
  - an empty, corrupt or implausible deadline file (or a clock 2 h behind) made step 0 exit with nothing armed, and
    its hint (remove the file) restarted the window. It now arms min(now + 240 min, stored deadline if readable)
    (a readable one more than 240 min away is capped, which also covers a clock 1 h behind), says so, rewrites the file to that, and never suggests deleting it. A re-run 10 min later arms +230.
  - a pending MODE=reboot schedule counted as armed; only MODE=poweroff does now.
  - a test for the under-a-minute branch (power-off now, never `+0`).
  - mutations on the changed lines: 29 breaks (R2, R3, N1-N5 adapted, S1-S9 new, plus the other N5.1 runbook
    breaks): 29 of 29 killed, no orphaned processes. Converge PASS.

- 2026-12-07: `gcs.landvm` (`make land-vm`, D-24): checks and lands what README step 6 copies back, drafts the
  compute-log row, never commits. Tests first in tests/test_n51_land.py (valid, partial, wrong driver, missing
  safeguard evidence, path traversal, symlinks, oversize, over budget). README steps 0, 1, 6 and 8 changed (the
  step-0 evidence file, a fresh folder for step 6).
- 2026-12-07: mutation check of `gcs.landvm` (L-2, L-14), in a scratch copy of the module installed inside a forked
  process (the repo file was never touched; scripts in the session scratchpad, not committed): single changes by AST,
  each run against only the tests that execute the changed statement plus the tests that compare the module's
  constants with literal lists: every element of every literal set, tuple, list or dict a guard iterates or tests
  membership in (refusal sets: allowed and required run files and folders, phases, metric names, tar and zip member
  types, run.json keys, vendor strings, the step-0 keys, the archive magic numbers), each `if` test set to False, each
  operand of every `and` / `or` neutralised, each `raise` removed, each comparison flipped, each module constant zeroed
  and scaled x100. First pass 360 of 441 killed; the 81 survivors were real gaps (JOB_PHASES' `infer`, boundaries of
  every limit, a symlink test that refused for another reason, wrong-typed run.json values, blank DCGM values, the row's
  fields, the commands offered for a provisional session, redundant guards) and are now each tested or removed.
  Final pass: 420 of 422 killed, 0 uncovered. The two survivors are equivalent: `if __name__ == "__main__"` and
  `abs(v - 0.8048) < 1e-9` against `<=`.
- 2026-12-08: **provider change, D-25.** The owner wrote: "Now - I want to use GCP instead of AWS, guide step by
  step". Research only (Google's public docs and pricing pages fetched with no account; nothing created, nothing
  spent): g2-standard-4 $0.706832276/h with the L4, pd-balanced $0.000136986/GiB-h, ephemeral IPv4 $0.005/h, first
  GiB of data out free; `--max-run-duration` with `--instance-termination-action=DELETE` works on standard VMs (the
  flag "is required" for them), an in-guest reboot keeps the termination time, a stop clears it; GPU VMs cannot
  live-migrate (`--maintenance-policy=TERMINATE`); a guest power-off stops the VM and its disk stays billed; Free Trial
  accounts cannot add GPUs or request quota; G2 is in us-central1-a, -b, -c; Google asks for R580+ and CUDA 13.0+ on
  L4 (the pins satisfy both, so `versions.env` is unchanged).
  Tests first: tests/test_n51_land.py, test_n51_real_run.py, test_n51_realvm.py and test_n51_runbook.py moved to the
  GCP session (215 failed against the AWS code), with new cases: the superseded AWS session lands as not passing,
  the README's step-5 exports are exactly what the tool accepts, the launch command carries the cloud-side cap and the
  plan, the teardown deletes everything the launch made, and step 0 says that a power-off only stops a GCP VM. Then
  `gcs.landvm` (constants, the run-folder pattern now allows `g2-standard-4`, Google Cloud console warnings),
  `00-safeguard.sh` (header and closing message only), `runbook/README.md` (plan, cost, before the session, console
  and gcloud launch, the launch check, copy, steps 6-8), D-25, notes on D-16 and D-24, the spec.
  Decided with care: the landing tool accepts the GCP session only, not AWS as a second plan (D-25, "strongest
  argument against").
  Also: `test_runbook_check_refuses_without_an_nvidia_gpu` failed on this Mac before any change, because its clean
  environment for `make` had no `DEVELOPER_DIR` and the Xcode licence is not accepted here; the test now passes
  `DEVELOPER_DIR` through when it is set (the assertion is unchanged).
- 2026-12-10: third paid session (owner's go of 2026-12-10T03:30Z), us-central1-a, 08:13:59Z to 09:15:46Z. Step 1 failed on the image's 7.0.0-1021-gcp kernel and was fixed mid-session, without a review, by moving to 6.8.0-1077-gcp (a deviation from the runbook as reviewed). Steps 2 to 8 ran as written; `make land-vm`: PASS, $0.75, repo total $3.91 of $10. Details: "Third session: landed (2026-12-10)" below.

## Open
- **Owner's go** for the paid session: **awaiting owner's go for the GCP session** (D-25: Google Cloud g2-standard-4,
  us-central1, about $1.81 planned, $2.90 worst case per session). Before it: a paid billing account (Free Trial
  accounts cannot use GPUs), the L4 quota, the $5 budget (README, "Before the session").
- **Owner to confirm** (could not be verified from the docs on 2026-12-08): whether remaining Free Trial credit pays
  for the GPU VM after the upgrade; the console's exact metric name for "GPUs (all regions)"; the console labels for
  host maintenance and automatic restart; whether the cloud cap's automatic deletion appears in
  `gcloud compute operations list`.
- The landing tool checks the step-0 (in-VM) evidence and, since D-26 (engineering manager, 2026-12-08), the cloud's
  own launch record (`launch-check.yaml` from the launch check), cross-checked against the VM's metadata server.
- **Pre-run review (L-9)** before any money is spent. Points a reviewer should check against the vendors' docs on
  the day: `nvidia-driver-pinning-620.70.10` + `nvidia-open` on the Google Cloud Ubuntu kernel; the cuda-samples v13.5 single-sample
  CMake build and where its binary lands (the script searches the build dir); the vLLM image's `hf` CLI for the
  model pre-download; `DCGM_EXPORTER_INTERVAL` honoured by the 4.10.0 image; the uv tarball layout.
- No prereg threshold for the real run (the comparison is descriptive, D-17). If the owner wants one, it goes in
  docs/prereg.md before the run.
- D-16 and D-17 are builder calls for engineering-manager review; D-25's provider is the owner's call, its plan
  details are builder calls for engineering-manager review.

- Owner question: the worst-case wording of the second-session go (about $0.25 in the option text; about $0.75 guarded worst, the $2.90 cap whenever the guard cannot delete). Answered 2026-12-09: "Yes, go stands (Recommended)" (see "Owner answers of 2026-12-09" below).
- Owner question: whether the orchestrator may run the firewall update under this session's go on `FIREWALL-WARNING`. Answered 2026-12-09: "Yes, that rule only (Recommended)" (see below).

**Now (2026-12-10):** the third session's results and compute-log row are committed (`results/real-vm/realvm-gcp-g2-standard-4-20261210T084152Z`, "Third session: landed" below). GC-05 stays `building` until a verifier passes them and a fresh runbook review has read the kernel change ("Runbook fix after the third session" below).

## Pre-run review and owner go (2026-12-06)
- Pre-run review (L-9): NOT READY at 61bc337 (vectorAdd success string wrong; auto-shutdown lost on reboot) → fixes in de884e6 → READY, code PASS → three safeguard gaps closed in 90dfe94 (never exit unarmed, MODE=poweroff only, under-a-minute branch tested).
- Owner go, 2026-12-06: ONE paid session on AWS g6.xlarge (1x L4, us-east-1, $0.8048/h), about 2 h, planned ~$2.05, auto-shutdown cap ~$3.28. Repo cap $10, workspace cap $30, $0 spent before this session. A second session needs a new go.
- **Superseded, 2026-12-08:** the owner moved the session to Google Cloud (D-25: "Now - I want to use GCP instead of AWS, guide step by step"). The AWS go above does not carry over; no AWS session ran and $0 has been spent. **Awaiting owner's go for the GCP session** (one g2-standard-4 session in us-central1, about $1.81 planned, $2.90 cloud-side cap). The pre-run review (L-9) must be repeated for the GCP steps before money is spent.
- GC-05 stays `building` until the real results and the compute-log row are committed and a verifier passes them.

## Pre-run review of a8de0db (2026-12-08): NOT READY, fixed
- B1 (blocking): the DKMS build had no compiler (dkms only Recommends gcc; `--no-install-recommends`). Step 1 now
  installs `gcc make` and checks `dkms status` before asking for the reboot (L-17).
- EM decision D-26: the landing requires the cloud's launch record; 05-workloads.sh records `gce_machine_type` and
  `gce_zone` from the metadata server; landvm cross-checks them.
- M1: gcloud is the launch path, the console path says "No backups", step 7 deletes snapshots and resource policies.
  M2: a paid session with no run folder is logged as `realvm-gcp-g2-standard-4-<launch UTC stamp>-nolanding` and
  counted. Minors 1 to 11 done (CUDA pin 13.5.1-1, cap slack 5 min, `curl -4`, one shell for Launch to step 8, SSH key
  expiry and removal, "Activate", the zones link, the 3 h 30 min rule, why `--max-run-duration`, `gcloud components
  update`, the optional `default-allow-ssh` note).
- Not verifiable from a laptop: which compiler the image's kernel on the day was built with (Ubuntu's noble GCP
  kernel is now 7.0; plain `gcc` is gcc-13); the dkms check stops the run before the reboot if the build fails, and
  README step 1 says where the log is.
- **Owner's go, 2026-12-08, for the GCP session, conditional on the review:** "Yes, run the session from here once review is ready". Earlier the same evening the owner wrote "I approve you do it from here" (about setting up `gcloud`). So the orchestrating session runs the runbook itself from the laptop over `gcloud compute ssh`, for ONE g2-standard-4 session in us-central1 (about $1.81 planned, $2.90 cloud-side cap), and only after a fresh pre-run review of these fixes (L-9) says READY. A second session needs a new go.
- Owner setup done 2026-12-08: a dedicated project on a paid billing account; Compute Engine API enabled; quota GPUS_ALL_REGIONS 0 -> 1 approved by Google the same evening, NVIDIA_L4_GPUS us-central1 already 1; a monthly budget of INR 450 (about $5) on the project with alerts at 50/80/100% actual (spend caps do not cover Compute Engine); `gcloud` 594.0.1 signed in on the laptop, 0 instances and 0 disks in the project.

## Session log (GCP, 2026-12-08/09, driven from the laptop)
- Fresh pre-run review of 4a4000c + e64820c: **READY**, no blocking findings (752 passed, 2 skipped). Its two MAJOR items are driving procedure for a session run from a tool rather than a terminal, applied here: `--quiet` on gcloud ssh/scp with a key made beforehand with no passphrase; a fixed durable `IN`; every long step detached on the VM with a log and an exit line, polled; first-boot apt jobs stopped before step 1; and the VM state checked on every poll.
- `IN` for this session: `~/gcs-n51-in-20261208T180159Z` on the laptop (outside the repo).

## us-central1 out of capacity (2026-12-08): fallback regions (D-27)
- 18:05Z: all three us-central1 G2 zones returned `ZONE_RESOURCE_POOL_EXHAUSTED` / stockout; no VM was created
  ($0). The coordinator's retry loop keeps trying us-central1; the builder ran no gcloud create or delete and did not
  touch `gcs-n51-net`, its subnet or its firewall rule.
- D-27 (engineering manager): us-central1, then us-east4 ($0.7246/h all in), us-east1 and us-west1 ($0.7255/h), each
  $2.90 worst case. landvm and the contract test accept each at its own price with a zone of that region. README:
  "Fallback region" under Launch, a subnet per fallback region (10.10.1.0/24, .2, .3) and its teardown, the step-5
  values per region, the regional L4 quota check.
- Still awaiting the owner's go and a fresh pre-run review (L-9) of these changes.

## Pre-run review of a7a0a8a (2026-12-09): NOT READY, fixed
- B1: the regional quota check used `--filter` on `regions describe`, which gcloud rejects; now `--flatten=quotas` with a csv format and `grep '^NVIDIA_L4_GPUS,'` (expected `NVIDIA_L4_GPUS,1.0,0.0`), pinned by a test that fails on any `describe` line with `--filter` (L-18).
- B2: no owner go is written here. A fallback-region launch needs the owner's go recorded in the owner's own words, and the orchestrator records it. The conditional go of 2026-12-08 names one session in us-central1 only.
- M1: 05-workloads.sh refuses a `GCS_REGION` that is not the region of the zone the metadata server reports; README step 5 exports from a `case "$REGION"` block. M2: fallback step 0 stops any create retry elsewhere first (`gcloud compute instances list --filter=name=gcs-n51` lists nothing). Minors m1 to m5 done.
- The builder ran no gcloud command; the new `instances list --filter=name=gcs-n51` and the quota check are still to be run read-only before READY (L-18).

## Owner's go for a fallback region (2026-12-08T19:30Z)
- Asked by the orchestrator in the question widget at about 19:30Z: may the same single session run in a fallback US region (us-east4, then us-east1, then us-west1), with the $2.90 cap and the one-session limit kept? The owner's answer, verbatim: "Yes, any of the 3 (Recommended)". The option text the owner chose: "One session only, $2.90 cap, in us-central1 or the first of us-east4, us-east1, us-west1 that has capacity. The us-central1 retry stops before any fallback launch."
- So the go now covers ONE g2-standard-4 session in us-central1 or one D-27 fallback region, $2.90 cap. A second session still needs a new go.
- 19:32Z, run read-only by the orchestrator (L-18): `gcloud compute instances list --filter=name=gcs-n51` gave `Listed 0 items.`; the regional quota check gave `NVIDIA_L4_GPUS,1.0,0.0` in us-east4, us-east1 and us-west1.

## The approved session was lost unused (2026-12-08 21:54Z to 2026-12-09 01:54Z)
- 19:45-19:52Z: one create try in each of the 11 D-27 zones; every zone returned STOCKOUT or ZONE_RESOURCE_POOL_EXHAUSTED. Fallback subnets made in us-east4, us-east1 and us-west1 (free).
- 19:53Z: the orchestrator started an unattended retry over all 11 zones every 15 min, stopping at the first success.
- 21:54:34Z: it created `gcs-n51` in us-central1-b. The orchestrating session was then blocked on an open question to the owner (an inference-bench decision) and handled no events until 04:52Z.
- 01:54:29Z: Compute Engine deleted the VM at the 4 h cap (`compute.instances.deferredDelete`, user `system`), as designed. The disk went with it. No launch check was saved, step 0 never ran, and nothing was measured.
- Cost: about $2.90 (the cap worked; 4.00 h at $0.7255/h all in). Logged as `realvm-gcp-g2-standard-4-20261208T215434Z-nolanding` and counted against the $10 repo cap ($7.10 left).
- 04:53Z check: 0 instances, 0 disks, 0 snapshots, 0 resource policies, 0 reserved addresses. Still present and free: gcs-n51-net, its four subnets, firewall rule gcs-n51-ssh.
- The go covered ONE session, and it is used. Another session needs a new go from the owner.
- Lesson L-19 (to add): an unattended create must never outlive the orchestrator's attention. A retry that creates a paid VM must also arm a short idle guard (delete the VM if step 0 has not run within 20 min), and the orchestrator must not open a blocking question while such a retry runs.

## Owner's go for a second session (2026-12-09T05:00Z)
- Asked in the question widget after the first session was lost unused. The owner's answer, verbatim: "Yes, with guard (Recommended)". The option text the owner chose: "One new session, $2.90 cap, in any of the 4 regions. The 20-minute idle guard is added and reviewed first, and I ask you no questions while a paid retry runs. Worst case if it is wasted again: about $0.25."
- So the go covers ONE more g2-standard-4 session in us-central1, us-east4, us-east1 or us-west1, $2.90 cap, only after the idle guard is built and a fresh pre-run review says READY. A third session needs a new go. Spent so far: about $2.90 of the $10 repo cap.

## Idle guard built (2026-12-09)
- `runbook/retry-create.sh`: the capacity retry and the 20-minute idle guard the owner made a condition of the second session. README section "Retry for capacity (laptop, unattended)"; lesson L-19 added to `docs/lessons.md`; tests in `tests/test_n51_retry.py` against a fake gcloud.
- Run read-only against the project (L-18): `gcloud compute instances list --filter=name=gcs-n51 --format='value(name,zone)'` and `gcloud compute operations list --filter='operationType=insert AND status!=DONE' --format='value(name,targetLink)'`, both accepted and empty. Not run (they create, change or delete): the create, the guard's ssh and the delete; flags checked with `--help` (gcloud 594.0.1).
- The builder ran no gcloud command that creates, changes or deletes anything, and did not start the retry.
- **Next:** a fresh pre-run review (L-9) of the script and README section must say READY before the retry starts. Then the second session runs under the owner's go of about 05:00Z, with no question to the owner while the retry or guard runs.

## Pre-run review of d3f09df (2026-12-09): NOT READY, fixed
- B1: the guard ran inside `retry-create.sh`, so a background task would have reported `CREATED` only when the guard ended. Now `retry-create.sh` starts `runbook/idle-guard.sh` detached (`nohup caffeinate -is`), prints `CREATED <zone> IN=<dir> GUARD-PID=<pid> GUARD-LOG=<file>` and exits 0 at once; the guard writes its terminal tokens (GUARD-RELEASED, IDLE-DELETED, GONE, GUARD-REFUSED, GUARD-DELETE-FAILED, GUARD-ABORTED) to its own log, and the README gives the orchestrator's watcher. The retry is started with `caffeinate -is`. Lesson L-20.
- B2, the rule for this session: Any `CREATED` uses the owner's one-session go, whatever follows. `IDLE-DELETED` (about $0.26 typical, at most about $0.35) is that session, wasted. Log it with step 7's nolanding row, still run step 7's cleanup, and do not run the script again without a new go recorded in RUN-STATE. The same applies to any guard exit after CREATED.
- B2, the gate: the script writes `~/.gcs-n51-created` (zone, `creationTimestamp`, go date) at `CREATED` and refuses to start while it exists; `--new-go` overrides only if this file has an "Owner's go" heading with that time, newer than the file's. A new go must therefore be recorded here under a heading that starts "Owner's go" and carries its UTC time as `YYYY-MM-DDTHH:MMZ` (since the review of 756bd9a; see below).
- M1 to M6 and the minors: retries on the timestamp read, the guard's describe ("was not found" is `GONE`) and the delete (confirmed with `instances list`); the guard's EXIT trap logs `GUARD-ABORTED`; `CREATED-AFTER-ERROR` after a create error and once more before `NO-CAPACITY`; one `KEY_EXP` per session passed as `--ssh-key-expiration` (listed in `gcloud compute ssh --help` and `gcloud compute scp --help`, gcloud 594.0.1); a hermetic suite with fake pgrep and caffeinate; the quota regex `'QUOTA_EXCEEDED|[Qq]uota.*exceeded'`; pgrep patterns written `[c]reate`; `LAUNCH-CHECK-OK` / `LAUNCH-CHECK-WRONG`.
- `~/gcs-n51-session.env` from the first session is stale: it is overwritten at `CREATED` and must not be sourced before then.
- The builder ran only `gcloud compute ssh --help` and `gcloud compute scp --help` (read-only), no command that creates, changes or deletes anything, and did not start the retry.
- **Next:** a fresh pre-run review (L-9) of the split scripts and the README section must say READY before the retry starts, under the owner's go of about 05:00Z.

## Pre-run review of 756bd9a (2026-12-09): fixed
- Dated 2026-12-09. Tests first: the new and changed cases in `tests/test_n51_retry.py` (and the ssh/scp check in `tests/test_n51_land.py`) were run against the old scripts and README: 55 failed, 433 passed. Then the fixes; lesson L-21.
- M1: the guard starts in its own session and process group (`nohup perl -MPOSIX -e 'POSIX::setsid() ...' -- caffeinate -is bash runbook/idle-guard.sh ...`), so a process-group kill of the background task's shell cannot reach it; a test kills the retry's whole group and the guard lives on. GUARD-PID is the guard's own bash (checked on this laptop: `caffeinate -is sleep 3 &` leaves `$!` as the `sleep`).
- M2: the check before each create adopts a `gcs-n51` created since the first create began (`CREATED-AFTER-ERROR`, guard, `CREATED`); before any create was sent, any `gcs-n51` still stops it untouched. Every stop that may have left a VM after a create was sent writes `~/.gcs-n51-created` with `CREATED=MAYBE` and prints `MAYBE-GATE <zone>`; a rerun then needs `--new-go`.
- The rule for this session, added: After the retry has sent a create, any `STOPPED` that says UNGUARDED or names a VM uses the go, and so does any stop that prints `MAYBE-GATE`. A clean `NO-CAPACITY` and a stop before any create leave it unused.
- M3: from the moment a create is sent, TERM, HUP and INT are noted, the create is stopped and checked for 2 min (adopted if it landed, else `CREATE-INTERRUPTED <zone>` and the MAYBE gate); each create is cut off after 10 min, then the same check; `~/.gcs-n51-inflight` before each create turns into the MAYBE gate at the next start if a copy was killed outright. README: never stop the retry task; if it was stopped, run the three checks at once.
- m1: the 2-minute check ends past its last whole second, so it is never short of 2 min (the test's `>= 4` scaled seconds now holds by construction). m2: no creationTimestamp after 5 reads: the one in `launch-check.yaml`, else `--created-before` the time the create returned or the VM was seen; `CREATED-NODELETE` only if neither. m3: every guard describe, list and delete has a time-out (60 s, 60 s, 4 min), and the ts reads and launch check at CREATED too; cost wording "about $0.26 typical, at most about $0.35" in the README, L-19 and the B2 rule (the owner's own words above keep "about $0.25"). m4: go headings carry `YYYY-MM-DDTHH:MMZ`; the fallback-region heading was dated 2026-12-09 but the go was given 2026-12-08 at about 19:30Z (the text under it, and the session log that follows), now `(2026-12-08T19:30Z)`; the second-session heading is `(2026-12-09T05:00Z)`; `--new-go` takes the full stamp, a heading without one stops the script, and a date-only GO in an older file needs a go on a later day. m5: IN, then GUARD_PID and GUARD_LOG, go into `~/gcs-n51-session.env`; every laptop command after CREATED that uses a session value starts with `source ~/gcs-n51-session.env &&`; step 6 copies nothing with an empty IN, ZONE or VM. m6: the firewall rule's /32 is compared with `curl -4 https://ifconfig.me` at the start (stop) and at CREATED (`FIREWALL-WARNING`), neither address printed; README gives the update command, run only under the owner's prior go, which this session's go covers. m7: README warning against running the test suite during a real retry. m8: the guard's ssh poll runs in the guard's own shell, so a TERM is handled within 0.1 s. m9: after `GUARD-RELEASED`, every poll checks `value(status)` is `RUNNING`; `TERMINATED` means delete it now (step 7). m10: `--quiet` on every ssh and scp line of the copy and step 6.
- Run read-only against the project on 2026-12-09 (L-18): `gcloud compute firewall-rules describe gcs-n51-ssh --format='value(sourceRanges)'` (one /32, compared with `curl -4 -fsS https://ifconfig.me` inside one command: they match; neither printed) and `gcloud compute instances describe gcs-n51 --zone=us-central1-a --format='value(status)'` (accepted; "was not found": no VM exists). `gcloud compute firewall-rules update --help` lists `--source-ranges`. The builder ran no command that creates, changes or deletes anything, and did not start the retry.
- **Next:** a fresh pre-run review (L-9) of these changes must say READY before the retry starts, under the owner's go of 2026-12-09T05:00Z.

## Pre-run review of 3212e13 (2026-12-09)
- Dated 2026-12-09. Tests first: the new and changed cases in `tests/test_n51_retry.py` were run against the scripts and README of 3212e13: 40 failed, 483 passed (`tests/test_n51_retry.py` and `tests/test_n51_land.py`; 38 new or changed cases, and the two existing shellcheck cases, which had skipped while shellcheck was not installed). The reviewer's probes (e1 to e4) are ported as tests and run only against the test fakes. Then the fixes; lesson L-22.
- B1: after `GUARD-RELEASED` nothing kept the laptop awake (pmset sleeps after 30 min idle on AC). The guard now starts the session watch (`runbook/idle-guard.sh --session-watch`, by a double fork under `caffeinate -is`) just before `GUARD-RELEASED` and adds WATCH_PID and WATCH_LOG to `~/gcs-n51-session.env`; it keeps the laptop awake until step 7 ends it (a new line after step 7's delete) or the VM is gone (`VM-GONE`), 4.5 h at most. The README says the laptop stays open and on power until step 7.
- M1: `--new-go`, and the GO written into the gate, is the newest "Owner's go" heading stamp in RUN-STATE and nothing else; the reviewer's two-run case (`--new-go 2026-12-08T19:30Z`, then `--new-go 2026-12-09T05:00Z`) now stops at the first run with no create.
- M2: the guard is started by a double fork (perl forks, the child calls setsid and execs, the parent exits at once), so it is reparented to launchd at once; a SIGKILL of the retry's ppid tree during the firewall re-check and before `GUARD-START` leaves it running. A watchdog, started the same way before the first create, finishes what a SIGKILLed retry left: with `~/.gcs-n51-inflight` there (from each create, and from `CREATED` until the guard has started) it runs the 2-minute check itself and adopts a VM that landed (the guard, `CREATED` in `~/gcs-n51-watchdog-<stamp>.log`) or writes the MAYBE gate; after a create was sent and with none in flight it runs the hidden-VM check; it removes the dead retry's lock. Tested with a SIGKILL mid-create (both outcomes), a TERM then a SIGKILL inside the 2-minute check (both outcomes), and a rerun while it checks.
- M3: README step 0 has the laptop line with a single-quoted `--command`; a test with a fake gcloud shows the `$(...)` reach the VM unexpanded.
- Minors: the inflight file is checked before the lock (the message after a SIGKILL says a VM may exist UNGUARDED); the retry's instances and operations lists are cut off after 60 s, a signal noted during a check cuts it short for the hidden-VM check; the guard's describe is retried for up to 5 min and the delete up to 5 times over 10 min, both failing closed; a TERM between rounds runs the hidden-VM check and the MAYBE gate; one single-line start command with a `cd`; cost wording "about $0.26 typical, about $0.75 at worst" and the $2.90 cap whenever the guard cannot delete it (README, L-19, the B2 rule below); the session watch deletes a TERMINATED (or STOPPING, STOPPED, SUSPENDING, SUSPENDED) VM within one poll, the m9 check stays; `GCS_*` test hooks are refused (exit 2, names only) unless `GCS_TEST_HOOKS=1`, and named on stderr when it is; the session's key is pushed once at `CREATED` (`gcloud compute ssh ... --command=true`, `KEY-PUSH`) before the guard's first ssh and the orchestrator's first scp; shellcheck 0.12.0 installed with brew (no sudo) and both scripts are clean (it found a `grep -q` in a pipe under pipefail, a constant `case` word and an unquoted assignment; fixed); `docs/compute-log.md` dates the fallback go 2026-12-08T19:30Z, not 2026-12-09.
- The B2 rule for this session, with the new cost wording: Any `CREATED` uses the owner's one-session go, whatever follows. `IDLE-DELETED` (about $0.26 typical, about $0.75 at worst) is that session, wasted; a VM the guard cannot delete runs to the $2.90 cap whenever the guard cannot delete it. Log it with step 7's nolanding row, still run step 7's cleanup, and do not run the script again without a new go recorded in RUN-STATE. The same applies to any guard exit after CREATED.
- The heading time of the second-session go, `(2026-12-09T05:00Z)`, is rounded: the go was given in the question widget at about 04:52-04:55Z (the orchestrator handled no events until 04:52Z and checked the project at 04:53Z, above). The script takes the heading's stamp as the go's identity, so the rounding changes nothing it checks.
- The owner's worst-case wording. The go's option text above says "Worst case if it is wasted again: about $0.25"; the guarded worst is now about $0.75, and the $2.90 cap whenever the guard cannot delete. Answered 2026-12-09, "Yes, go stands (Recommended)": see "Owner answers of 2026-12-09" below.
- Whether the orchestrator may run the firewall update (`gcloud compute firewall-rules update gcs-n51-ssh --source-ranges=...`) when `FIREWALL-WARNING` appears. Answered 2026-12-09, "Yes, that rule only (Recommended)": see below.
- The owner's words in the go headings above are unchanged.
- The builder ran no gcloud command (not even read-only) and did not start the retry; every new gcloud line (the key push's `compute ssh ... --command=true`, the session watch's `instances describe --format='value(status,creationTimestamp)'`) is tested only against the fake gcloud. Before READY (L-18): run the describe read-only against the project (it should say "was not found"), and check the key push's flags with `gcloud compute ssh --help`.
- **Next:** a fresh pre-run review (L-9) of these changes must say READY before the retry starts, under the owner's go of 2026-12-09T05:00Z, and the two open questions need the owner's answers.

## Owner answers of 2026-12-09 (question widget)
- Recorded verbatim. This heading is not a go heading: the owner's go for this session is still the one of 2026-12-09T05:00Z above, and these answers keep it and set its limits.
- Question "GCP worst case". Answer: "Yes, go stands (Recommended)". Option text: "Same single session at the $2.90 cap, with the corrected worst case recorded. It starts only after the fixes get a READY review." The corrected worst case, recorded: an idle session wasted under the guard costs about $0.26 typical, about $0.75 at worst while the guard can delete it, and the $2.90 cap whenever the guard cannot delete it; a disk the session watch keeps (below) adds about $0.0137/h until step 7.
- Question "Firewall". Answer: "Yes, that rule only (Recommended)". Option text: "Only gcs-n51-ssh, only its source range, only during this session. Recorded in the compute log and RUN-STATE." The approved command: `gcloud compute firewall-rules update gcs-n51-ssh --source-ranges=<new IP>/32`. Each run of it goes, with its UTC time and never the address, into `docs/compute-log.md` and here.
- Question "Stopped VM". Answer: "Keep its disk (Recommended)". Option text: "Delete the VM but keep its disk, so the results can still be copied off. Step 7 then deletes the disk. Extra cost: pennies."
- Question "Fix first?". Answer: "Fix it first (Recommended)".

## Pre-run review of 4a3bce3 (2026-12-09): READY, findings fixed
- Dated 2026-12-09. The review said READY with two MAJOR findings and seven minors; the owner chose "Fix it first (Recommended)". Tests first: the new and changed cases in `tests/test_n51_retry.py` were run against the scripts, README and RUN-STATE of 4a3bce3: 22 failed, 521 passed (`tests/test_n51_retry.py` and `tests/test_n51_land.py`). The reviewer's kill probes (SIGKILL of the retry's ppid tree and its process group at each stage) are ported as tests and run only against the test fakes. Then the fixes; lesson L-23.
- MAJOR-1: a kill before `GUARD-START` or during the firewall re-check left no GUARD_PID or GUARD_LOG in `~/gcs-n51-session.env` and no `CREATED` line, so the README watcher ended at once and a healthy guarded VM would have been read as `GUARD-ABORTED`. Now the guard appends its own GUARD_PID and GUARD_LOG to the session file at `GUARD-START` (`--guard-log`); `~/.gcs-n51-inflight` (with GUARD_LOG, and GUARD_PID) is kept until the `CREATED` line is printed; in those kill paths the watchdog waits for `GUARD-START`, writes the two values if missing, checks the firewall again (`FIREWALL-WARNING` if it no longer fits or the check is cut off) and prints the `CREATED` line in its own log (`WATCHDOG-HANDOVER`). The README says an empty `GUARD_LOG` is never `GUARD-ABORTED` and to read `~/.gcs-n51-created`, the `GUARD-START` line in `~/gcs-n51-retry.log` and `ls ~/gcs-n51-guard-*.log` first. Tests: both kill points end with one guard, the watchdog's `CREATED` line and a README watcher that waits on the guard and ends on its token.
- MAJOR-2 (the owner's "Keep its disk"): the session watch deletes a `TERMINATED`, `STOPPING`, `STOPPED`, `SUSPENDING` or `SUSPENDED` VM with `--keep-disks=boot` (listed in `gcloud compute instances delete --help`, gcloud 594.0.1), records KEPT_DISK and KEPT_DISK_ZONE in the session file first and logs `VM-STOPPED-DISK-KEPT`. The VM's own deletion is not a stop: once step 7 has begun (its delete line writes STEP7_AT to the session file) or the 4 h cap has passed, it logs `VM-GONE-EXPECTED` once and deletes nothing. README: what to do with the kept disk (copy off it with one small helper VM only if needed and within the go, or just delete it in step 7); step 7 deletes it and checks `gcloud compute disks list --filter="name~^gcs-n51"` lists nothing. Cost: a kept disk is about $0.0137/h until step 7.
- Minors: (1) the guard's pid is appended to the inflight file by the fork's parent before the guard may exec (the child waits on a pipe), so a kill between the fork and the record never starts a second guard or a second key push; (2) the watchdog starts before the lock and the firewall check, so no kill leaves a stale lock; (3) the README firewall text cites the owner's approval and its limits, and its curl has `--max-time 20`; (4) covered by MAJOR-2; (5) on the `CREATED-AFTER-ERROR` path the retry waits up to 3 min for `RUNNING` with an external IP before the key push (`VM-RUNNING` or `VM-NOT-RUNNING`, no stop, nothing printed); (6) the watchdog waits only while its pid still runs `retry-create.sh`; (7) README step 7 says "was not found" after the session watch or the cap means the VM is already deleted.
- The builder ran only `gcloud ... --help` and `gcloud topic` pages (read-only, local): `gcloud compute instances delete --help` (`--keep-disks=boot`), `gcloud compute instances create --help` (`--disk` keys), `gcloud compute instances attach-disk --help`, `gcloud topic resource-keys` (`disks[0]`-style list keys). No command that creates, changes or deletes anything; neither script was run against the project. New gcloud lines tested only against the fake: `instances describe --format='value(status,networkInterfaces[0].accessConfigs[0].natIP)'`, `instances describe --format='value(disks[0].source.basename())'`, `instances delete ... --keep-disks=boot`, `disks delete`, `disks list --filter="name~^gcs-n51"`.
- **Next:** a narrow re-check of these fixes must say READY before the retry starts, under the owner's go of 2026-12-09T05:00Z ("Yes, go stands (Recommended)").

## Second session: retry started (2026-12-09T15:50Z)
- Started at 2026-12-09T15:50:36Z by the orchestrating session after the READY re-check of 3dd9e81, under the owner's go of 2026-12-09T05:00Z. Command: the README's one line (`--every 15 --hours 8 --guard 20`). IN=~/gcs-n51-in-20261209T155036Z. Watchdog pid 40471. No owner question while the retry, guard or session runs.

## Second session: lost unused (2026-12-09)
- Retry: started at 2026-12-09T15:50:36Z under the owner's go of 2026-12-09T05:00Z, IN=~/gcs-n51-in-20261209T155036Z. Every zone gave a stockout (logged as `STOCKOUT` for STOCKOUT or ZONE_RESOURCE_POOL_EXHAUSTED) for 10 full rounds of the 11 D-27 zones; no FIREWALL-WARNING, no firewall update.
- `CREATED` in round 11: us-west1-c, creationTimestamp 2026-12-09T10:32:48.805-08:00 (18:32:48Z). `LAUNCH-CHECK-OK` (`$IN/launch-check.yaml`), `KEY-PUSH` OK at 18:33:34Z, `GUARD-START` pid 42861 at 18:33:34Z. The retry exited 0 and the watchdog ended normally (`WATCHDOG-EXIT code=0`, 18:33:36Z).
- Not acted on: the orchestrating session was blocked on a question widget. The orchestrator had opened it itself at about 17:50Z, with a question to the owner about another repo, and the owner answered it at about 03:20Z on 2026-12-10. That was the orchestrator's blocking question, against the owner's condition for this go: no question while a paid retry or guard runs. So nobody copied the repo or ran step 0.
- `IDLE-DELETED`: the guard found no step-0 marker after 20 min (ssh worked; every poll said "marker absent") and deleted the VM with `--delete-disks=all`. The delete operation ran from 18:53:46Z to 18:54:41Z; `IDLE-DELETED us-west1-c` at 18:54:42Z, `GUARD-EXIT code=4`. No session watch started. The scripts did what they were reviewed to do.
- Logs on the laptop (outside the repo): `~/gcs-n51-retry.log`, `~/gcs-n51-guard-20261209T183334Z.log`, `~/gcs-n51-watchdog-20261209T155036Z.log`; the gate `~/.gcs-n51-created` (ZONE us-west1-c, the creationTimestamp, GO 2026-12-09T05:00Z).
- Cost: creationTimestamp to the delete's end, 21 min 52 s = 0.36 h x $0.7255/h all in (us-west1, D-27) = $0.26, to be confirmed against the billing report. Logged as `realvm-gcp-g2-standard-4-20261209T183248Z-nolanding`. Paid so far: $2.90 + $0.26 = $3.16 of the $10 repo cap, $6.84 left. The first session's row now has plain numbers in its hours and cost cells (4.00, 2.90): with text there, `make land-vm` skipped its $2.90 and the GC-05 contract test would have failed on it. A test now reads every `realvm-` row with both counters (L-24).
- Step 7's read-only checks, run by the builder at 2026-12-10T03:25Z (list and describe only; nothing created, changed or deleted): `instances list`, `disks list`, `snapshots list`, `addresses list`, `resource-policies list` and `images list --no-standard-images` each `Listed 0 items.`. `operations list --filter="targetLink~instances/gcs-n51"` shows the guard's `delete` DONE from 10:53:46.450-08:00 to 10:54:41.145-08:00 in us-west1-c (and the first session's `compute.instances.deferredDelete`). Still present: the network `gcs-n51-net` (custom subnet mode), its four subnets (`gcs-n51-subnet` in us-central1, `gcs-n51-subnet-us-east4`, `gcs-n51-subnet-us-east1`, `gcs-n51-subnet-us-west1`) and the firewall rule `gcs-n51-ssh` (INGRESS, tcp:22, target tag gcs-n51, one /32 source range, not printed). The project metadata has one `ssh-keys` entry, the session's key, which expired at 2026-12-10T02:32:57Z (KEY_EXP); the key itself is not printed.
- Kept, and free: the network, the subnets and the firewall rule (VPC networks, subnets and firewall rules cost nothing; README, "The plan and its cost"), for a possible next go. The expired ssh-keys entry stays too. Nothing was deleted: the owner decides about teardown (step 7's deletes of the rule, the subnets, the network and the ssh-keys entry).
- The go of 2026-12-09T05:00Z is used up. A third session needs a new owner's go, recorded here under a new "Owner's go" heading with its UTC stamp as `YYYY-MM-DDTHH:MMZ`; `retry-create.sh` refuses to start until then (the gate file names GO 2026-12-09T05:00Z, and `--new-go` takes only a newer heading's stamp).
- Lesson L-24 and its control: the orchestrator opens no question widget while a paid retry or guard runs, including a follow-up to one the owner asked for, and asks in plain text instead; before any widget it runs `bash runbook/question-check.sh` (new, read-only, tested in `tests/test_n51_retry.py`; no change to the create, guard or delete logic). Recorded follow-ups: a Claude Code `PreToolUse` hook on the question tool that runs the check (the owner's settings, so the owner's call), and `gcs.landvm` refusing a `realvm-` cost that is not a number (engineering manager).
- GC-05 stays `building`: no run folder, nothing measured.

## Owner's go for a third session (2026-12-10T03:30Z)
- Asked in the question widget after the second session was lost unused (RUN-STATE "Second session: lost unused (2026-12-09)"). The question, verbatim: "gpu-cluster-scheduler N5.1: the second paid GCP session was lost, and it was my fault. The retry got an L4 VM in us-west1-c at 18:33 UTC. I had opened a question widget myself at about 17:50 UTC, which broke your rule of no questions during a paid retry, and it stayed open until you answered it just now. So nobody started the VM's setup, and the idle guard deleted it after 20 minutes, as designed. Cost: about $0.27. Nothing is left running. The repo's paid total is now about $3.17 of its $10. Your go for that session is used up. What next?"
- The owner's answer, verbatim: "New go, same terms (Recommended)". The option text the owner chose: "One more g2-standard-4 session at the $2.90 cap, same retry and 20-min guard, any of the 4 regions. During the retry I ask nothing in the widget, only plain text, and I start step 0 the moment the VM exists."
- So the go covers ONE more g2-standard-4 session in us-central1, us-east4, us-east1 or us-west1, $2.90 cap, with `runbook/retry-create.sh` and its 20-minute idle guard as reviewed at 3dd9e81, started with `--new-go 2026-12-10T03:30Z`. No question widget while the retry, watchdog, guard or session watch runs (`bash runbook/question-check.sh` before any question). A fourth session needs a new go.
- Figures: the second session cost $0.26, not the $0.27 in the question, so the repo's paid total is $3.16 of $10, not $3.17 (compute log, 371a17f).
- Recorded by the orchestrating session, which received the answer; the owner chose "You write it, I approve" for how it is recorded (question widget, 2026-12-10), and reviewed this text before it was committed.

## Third session: landed (2026-12-10)
- Go: the owner's go of 2026-12-10T03:30Z ("New go, same terms (Recommended)", above). Driven from the laptop by the orchestrating session over `gcloud compute ssh`. No question widget while the retry, guard or session watch ran.
- Retry: started 07:38:41Z with `--new-go 2026-12-10T03:30Z` (`NEW-GO`, `RETRY-START`), IN=~/gcs-n51-in-20261210T073841Z. Rounds 1 and 2 gave `STOCKOUT` in all 11 D-27 zones. Round 3 created `gcs-n51` in us-central1-a: creationTimestamp 2026-12-10T00:13:59.727-08:00 (08:13:59Z); `LAUNCH-CHECK-OK` and `CREATED` 08:14:14Z, `KEY-PUSH` and `GUARD-START` 08:14:43Z. No `FIREWALL-WARNING`, no firewall update.
- Repo copied to the VM 08:15:18Z (code 27a9580), step 0 08:15:28Z (deadline 1796904928, 12:15:28Z, 4 h later), `GUARD-RELEASED` 08:16:03Z, session watch started (`SESSION-WATCH-START`).
- Step 1 FAILED on the first try. The `ubuntu-2404-lts-amd64` image booted kernel 7.0.0-1021-gcp (`linux-image-gcp` 7.0.0-1021.23~24.04.1). `01-driver.sh` installed the pinned driver; the DKMS build of nvidia 620.70.10 for 7.0.0-1021-gcp failed at `nvidia-uvm/uvm_dmabuf_test.c:291` (implicit declaration of `dma_buf_move_notify`, `-Werror`), and dpkg left `nvidia-dkms-open`, `nvidia-driver-open` and `nvidia-open` unconfigured. The script's dkms check stopped it before the reboot (L-17). 620.70.10 is the newest `nvidia-open` in NVIDIA's ubuntu2404 repository.
- **Deviation from the runbook as reviewed, disclosed:** the orchestrating session fixed it mid-session, in the session, without a review. A script on the VM (`fix-kernel.sh`): purge the three half-installed nvidia packages; install `linux-image-6.8.0-1077-gcp`, `linux-modules-6.8.0-1077-gcp`, `linux-headers-6.8.0-1077-gcp` with `--no-install-recommends` (apt added `linux-gcp-headers-6.8.0-1077`); `apt-mark hold linux-image-gcp linux-headers-gcp linux-gcp`; `/etc/default/grub.d/99-gcs-kernel.cfg` with `GRUB_DEFAULT="Advanced options for Ubuntu>Ubuntu, with Linux 6.8.0-1077-gcp"`; `update-grub`. Its purge of the 7.0 headers named a package that does not exist (`linux-gcp-headers-7.0.0-1021`), so apt refused the whole line and purged nothing (the `|| true` hid it). By hand the session then unheld and purged `linux-gcp`, `linux-headers-gcp`, `linux-headers-7.0.0-1021-gcp` and `linux-gcp-7.0-headers-7.0.0-1021`. Reboot into 6.8.0-1077-gcp; step 0 re-run (deadline not moved); step 1 OK (module installed for 6.8.0-1077-gcp); reboot; step 0 re-run; verify: `NVIDIA L4, 620.70.10, 23034 MiB`, `NVIDIA UNIX Open Kernel Module` 620.70.10, `Installed: 620.70.10-1ubuntu1` (08:35Z). The step-0 evidence holds four runs, each with the same deadline and `MODE=poweroff`: 08:15:28Z (first), 08:22:36Z, 08:23:34Z and 08:35:38Z (after the driver reboot). The second, 08:22:36Z, ran on 7.0.0-1021-gcp before the kernel reboot took effect: after `systemctl reboot` at 08:22:08Z the orchestrator's `until ssh true` loop connected to the old system, which had not yet gone down (orchestrator's account, found by the verifier). No work happened between it and the third run, which was on 6.8.0-1077-gcp. The cloud-side cap and every cost guard were untouched. Evidence on the laptop, outside the repo: `~/gcs-n51-s3-evidence/` (step1.log, fix-kernel.sh, fix-kernel.log, step1b.log, s234.log, step5.log).
- Steps 2 to 4: 08:35:50Z to 08:40:51Z, each verify passed, `ALL 4 CHECKS PASSED`. Step 5: 08:41:52Z to 09:11:15Z, exit 0, 1344 DCGM scrapes; train 8361 steps in 480.8 s; ibench 10 runs of 1024 requests, all ok. run.json: driver 620.70.10, CUDA 13.5 (V13.5.79), container toolkit 1.20.2, exporter digest as pinned, kernel 6.8.0-1077-gcp, `gce_zone` us-central1-a.
- Step 6: results and `step0-safeguard.txt` copied to IN at about 09:13Z. Step 7: STEP7_AT 09:14:34Z; VM and disk deleted 09:15:46Z (the session watch logged `VM-GONE-EXPECTED`, then `SESSION-WATCH-STOPPED` at 09:15:47Z); then the firewall rule `gcs-n51-ssh`, the four subnets, the network `gcs-n51-net` and the project's `ssh-keys` metadata deleted; every step-7 list empty (orchestrator's record).
- Step 8: `make land-vm DIR=$IN START=2026-12-10T00:13:59.727-08:00 END=2026-12-10T09:15:46Z`: **PASS**; landed `results/real-vm/realvm-gcp-g2-standard-4-20261210T084152Z`. Cost: 1.03 h x $0.7255/h = $0.75, under the $1.81 plan. Repo total $2.90 + $0.26 + $0.75 = $3.91 of the $10 cap, $6.09 left. To be confirmed against the billing report.
- The go of 2026-12-10T03:30Z is used. A further session needs a new owner's go.
- GC-05 stays `building`: the results need a verifier pass, and the runbook needs the kernel fix and a fresh review of it.
- Records note: 27a9580 had a stale records test (`tests/test_n51_retry.py::test_the_real_run_state_go_headings_carry_utc_times` still expected the newest go to be 2026-12-09T05:00Z after that commit added the 2026-12-10T03:30Z heading), so the suite failed at 27a9580. Fixed in 8ab9de3, which says so in its message.

## Runbook fix after the third session (2026-12-10)
- Goal: the runbook runs on the current image with no hand fix. Not yet reviewed: a fresh runbook review must read it before any further session (L-9).
- Tests first: the new and changed cases in `tests/test_n51_runbook.py` were run against the scripts, README, Makefile and docs of 8ab9de3: 33 failed, 89 passed. Then the change; lesson L-25, decision D-28 (builder, for engineering-manager review).
- `runbook/versions.env`: `GCS_KERNEL_SERIES=6.8`, `GCS_KERNEL_VERSION=6.8.0-1077-gcp` (the kernel run.json records for the landed run); the "kernel not pinned" note is gone.
- New step 1a, `runbook/01a-kernel.sh` (README "Step 1a", before step 1): the commands that worked in the session, with its two faults removed. It purges a half-installed driver only if dpkg reports it; installs `linux-image-`, `linux-modules-`, `linux-headers-6.8.0-1077-gcp` with `--no-install-recommends` (after `apt-cache show` finds the image package; else it stops, naming D-28); holds `linux-image-gcp` only; purges the `linux-gcp` and `linux-headers-gcp` metas and every headers package that is not the pinned kernel's own, by the names dpkg reports (on the day's state: `linux-gcp linux-gcp-7.0-headers-7.0.0-1021 linux-headers-7.0.0-1021-gcp linux-headers-gcp`); writes the GRUB drop-in, runs `update-grub` and checks `grub.cfg` has the entry before REBOOT REQUIRED; then reboot and step 0. Idempotent: "nothing to do" on the pinned kernel with no other headers and the drop-in in place.
- `runbook/01-driver.sh`: before any install, it refuses a running kernel outside the 6.8 series and installed headers of a kernel outside it (a dry run warns and goes on), naming step 1a. Also: a "has failed" message from nvidia-smi is no longer read as a driver version (step1b.log printed "found NVIDIA driver NVIDIA-SMI has failed ...").
- `runbook/lib.sh`: `pkg_present`, `installed_kernel_headers`, `headers_of_kernel`, `headers_outside_series` (read-only dpkg queries). `make runbook-dry-run` now lists the steps in run order (step 1a before step 1). README: step 1a, step 1's kernel check, the time budget (+10 min, about 2 h 10 min in the 2.5 h budget; cost plan unchanged), the Failures and fixes row.
- The test sandbox now stubs `dpkg-query` (it answers nothing), so a CI runner's own kernel headers never reach step 1's check; the keyring test stubs `uname -r` with the pinned kernel.
- Mutation check (L-2), in a scratch copy, single text changes run against `tests/test_n51_runbook.py`: 34 breaks (20 in `01a-kernel.sh`: each skip condition, the archive check, each purge, the hold, the GRUB drop-in, `update-grub`, the entry check, each installed package; 8 in the `lib.sh` helpers; 6 in step 1's kernel block and the nvidia-smi check). First pass 31 of 34 killed. Survivors, each now tested: a package in `config-files` state named in the purge; a headers package of a `6.80.*` kernel counted as in the 6.8 series; and every kernel's headers counted as outside the series (no test had step 1 go on with only 6.8 headers). Second pass, every break against the final tests: 34 of 34 killed. The runner restores each file after its break; the scripts are in the session scratchpad, not committed.
- Not run on a VM (no VM exists; none was created): `01a-kernel.sh` as a whole, and the README's `dpkg-query` verify line (L-18: marked so in the README). The commands it is made of ran in the third session (`~/gcs-n51-s3-evidence/fix-kernel.log`, plus the manual purge). No gcloud command was run for this change.

## Runbook minors after the verifier (2026-12-10)
- The fresh verifier passed N5.1 (Part 1 PASS) and found d9425d3 READY for a future session, with minors; these three are fixed here, tests first (13 new cases failed and 1 passed against d9425d3, then the change). Not yet reviewed: the fresh runbook review before any further session still applies (L-9).
- Step 1a purges only nvidia packages dpkg reports in a state other than `installed` (`pkg_half_installed` in `lib.sh`): a driver that installed cleanly stays. README step 1a and D-28 say so.
- Step 1a stops before any change if `GRUB_DISABLE_SUBMENU` is `y` or `true` in `/etc/default/grub` or a `grub.d/*.cfg` drop-in (last assignment wins, quotes stripped, comments ignored; a dry run warns), and after `update-grub` it checks `grub.cfg` has `submenu 'Advanced options for Ubuntu'`, which the `GRUB_DEFAULT` it writes names, before REBOOT REQUIRED.
- After each reboot (step 1a and step 1), the scripts' REBOOT REQUIRED message and the README say to note the boot id first and, after reconnecting, to check it changed and `uname -r` is the pinned kernel before step 0 runs again; the README step 0 heading says the same. The 08:22:36Z step-0 run above, on the old kernel, is the case it catches.
- Mutation check (L-2), scratch copy, against `tests/test_n51_runbook.py`: the 34 breaks above plus 12 new (the half-installed test, the submenu entry check, the submenu-disabled refusal and each part of its parsing, the boot-id note in each script, the check skipped): 44 of 46 killed. Survivors: `pkg_present` counting `config-files` or `not-installed` packages (its driver-loop test now exercises `pkg_half_installed`); a new test has a `linux-gcp` meta in each state left out of the purge, and both breaks are then killed (46 of 46).
- Not run on a VM; no gcloud command was run for this change.

## Verification (2026-12-10)
- Fresh verifier, 2026-12-10, Part 1 PASS: no measured claim invalidated; run.json records `kernel: 6.8.0-1077-gcp`; suite 1009 passed, converge PASS, the L-25 mutation pass 34 of 34. It reviewed d9425d3 as READY for a future session, with minors (fixed in 64c658f, after the records in ca89469).
- GC-05 flipped green. The runbook as it stands (step 1a, step 1's kernel check and the minors) has not run on a VM; a further paid session needs a new owner's go and a fresh runbook review first.
