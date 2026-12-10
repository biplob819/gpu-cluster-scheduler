# Changelog

<!-- One entry per node, tagged with the node id: the records gate looks for [<node>]. -->

## [W0.1] Repository and harness

- Build Harness installed: graph, catalog, gates, specs, decisions and lessons.
- 2026-12-05: PRD, Tech Spec, build graph seeded from the Tech Spec milestones, prereg template, Apache-2.0 licence and project docs.
- 2026-12-05: Prereg thresholds set by the owner. Tests for the harness self-tests, the pre-push hook, a clean secret scan, CI running ruff and pytest, and an unconditional prereg check (carried over from inference-bench, L-2).
- 2026-12-05: L-4: the hook test now requires a runnable hook; new `proofs-run` gate fails runtime-skipped proofs; prereg pattern widened; CI checked for `shell:`/`PYTEST_ADDOPTS`; PRDs quote prereg values; DATA_CARD filled from the owner's data choices.
- 2026-12-05: L-5: the hook test runs the real hook; proofs-run overrides addopts and counts passes; the owner's thresholds are checked verbatim in prereg and PRD; LICENSE pinned; data-card rows need https, a known licence and no weights; CI bans GITHUB_ENV/defaults.
- 2026-12-05: L-6: proofs-run checks each cited test by name (JUnit); test command pinned to `-c pyproject.toml -o addopts=`; exact CI steps; exact licences.
- 2026-12-05: L-7: `conftest` gate pins every conftest.py by sha256; CI `runs-on` pinned; stricter licence notes.
- 2026-12-05: L-8: pytest plugin autoload off in every test command; pytest11 entry points banned.
- 2026-12-05: L-9 (pre-run review of GPU nodes; engine features set explicitly).

## [N1.1] Cluster, simulated GPUs, monitoring

- 2026-12-05: `make cluster`: kind cluster `gcs` with 3 workers advertising SIMULATED `nvidia.com/gpu` (4, 4, 8) by node-status patch, labelled with a simulated GPU model (D-2); `cluster/kind.yaml` generated from `gcs.cluster.SIM_NODES`.
- 2026-12-05: `gcs.simgpu`: simulated DCGM-style exporter (stdlib only); per-GPU utilisation and memory follow which pods hold which GPUs; every metric `gcs_simulated_*` with `simulated="true"`.
- 2026-12-05: Prometheus and Grafana as plain manifests with a provisioned "Simulated GPUs" dashboard (D-5).
- 2026-12-05: unit tests in `tests/`; live-cluster tests in `tests_integration/` via `make test-integration`, outside the default suite (D-3); no CI kind job yet (D-4).
- 2026-12-06: verifier fixes: sticky per-pod GPU indices in the exporter; unit tests for the real patch call, the `make cluster` recipe, exact RBAC, service account and config mount paths; one cluster name from `CLUSTER=` to kind, kubectl, patch-gpus and the integration tests; sidecar init containers counted; D-2 KWOK reasoning corrected.

## [N2.1] Replayer, collector, baseline

- 2026-12-06: `gcs.traces`: trace schema `gcs-trace-1` (types checked with ibench's `check_raw_row`) and a seeded SYNTHETIC generator; `traces/synthetic-v1-seed42` committed. Every synthetic row says `synthetic: true` and `simulated: true` (D-6).
- 2026-12-06: `gcs.replay` + `gcs.kube`: each trace job becomes a `batch/v1` Job (gang = parallelism) of `sleep` pods requesting simulated GPUs, submitted at `submit_s / speedup` through a context-pinned `kubectl proxy`; prereg, clean-tree and idle-cluster checks before a run (D-8).
- 2026-12-06: `gcs.collect`: pod watch events -> per-pod events (created, pending + reason, scheduled, started, finished, preempted); `results/raw/<run_id>/` in the ibench conventions, manifest, cross-repeat summaries with the prereg 5% verdict; `make report` re-derives every number from the events (D-7).
- 2026-12-06: `gcs.metrics`: queue wait p50/p95, JCT, allocation share over time, utilisation, idle GPU-hours, fragmentation, makespan, partial-gang waste, with formulas in the spec (D-9).
- 2026-12-06: ibench pinned at v0.2.0 (PEP 508 git tag). Make targets `trace`, `images`, `replay`, `report`; `make cluster` now pre-pulls the replay image.
- 2026-12-06: N1.1 nit: the GC-01 contract proof runs on a fake clock, so a broken patch fails at once instead of after the 90 s wait.
- 2026-12-06: no CI kind job (D-10, supersedes D-4's plan).
- 2026-12-06: verifier fixes: the cause of the spread (kube-scheduler's random tie-break between equally scored nodes) and the fragile pass (a verifier re-run makes 2 of 4 triples fail) are stated in RUN-STATE, README and the summary; tests for the prereg fail path, a missing or NaN metric, watch timestamps and the CLI guards; the verdict reads "pass (2 of 3 prereg metrics; inference p95 not evaluable, D-9)"; D-8 overhead corrected to ~49 trace s (4%); D-7 says the results are not readable by ibench's loader; `fairness_jain_team` added (D-11) and the runs rebuilt with `report --rederive`.

## [N4.1] SLURM comparison

- 2026-12-06: `slurm/`: SLURM 24.11.5 in containers on the colima-gcs daemon (Debian trixie packages, base image pinned by digest, packages by version): munge, slurmctld and slurmd nodes c1, c2, c3 with 4, 4 and 8 SIMULATED GPUs (gres.conf over placeholder devices); configs generated from `GPU_MIX` by `python -m gcs.slurm conf`; `make slurm-up`, `make slurm-down` (D-12).
- 2026-12-06: `traces/trainexp-synthetic-v1-seed42`: the 29 train + exp jobs of `synthetic-v1-seed42`, unchanged (`python -m gcs.traces subset`, `make trace-subset`).
- 2026-12-06: `gcs.slurm` + `gcs.slurm_agent`: trace job -> sbatch (tasks as the gang, GPUs per task, partition per queue carrying its priority, whole-minute time limit); a stdlib agent in the controller submits at `submit_s / speedup` and polls `squeue`; observations become N2.1 events per virtual pod; SLURM's jobcomp log is kept as a cross-check (D-13).
- 2026-12-06: `gcs.collect`: scheduler-aware field lists (`scheduler: slurm` on every SLURM row), set summaries name the scheduler and say when a trace has no inference jobs; `gcs.compare` writes `results/comparisons/` from `make report` (D-14).
- 2026-12-06: runs: SLURM backfill and the default kube-scheduler on the subset, 3 repeats each at speedup 30; the comparison is descriptive (no SLURM threshold in the prereg). Live tests in `tests_integration_slurm/` (`make test-integration-slurm`).
- 2026-12-06: owner decision D-15: a second 3-repeat set per scheduler, published beside the first (never pooled); `replay_valid` label (submit lag <= 3.0 trace s, from the N2.1 runs) on every run, retroactive and label-only; `host_loadavg` in new runs; one comparison file per set pair.
- 2026-12-06: verifier fixes (L-10): tests for every `run_set` refusal; the jobcomp check now needs one record per polled job; the fake squeue lists finished jobs only with `-t all`; `poll_p50_s` asserted; new runs store the agent's `realtime_t0`, so `jobcomp_max_dev_s` can be recomputed from the files (`slurm.jobcomp_deviation_from_run`); D-13's time-limit range corrected to 1.41x-4.0x; README caveats on backfill and time limits, and on SLURM's p50 as a compression artefact; set-2 kube annotation; set-1 annotations updated; caveat numbers checked against results by `tests/test_n41_caveats.py`.

## [N5.1] Real-VM runbook

- 2026-12-06: `runbook/`: scripts 00-05 and `runbook-check.sh` for one Ubuntu 24.04 GPU VM (auto-shutdown safeguard, NVIDIA driver 620.70.10 with open modules, CUDA 13.5 + deviceQuery/vectorAdd, Docker + NVIDIA Container Toolkit 1.20.2, DCGM exporter 4.10.0 by digest on 127.0.0.1, the measured session). Idempotent, `set -euo pipefail`, `--dry-run` on every script; pins in `runbook/versions.env`; step-by-step `runbook/README.md` with verification commands, cost plan and teardown checklist.
- 2026-12-06: `make runbook-check` (refuses with exit 2 on a machine without an NVIDIA GPU), `make runbook-dry-run`, `make realvm-compare`.
- 2026-12-06: `gcs.realvm`: Prometheus parser (DCGM blanks read as missing), the simulated <-> real metric map for both DCGM exporter naming schemes, a 1 Hz capture, `runinfo`, and the descriptive comparison against `gcs.simgpu`'s own prediction. Tested on NVIDIA's public sample output (attributed, "SAMPLE, NOT MEASURED").
- 2026-12-06: D-16 (AWS g6.xlarge, about $2.05 planned, $3.28 worst case per session) and D-17 (runbook design). The paid run waits for the owner's go; the contract proof skips until its results are committed.
- 2026-12-06: pre-run review fixes: vectorAdd's real success line (from the v13.5 source, L-11); the auto-shutdown deadline kept on disk and re-armed after the step-1 reboot (L-12); keyring hash test; shellcheck 0.12.0 clean (here-strings instead of grep in pipefail pipelines); `hostname` label alias; tmux warning for step 5; `--no-install-recommends`; Secure Boot via efivars; compute-log cost checked against hours x price.
- 2026-12-06: cost-safeguard fixes from the re-review: step 0 never exits unarmed (an unreadable or implausible deadline file arms now + 240 min, never later than a readable stored deadline, and is rewritten to what was armed); only a pending `MODE=poweroff` counts as armed; test for the under-a-minute power-off.
- 2026-12-07: `gcs.landvm` and `make land-vm` (D-24): README step 8 as a tool. It takes the folder (or tar or zip) that step 6 copies back as untrusted data, checks it against the D-17 pins, the vendors' success output, the renamed DCGM units, the synthetic workloads, the instance type, the session times and the step-0 auto-shutdown evidence, prints PASS or every problem, lands it (passing in `results/real-vm/<run_id>/`, failed or partial labelled in `results/real-vm/not-passing/<run_id>/`, never overwriting), and drafts the compute-log row and the cost against the plan, the session cap and the repo cap without committing anything. README steps 0, 1, 6 and 8 changed to match (the step-0 evidence file, a fresh folder for step 6).
- 2026-12-08: owner decision D-25 ("Now - I want to use GCP instead of AWS, guide step by step"): the real-VM session
  moves to Google Cloud `g2-standard-4` (1x L4) in us-central1, about $1.81 planned, $2.90 worst case per session
  (Google's prices of 2026-12-08). `runbook/README.md` rewritten for Google Cloud: plan and cost table, paid billing
  account and L4 quota, a $5 budget, a dedicated network with SSH from the owner's IP only, console and gcloud launch
  with a cloud-side cap (`--max-run-duration=4h --instance-termination-action=DELETE`,
  `--maintenance-policy=TERMINATE`, `--no-restart-on-failure`), a launch check, gcloud copy, archive copy-back,
  teardown of the VM, disks, firewall rule and network. `gcs.landvm` checks and costs the GCP session (the AWS one
  now lands as not passing); run folders may have hyphens in the instance name. Step 0 says a guest power-off only
  stops a GCP VM. Pins unchanged. D-16's AWS go is superseded; the GCP session waits for the owner's go.
- 2026-12-08: pre-run review of a8de0db (NOT READY) fixes. B1: step 1 installs `gcc` and `make` with the kernel headers
  (NVIDIA's dkms only Recommends a compiler) and stops before the reboot unless `dkms status` shows the nvidia module
  installed for the running kernel (L-17). D-26 (engineering manager): landvm requires the cloud's launch record
  (`launch-check.yaml`, teed by the launch check into `$IN`), checks machine type, zone, provisioning, the 4 h DELETE
  cap, host maintenance, restart, Secure Boot and START against `creationTimestamp`, cross-checks run.json's new
  `gce_machine_type` and `gce_zone` (from the VM's metadata server), and lands only `launch-check.json` (no project
  id); the contract test requires it. M1: gcloud is the launch path; the console path sets Data protection to "No
  backups"; step 7 deletes snapshots, resource policies and the project SSH key. M2: a paid session with no landing is
  logged as `realvm-gcp-g2-standard-4-<launch UTC stamp>-nolanding` and counted toward the $10. Minors: CUDA pin
  `cuda-toolkit-13-5=13.5.1-1`; the session-cap warning has 5 min of slack past 4 h; `curl -4`; `ZONE`, `VM`, `IN`
  set once at Launch; `--ssh-key-expire-after=8h` and plain-ssh details; the free-trial "Activate" path; the
  gpu-regions-zones link; the 3 h 30 min rule; why `--max-run-duration`; `gcloud components update`; an optional
  `default-allow-ssh` note.
- 2026-12-08: D-27 (engineering manager), after every us-central1 G2 zone was out of capacity: fallback regions
  us-east4, us-east1, us-west1 after us-central1, each at its own price (Google's pages, fetched 2026-12-08; $2.90
  worst case in each). `gcs.landvm.REGIONS` and the contract test accept a listed region with its price and a zone of
  that region, and cost the session there; README fallback steps, a subnet per fallback region on `gcs-n51-net`
  and its teardown.
- 2026-12-09: pre-run review of a7a0a8a (NOT READY) fixes. B1: the regional quota check no longer passes `--filter`
  to `regions describe` (gcloud rejects it); it flattens the quotas and greps `NVIDIA_L4_GPUS` (L-18, and a test
  fails on any `describe` line with `--filter`). B2: RUN-STATE says a fallback-region launch needs the owner's go in
  the owner's own words. M1: `05-workloads.sh` refuses a `GCS_REGION` that is not the VM's (metadata zone); step 5
  exports from a `case "$REGION"` block. M2: fallback step 0 stops create retries elsewhere first. Minors: fallback
  subnet deletes marked "only if you made it", `~/gcs-n51-session.env`, `$REGION` in the quota and subnet commands,
  the console path's fallback region and subnet, `GCP g2-standard-4 <region>` in the compute-log row.
- 2026-12-09: the idle guard, the owner's condition for a second session (L-19). `runbook/retry-create.sh` retries
  the Launch create, unchanged, over the 11 D-27 zones in order with each region's subnet, stopping before any create
  if a `gcs-n51` VM exists, an insert is pending or another create or copy runs, and on any error but a stockout. On
  success it writes `~/gcs-n51-session.env` and `$IN/launch-check.yaml`, prints `CREATED <zone>`, and guards the VM:
  no step-0 deadline file on it within 20 min (or no ssh) and it deletes the VM it created (same `creationTimestamp`
  only) and prints `IDLE-DELETED <zone>`; marker seen, `GUARD-RELEASED`. README section "Retry for capacity (laptop,
  unattended)" with the rule that the orchestrator asks the owner no question while a paid retry or guard runs.
  Tests against a fake gcloud in `tests/test_n51_retry.py`.
- 2026-12-09: pre-run review of d3f09df (NOT READY) fixes (L-20). B1: the guard is `runbook/idle-guard.sh`, started
  detached by `retry-create.sh` under `nohup caffeinate -is` at `CREATED`; the retry prints `CREATED <zone> IN=<dir>
  GUARD-PID=<pid> GUARD-LOG=<file>` and exits 0 at once, and the guard writes its terminal tokens to its own log, which
  the README's watcher waits on. B2: one session per go, in the README and RUN-STATE, enforced by
  `~/.gcs-n51-created` and `--new-go`. M1: retried timestamp read, describe (`GONE`) and delete (confirmed). M2:
  `GUARD-ABORTED` from the guard's EXIT trap. M3: caffeinate; the laptop stays open and on power. M4:
  `CREATED-AFTER-ERROR`. M5: one `KEY_EXP` per session, `--ssh-key-expiration` on every ssh and scp. M6: the G x
  minute timing test and a fake pgrep. Minors: the guard's delete zone in us-east4-c, the quota regex, pgrep exit
  codes, `[c]reate` patterns, the cost wording, step 0 before apt jobs and cloud-init, `LAUNCH-CHECK-OK` /
  `LAUNCH-CHECK-WRONG`, the stale session file.
- 2026-12-09: second pre-run review of 756bd9a, fixed (L-21). The idle guard starts in its own session and process
  group (perl setsid), so a process-group kill of the retry's task cannot reach it. Once a create is sent, every stop
  that may have left a VM writes `~/.gcs-n51-created` as `CREATED=MAYBE` (`MAYBE-GATE`) and uses the go; the check
  before each create adopts a VM made since the first create; TERM, HUP and INT mid-create stop and check the create
  (`CREATE-INTERRUPTED`), each create has a 10-minute time-out, and `~/.gcs-n51-inflight` covers a copy killed
  outright. The guard gets the launch record's creationTimestamp, or `--created-before` the create's return time, when
  no read works; its describe, list and delete have time-outs and its ssh poll no longer holds its TERM trap. Go
  headings carry UTC times (`--new-go YYYY-MM-DDTHH:MMZ`; the fallback-region go dated 2026-12-08T19:30Z). IN and the
  guard's pid and log in the session file, every later laptop command sources it, step 6 refuses an empty IN or ZONE,
  `--quiet` on every ssh and scp. The firewall's /32 is checked against the laptop's IPv4 at start and at CREATED.
  README: never stop the retry, no test suite during a real retry, the VM's status on every poll after
  GUARD-RELEASED, cost "about $0.26 typical, at most about $0.35".
- 2026-12-09: third pre-run review of 3212e13, fixed (L-22). The watchdog, the guard and the new session watch start
  by a double fork (reparented to launchd at once), so a ppid-tree kill of the retry cannot reach them. A watchdog
  started before the first create finishes a SIGKILLed retry's create (2-minute check: adopt or MAYBE gate) or runs
  the hidden-VM check, and removes its lock. After GUARD-RELEASED the session watch keeps the laptop awake until step
  7 or the VM is gone and deletes a stopped VM within one poll. `--new-go` and the gate's GO are the newest "Owner's
  go" stamp only. Lists time out, a signal between creates or rounds runs the hidden-VM check, the inflight file is
  read before the lock, the guard retries describes for 5 min and deletes 5 times over 10 min, test hooks are refused
  in a real run, the key is pushed once at CREATED, step 0's laptop line has a single-quoted `--command`, one-line
  start command, cost "about $0.26 typical, about $0.75 at worst", shellcheck-clean.
- 2026-12-09: fourth pre-run review of 4a3bce3 (READY), findings fixed (L-23). The guard writes its own GUARD_PID and
  GUARD_LOG to the session file at GUARD-START; the guard's pid is recorded in the inflight file before it may run;
  the inflight file stays until the CREATED line, and after a kill at CREATED the watchdog prints that line itself
  (with FIREWALL-WARNING if the re-check was cut off). The watchdog starts before the lock and waits only while its pid
  runs retry-create.sh. The session watch deletes a stopped VM with `--keep-disks=boot` (the owner's "Keep its disk"),
  records KEPT_DISK, and takes STOPPING after step 7 began or the cap passed for the VM's own deletion
  (VM-GONE-EXPECTED); step 7 deletes the kept disk and checks no gcs-n51 disk is left. After CREATED-AFTER-ERROR the
  key push waits up to 3 min for RUNNING with an external IP. README: an empty GUARD_LOG is never GUARD-ABORTED, the
  firewall update cites the owner's approval and limits, "was not found" after the watch or the cap. The owner's four
  answers of 2026-12-09 are recorded in RUN-STATE.
- 2026-12-10: third paid session (owner's go of 2026-12-10T03:30Z) landed: `results/real-vm/realvm-gcp-g2-standard-4-20261210T084152Z`, `make land-vm` PASS, $0.75 (repo total $3.91 of $10). Step 1 failed on the image's 7.0.0-1021-gcp kernel and was fixed mid-session, without a review, by moving to 6.8.0-1077-gcp (README Failures and fixes).
- 2026-12-10: the kernel is pinned (D-28, L-25): `GCS_KERNEL_VERSION=6.8.0-1077-gcp`; new step 1a `runbook/01a-kernel.sh` installs it, purges other kernels' headers by the names dpkg reports, holds only `linux-image-gcp` and points GRUB at it; step 1 refuses a kernel outside the 6.8 series or headers of one. Needs a fresh review before another session.
- 2026-12-10: runbook minors after the verifier: step 1a purges only driver packages not in dpkg's `installed` state, refuses `GRUB_DISABLE_SUBMENU=y`/`true`, and checks `grub.cfg` has the `Advanced options for Ubuntu` submenu before REBOOT REQUIRED; after each reboot (step 1a, step 1) the README checks the boot id changed and `uname -r` before step 0 runs again.

## [N3.1] Scheduling policies

- 2026-12-06: owner decision D-18: build now on synthetic service times; a measured run follows when inference-bench lands, both published.
- 2026-12-06: `gcs.policies`: gang (Volcano v1.16.1 PodGroups, the vendor scheduler config minus drf and binpack, 100 ms schedule period), pack and spread (a second kube-scheduler v1.37.0 with GPU-only MostAllocated / LeastAllocated profiles), timeslice (gcs-worker2 advertises 8 time-sliced replicas; 1-GPU experiments share and run 1.6x, D-21), quota-preempt (Kueue v0.20.9 team ClusterQueues 6/4/6, priorities, preemption, victims re-run). Vendor manifests vendored as released, pinned by sha256; `make policy P=<p>` (D-20).
- 2026-12-06: replayer and collector: PodGroups and LocalQueues, a Kueue Workload watch (job-level `admitted` / `evicted` events), re-run victims, the time-sliced resource; `run_set` refuses a repeat while any policy state is left and restarts the policy's controllers first; SMOKE replays of a trace slice (`make test-integration-policy`), never written under results/.
- 2026-12-06: metric extensions (first full placement, completion on replacements, `lost_gpu_h`, `evictions`, admit time, time-sliced GPUs as fractions); the committed N2.1 and N4.1 runs re-derived with `report --rederive`: only the new summary fields were added, every existing number unchanged.
- 2026-12-06: `gcs.latency` (D-19, builder proposal pending engineering-manager approval, switched off) and `gcs.verdicts` (the prereg thresholds as proposed in the spec, into `results/comparisons/policies-<trace>.json`).
- 2026-12-06: SMOKE replays of jobs 20:32 under every policy (not results). Fixes from them: run_ids over 63 characters (a label value) refused before the cluster, short slice ids; install waits for Kueue's webhook; the gang live check is the bind spread within one schedule period. Image digests in D-20. Mutation testing: 58 of 58 caught.
- 2026-12-06: engineering manager's review: D-19 and D-21 approved, D-22 (prereg reading), D-23 (owner: MIG-style partitions cut, PRD and README edited). `useful_utilisation` beside utilisation and a lost-work sentence in the verdict; per-policy table in the verdict file; timeslice setup stated. Baseline re-derived with the approved latency model: its verdict changed from pass (2 of 3) to fail (3 of 3), with dated notes in the README and N2.1 RUN-STATE.
- 2026-12-06: measured sets, 3 repeats each on a fresh cluster: utilisation threshold fail (best quota-preempt +4.54 points, useful utilisation -1.85), gang threshold fail (training p95 wait down 0.59%, 30% needed), inference threshold pass (548.1 ms in each quota-preempt repeat). README section, compute log; `make report` printer fixed for the policies verdict file.
- 2026-12-06: verifier fixes, re-derived from committed events: down time split into before bind and bind to start (per run, set medians, verdict file, README); worst job p95 published; all-null inference p95 under the applied model fails; verdict text names the metrics outside 5%; Volcano queue `inqueue`/`unknown` refusals tested; README caveats on the inference pass and Volcano placement. Published correction: `bind_s` is now the first full placement as defined (a pod that ended without finishing no longer counts). The verifier missed one job this changes, found on re-deriving: quota-preempt r1 (set 20261206T152705Z) j013-train, bind_s and wait_s +0.146 s, partial_gang_gpu_s 1773.304 -> 1773.888, r1 partial_gang_gpu_h 0.895594 -> 0.895757. No median, percentile or verdict moved.
- 2026-12-06: re-review fixes, re-derived from committed events. Published corrections (definitions as stated; no verdict moved): partial-gang GPU time over the job's whole life, so re-admitted gangs count again (quota-preempt only: r0 0.071461 -> 0.470293, r1 0.895757 -> 1.364251, r2 0.34669 -> 0.81453 GPU-h, median 0.34669 -> 0.81453; jobs j013-train, j017-train, j032-train); start_s by the strict rule (j013-train r1 3343.284 -> 3343.294). Spec corrected (the strict bind moves one job), D-19 wording on the down-time split corrected, README placement readings and down-time reading recomputed by tests, pack/spread placement proof, lessons L-13 to L-16.
- 2026-12-06: third review PASS. Minors (docs and tests only, no number moved): README leads with the eviction-to-admission evidence for the long quota-preempt waits (0.98-1.06 wall s), contract proof also checks timeslice placement and that quota-preempt never evicted inference, spec states re-run behaviour for every per-job field, teardown slivers and the 3 dp rounding limit noted. GC-03 green.

## [N6.1] Dashboard and docs

- 2026-12-10: ibench pin v0.2.0 -> v0.3.0; the full suite passes on it. Corrected 2026-12-11: v0.3.0 was the newest tag when the pin moved. inference-bench has since tagged v0.4.0 and v0.4.1 for its SGLang N4.1 work (an N4.1 CLI and start-check, prereg amendment 3, server and sweep-report changes); gcs uses only `ibench.results` (unchanged since v0.3.0) and `ibench.prereg.prereg_unfilled` (unchanged), so the pin stays at v0.3.0 until gcs needs something newer. Only the version stamp moved (`results/manifest.json`, `tests/test_n21_collect.py`).
- 2026-12-10: runbook minors m1 to m4, tests first (nothing ran on a VM): step 1a's `GRUB_DISABLE_SUBMENU` check skips comments and reads indented, `export`ed and quoted lines; step 1a checks the pinned kernel's menu entry sits inside the `Advanced options for Ubuntu` submenu before REBOOT REQUIRED; the README's boot-id check needs a saved boot id; two stray blank lines removed from a test.
- 2026-12-10: `make site` (`gcs.site`): a static dashboard in `site/index.html` built only from git-tracked files under `results/` and `docs/compute-log.md`, with no external request. Every number names its file and pointer (`data-src`, `data-ptr`), and `tests/test_n61_site.py` re-resolves each one with its own reader. Sections: the prereg verdicts as published (two fail, one pass), the policy table and allocated share, the placement timeline per policy, fairness, SLURM vs Kubernetes, the real-VM DCGM run beside the simulated prediction with time series, the runbook status and the paid spend. `make site-check` fails on a stale page.
- 2026-12-10: `runbook/dcgm/grafana-dcgm-real-vm.json`: a Grafana dashboard over the DCGM metrics the N5.1 run captured, units checked against the exporter's names by `tests/test_n61_grafana.py`.
- 2026-12-10: `make diagrams` (`gcs.diagrams`): `docs/assets/architecture.svg` and `docs/assets/dataflow.svg`, rebuilt and checked by a test.
- 2026-12-10: README rewritten at the top: what it is (SIMULATED GPUs, SYNTHETIC trace), results at a glance with every prereg verdict, how to run it, the real-VM run and what of the runbook has not run on a VM, the paid spend ($3.91, from the compute log), the diagrams and the walkthrough. Every number in the new sections is looked up in a committed source by `tests/test_n61_docs.py`. The earlier sections are unchanged.
- 2026-12-10: `docs/assets/walkthrough.gif`, recorded on the laptop (kind on the colima profile `gcs`, no GPU, no cloud) from captured terminal output: `make cluster`, the SIMULATED GPU nodes, a SMOKE replay into a scratch folder (not a result), `make report` and the dashboard; how it was made in `docs/walkthrough.md`. Dashboard and result screenshots in `docs/assets/`.
- 2026-12-10: `docs/case-study.md` and `portfolio.yml` (kind open-source) for the portfolio page, from the committed results, changelog, decisions and lessons; `portfolio story` lists one gap (no real dataset: the trace is SYNTHETIC). GitHub Pages is not switched on; that waits for the owner.
- 2026-12-11: verifier minors (fresh verifier PASS of 2026-12-10, no blockers). The docs number check matches whole numbers only (no digit, or dot and digit, on either side; trailing decimal zeros ignored), so a fragment of a published number no longer passes; a test checks four invented fragments of published numbers (the values live only in the test, since the changelog is itself a source). The verifier's "+4.5 points" example stays sourced, by the changelog's own "4.5 h". The ibench wording is corrected: v0.3.0 was the newest tag when pinned; v0.4.0 and v0.4.1 add only SGLang N4.1 code gcs does not use. `runbook/README.md` names the m1 to m4 changes as untested on a VM; the shellcheck test's docstring is current; the portfolio learning on the partial-gang correction links the changelog. The walkthrough GIF's SMOKE scene now hides the smoke run's measured values (not committed results); the "not a result" label stays.
- 2026-12-11: PRD goal 6 reworded for clarity. It now says what the node shows: the hands-on Linux side of GPU infrastructure (drivers, kernel, packages on a real machine) that a simulated cluster cannot. The docs job-context test now covers the PRD and Tech Spec.
- 2026-12-11: `.github/workflows/pages.yml` (owner's go of 2026-12-10 for GitHub Pages through an Actions workflow): on push to main and on demand, with `contents: read`, `pages: write`, `id-token: write`, the `github-pages` environment and a concurrency group, it checks out the repo and deploys the committed `site/` folder as it is (configure-pages, upload-pages-artifact with `path: site/`, deploy-pages; each action pinned to a major version). No build step runs. `tests/test_n61_pages.py` checks it deploys `site/` and nothing else. The README says the dashboard goes live once Pages is enabled; enabling it is the owner's setting.
- 2026-12-11: GitHub Pages enabled for the repo (source: GitHub Actions), with the owner's go of 2026-12-10. The first deploy ran and the dashboard is live at https://biplob819.github.io/gpu-cluster-scheduler/. It is byte-identical to the committed `site/index.html`. The README no longer says "not live yet".
- 2026-12-11: readability pass of the project page, from the owner's review of the live page. Fix first: `portfolio.yml`'s metrics were unquoted flow mappings, so a comma split each label and its qualifier became a stray key that the page dropped ("0.59%" lost "against 30% pre-registered (fail)", so a failure read as a win; "548.1 ms" lost "under 1000 ms (pass)"; "$3.91" lost "of a $10 cap"). Every label in a flow mapping is quoted now. `tests/test_n61_page.py` reads the file with a YAML loader and checks each metric keeps its qualifier and no flow mapping has a stray key; it failed on the old file.
- 2026-12-11: readability pass, headline (the owner's choice). The page now leads with the inference p95 under quota-preempt: 548.1 ms in each of 3 repeats, down from the default kube-scheduler's 29,738.175 ms, against the pre-registered bar of under 1000 ms (pass), on synthetic service times. The two failures stay prominent: the utilisation result (+4.54 points against +10) moved from the headline into the metrics beside the gang result (0.59% against 30%), both marked (fail), and the impact list names both. A test reads the two values from the committed policy comparison.
- 2026-12-11: readability pass, plain words. Decision and lesson ids, internal commands and repo paths are gone from everything the project page renders (the story fields, evals, improvements, monitoring, learnings, methodology, alt text and captions) and from `docs/case-study.md`; links stay links, and the priorities' `source` field, which the site does not render, keeps its ids. A test fails on an id or an internal path in any rendered field or in the case study's prose.
- 2026-12-11: readability pass, calmer labels. The tagline and the overview say once, plainly, that the GPUs are simulated and the trace synthetic; after that the page uses lowercase "simulated" and "synthetic" where a reader needs the reminder, and every simulated number stays identifiable (each eval's data, the two laptop improvements, the pain evidence and the policy chart's caption say so; a test checks each). The README, the dashboard and the data keep their labels as they were.
- 2026-12-11: readability pass, a short reading for a platform owner, drawn only from the published results and phrased for this synthetic trace, in the page's impact list and at the top of the case study: quotas with preemption kept the inference services placed (548.1 ms against 29,738.175 ms; gang without preemption also got 548.1 ms); gang scheduling removed the GPU time held by half-started training jobs (4.719345 to 0.000225 GPU-hours) but barely moved training waits (0.59%); neither moved utilisation the pre-registered 10 points (best +4.54). A test rebuilds each figure from the committed policy comparison.
- 2026-12-11: readability pass, plain lessons. The lost-session lesson on the page and in the case study now says what happened in operational terms: each time the VM came up while no one was attending it, so nothing ran on it ($2.90 to the cloud's 4 h cap, then $0.26 to the idle guard); now the idle guard deletes a VM that has not started the runbook's first step within 20 minutes, and nothing that would leave the VM unattended is started while a paid retry runs. `docs/lessons.md` keeps the full record. A test keeps session-workflow wording off the page.
- 2026-12-11: `docs/how-i-built-it.md`, the CLAUDE.md deliverable that was missing, written from the changelog, decisions, lessons, specs and compute log: the node plan, the same steps for every node (spec first, tests first, thresholds before measurements, every number from a file, independent verification, decisions and lessons written down), node by node, and the real-VM session. The page's "how it was built" link and the README point at it. A test checks its numbers against the committed sources and keeps ids and job context out.
- 2026-12-11: readability pass, system design diagram (the owner's choice: add it first, keep the architecture diagram). `docs/assets/system-design.svg`, generated by `gcs.diagrams` like the others (`make diagrams`), shows where the evaluated policies act on one shared GPU pool: teams and their workloads, submission into queues, Kueue admission (quotas, priority, preemption), Volcano gang scheduling, kube-scheduler pack and spread scoring, GPU node pools with time-slicing and the simulated device layer, and the observability path (simulated exporter, Prometheus, Grafana, the event collector and the dashboard). Its legend marks what is built and tested here on the simulated cluster (solid blue), what ran on the one real GPU VM (orange: the VM and its DCGM exporter) and what is not built here (dashed: a real device plugin, multi-node GPU fabric, MIG, chargeback, topology-aware placement). It says each policy ran alone on a fresh cluster, so the stack is not a tested combination. It is the page's first image and its architecture link; the earlier diagram stays as "How the experiment is built", and the README shows both. Tests: it rebuilds byte-identically, its labels carry no numbers and claim no scale, and its legend has the three marks. The other two SVGs are unchanged.
