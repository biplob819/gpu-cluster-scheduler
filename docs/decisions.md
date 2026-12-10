# Decisions

<!-- One entry per decision, newest last. Read the last entry for the next number; never reuse one. -->

## D-1: Use Build Harness for this repository

**Date:** 2026-12-05 · **Decided by:** owner

**Context:** Agents repeat mistakes and drift without gates and memory.
**Decision:** Build node by node behind `node_start.py` and `node_converge.py`; record decisions here and lessons in `docs/lessons.md`.
**Strongest argument against:** The ceremony slows the first week.
**Why it loses:** Each gate is written once and then runs for free on every node.
**Reopen if:** The gates cost more time than the defects they catch.

## D-2: Simulated GPUs are advertised by a node-status patch

**Date:** 2026-12-05 · **Decided by:** builder (N1.1), for engineering-manager review

**Context:** N1.1 needs kind workers that advertise `nvidia.com/gpu` so the scheduler places GPU pods only where capacity exists. Options: a fake device-plugin stub, KWOK nodes, or a node-status patch.
**Decision:** `gcs.cluster patch-gpus` runs `kubectl patch node <n> --subresource=status --type=json` to add `status.capacity["nvidia.com/gpu"]` on each kind worker (the upstream "advertise an extended resource" method); the kubelet copies it into allocatable. The node mix (2 x 4 simulated-L4, 1 x 8 simulated-A100-SXM4-80GB) lives in `gcs.cluster.GPU_MIX`, and `cluster/kind.yaml` (with the model labels) is generated from it. Checked live: the capacity survives a kubelet restart. The cluster name has one source: the Makefile's `CLUSTER` (default `gcs`) is passed to kind, kubectl (`kind-<name>`), `patch-gpus --cluster` and the integration tests.
**Strongest argument against:** A device-plugin stub hands each container real device IDs, as the NVIDIA plugin does, so "which pod holds which GPU" would come from the kubelet instead of from the exporter's own assignment.
**Why it loses:** The scheduler sees the same extended resource either way. The stub needs a gRPC server, an image build and an image load into kind, all for IDs that point at no hardware. The exporter's sticky per-pod assignment (documented in `gcs.simgpu`) gives the per-GPU view the dashboards need. KWOK loses for a different reason than first written: a mixed cluster could keep the exporter and Prometheus on kubelet nodes, but pods placed on KWOK nodes never run a container. Their start, finish and failure would come from KWOK stage rules rather than from a kubelet, so job durations in the N2.1 replay would be scripted, not run. It also adds a KWOK controller to install and pin. KWOK stays the route if the node count outgrows the laptop (Tech Spec risk 2).
**Reopen if:** A policy (time-slicing, MIG-style partitions in N3.1) needs per-device IDs in the container, a node-status patch stops surviving node restarts, or the replay needs more nodes than kubelet containers allow (then KWOK).

*Amended 2026-12-05 after the N1.1 verifier: the argument against KWOK was corrected; the decision stands.*

## D-3: Live-cluster tests live in tests_integration/, outside the default suite

**Date:** 2026-12-05 · **Decided by:** builder (N1.1), for engineering-manager review

**Context:** The live checks need a kind cluster. The normal suite (`testpaths = ["tests"]`, CI, converge) has none, and lessons L-1/L-4 forbid proofs that pass by skipping.
**Decision:** The live tests are in `tests_integration/` and run with `make test-integration` (the pinned test command plus the path). The default `testpaths` never collects them, so they can never show up as skipped or passed in the normal suite. Without a cluster they fail; they contain no skip. A unit test (`test_integration_tests_live_outside_the_default_suite`) holds this in place. The catalog proof cells cite unit tests under `tests/`, because the harness takes proofs only from `tests/` and `proofs-run` has no cluster. The live run's output is recorded in the node's RUN-STATE.md.
**Strongest argument against:** The behaviour that matters most (pods scheduled only where the GPUs are) is then proven by a recorded run, not by a gate that re-runs on every converge.
**Why it loses:** A gate that needs Docker and three minutes of cluster start-up would either skip on CI (the thing L-4 bans) or make every converge depend on a local daemon. The unit proofs pin the inputs the scheduler acts on (the advertised capacity and labels), and the integration path is one command away for the verifier.
**Reopen if:** CI gets a kind job (see D-4), at which point the integration tests can run there on every push.

## D-4: No kind job in CI at N1.1

**Date:** 2026-12-05 · **Decided by:** builder (N1.1), for engineering-manager review

**Context:** Tech Spec section 7 plans a CI integration test on a kind cluster (replay a 20-job trace under the default and gang policies). The CI steps are an exact allowlist in `tests/test_w01_harness.py`, with a single `runs-on`.
**Decision:** CI is unchanged at N1.1: the new unit tests run in the existing pytest step. The allowlist is not touched. The kind job is added with the replay test it exists for (N2.1/N3.1), as a deliberate allowlist change with its own decision.
**Strongest argument against:** The live tests from N1.1 could start running on every push now.
**Why it loses:** No push happens until the owner's go, so a CI job added now could not be watched running before N2.1 anyway. Adding it means relaxing the single-`runs-on` and no-`with:` rules, which deserves its own review rather than riding along with the cluster node.
**Reopen if:** The owner or engineering-manager wants the live tests in CI before N2.1.

*Amended 2026-12-06: the plan to add the kind job at N2.1 is superseded by D-10 (no CI job at N2.1).*

## D-5: Monitoring as plain manifests; the exporter runs the repo module from a ConfigMap

**Date:** 2026-12-05 · **Decided by:** builder (N1.1), for engineering-manager review

**Context:** The Tech Spec names kube-prometheus-stack values. Helm is not installed locally, and the stack (operator, node exporter, kube-state-metrics, alertmanager) is heavy for a 4-CPU/8 GB laptop VM. The exporter needs to run in the cluster.
**Decision:** `cluster/monitoring/` holds plain manifests: Prometheus (`prom/prometheus:v3.5.0`, static scrape of the exporter, 6 h retention, no PVC), Grafana (`grafana/grafana:12.1.0`, anonymous Viewer, provisioned datasource and the "Simulated GPUs" dashboard from `cluster/monitoring/dashboards/`), and the exporter. `src/gcs/simgpu.py` uses the standard library only. `make monitoring` ships it as ConfigMap `simgpu-code` and runs it on `python:3.12-slim`, so the cluster runs the same file the unit tests cover, with no image build. Images are pinned by tag. PyYAML is a dev-only dependency, used by the manifest tests.
**Strongest argument against:** kube-prometheus-stack is what a real cluster runs, and its ServiceMonitor pattern is closer to production.
**Why it loses:** N1.1 needs one scrape target and one dashboard. The plain manifests start in seconds, need no Helm, and every line is checked by a test. The dashboard JSON carries over to any Prometheus.
**Reopen if:** A later node needs kube-state-metrics (queue depth, pods per team in N2.1/N3.1), or the real-VM run (N5.1) wants the same stack as the laptop.

## D-6: Trace schema gcs-trace-1 and a seeded synthetic trace until the real traces exist

**Date:** 2026-12-06 · **Decided by:** builder (N2.1), for engineering-manager review

**Context:** The Tech Spec's trace v1 mixes train-to-serve training jobs, inference-bench request bursts and synthetic experiments. Neither upstream trace exists yet, and N3.1 needs a fixed trace to compare policies on.
**Decision:** A trace is `traces/<trace_id>/trace.json` + `jobs.jsonl`, one job per row with job_id, kind (train | infer | exp), team, queue, priority, gpus_per_pod, gang_size, submit_s, duration_s, service_ms (infer only), source (synthetic | ibench | t2s), source_ref, synthetic and simulated. Field types are checked with ibench's `check_raw_row`. The mapping from an ibench run and a train-to-serve job record is written in specs/N2.1-replay/spec.md, so the real traces convert with no schema change. Until then the baseline uses `synthetic-v1-seed42` from `gcs.traces.synthetic` (40 jobs over 2 trace hours, Poisson arrivals conditioned on n, about 1.2x the 16 simulated GPUs). Every synthetic row says `synthetic: true` and `simulated: true`, the loader refuses a synthetic row that drops either flag, and every result made from it carries both.
**Strongest argument against:** A synthetic trace can be tuned, knowingly or not, to flatter one policy, and N3.1 will compare policies on it.
**Why it loses:** The generator and its parameters are committed before any policy is run, and the seed is fixed. The prereg thresholds are relative to the baseline on the same trace. When the real traces land they get their own trace_id, and every policy is rerun on them.
**Reopen if:** inference-bench or train-to-serve publish job-level results (then add the converters and a `v1` trace built from them), or N3.1 needs fields the schema lacks (preemptible flag, deadlines).

## D-7: Results follow ibench's raw-result conventions, with scheduler tables; ibench pinned at v0.2.0

**Date:** 2026-12-06 · **Decided by:** builder (N2.1), for engineering-manager review

**Context:** CLAUDE.md says results use the ibench result-schema conventions, with ibench pinned by git tag. ibench's tables (runs, requests, gpu_samples, quality, cost) describe inference benchmarks. Engine, model, ttft and the rest have no meaning for a scheduler run.
**Decision:** `ibench @ git+https://github.com/biplob819/inference-bench@v0.2.0` is a runtime dependency (uv.lock pins commit 0b5b9cd). gcs reuses ibench's conventions and code rather than its inference tables: `results/raw/<run_id>/` holds run.json plus JSONL tables, every row is checked with `ibench.results.check_raw_row` against a field list, a run is never overwritten, `config_hash` comes from ibench, `prereg_unfilled` guards the run, and `manifest.json` has schema_version, ibench_version, runs, simulated_runs (plus synthetic_runs) and file hashes. The tables are the Tech Spec's own: events (primary), jobs, nodes, summary. They are JSON, not parquet, so the committed numbers can be read and diffed in review. Schema version is `gcs-results-1`. The results follow ibench's file conventions, but ibench's `load_manifest` and `build` cannot read them: the schema version and run fields differ.
**Strongest argument against:** Adding the scheduler tables to ibench's pandera schemas would give one schema registry for all four repos.
**Why it loses:** That changes another repo and needs a new ibench tag for tables only this repo uses. The field lists here are checked with ibench's own checker, so moving them into ibench later is a copy and a pin bump.
**Reopen if:** N6.1's dashboard components (from ibench) need these tables in ibench's schema, or another repo starts reading scheduler results.

## D-8: How the replay runs: one Job per trace job, sleep containers, kubectl proxy, default policy without priorities

**Date:** 2026-12-06 · **Decided by:** builder (N2.1), for engineering-manager review

**Context:** The replayer must submit jobs at trace times, and the collector must time events finely enough that time compression does not drown the result.
**Decision:**
- Each trace job is one `batch/v1` Job, with `parallelism = completions = gang_size` and `backoffLimit: 0`. Each pod requests `gpus_per_pod` nvidia.com/gpu and runs `sleep duration_s/speedup` in `busybox:1.37.0`, which `make images` pre-pulls on every node. Kueue and Volcano (N3.1) act on Jobs, so the same manifests carry over.
- A gang's pods are independent under the default scheduler. The partial-gang metric measures the GPUs a gang holds while incomplete; the containers do not wait for each other.
- The client is `kubectl --context kind-<cluster> proxy` plus HTTP. A create takes about 7 ms, against about 150 ms for a kubectl process. Watch events are newline JSON, stamped with `time.monotonic()` on receipt, because API timestamps have 1 s resolution (x30 under compression).
- Under the default policy the trace's priority and queue are labels only, with no PriorityClass, so kube-scheduler never preempts. Preemption is the N3.1 quota policy.
- Speedup is 30. In the baseline, a pod reaches its terminal phase (when the scheduler frees its GPUs) about 49 trace seconds after its sleep ends: mean 48.5 to 50.1 per repeat, p95 61 s, about 1.6 s real. That is about 4% of the mean pod duration (1,274 s). It inflates JCT, the allocation share and the waits of jobs queued behind a finishing pod, for every policy alike. Start overhead and submit lag are reported so the overhead stays visible. A higher speedup would multiply it.
- Repeats run on one cluster per policy, each in a fresh namespace that is deleted and waited for. A repeat refuses to start while any simulated GPU is allocated. The Tech Spec's "fresh cluster" is met per policy.
**Strongest argument against:** A fresh cluster per repeat would also reset scheduler caches and kubelet state.
**Why it loses:** The scheduler keeps no cross-run state that affects placement beyond the pods themselves, and the run checks for zero allocation first. A cluster rebuild costs about 3 minutes of start-up per repeat.
**Reopen if:** The repeats disagree in a way traced to leftover state, or N3.1's policies install components (Kueue, Volcano) that keep state between runs.

## D-9: Metric definitions; inference latency is not modelled until N3.1

**Date:** 2026-12-06 · **Decided by:** builder (N2.1), for engineering-manager review

**Context:** The Tech Spec names the metrics but not the formulas. The prereg's 3-repeat rule names utilisation, p95 wait and inference p95.
**Decision:** The formulas in specs/N2.1-replay/spec.md ("Metrics") are binding:
- Queue wait runs from submit until the whole gang is bound. Container start is reported separately as start overhead.
- Utilisation is the time-weighted allocated share of the 16 simulated GPUs over the makespan.
- Fragmentation is 1 - largest free block / total free, time-weighted, plus the time a pending pod was blocked by fragmentation alone.
- Percentiles use linear interpolation.
- Repeatability is checked for utilisation, wait_p95_s and wait_p95_s_train.

Inference p95 latency is reported as not evaluable at N2.1. A latency model (ibench service time plus queueing) is defined with the preemption policy in N3.1, and the synthetic trace carries the per-job `service_ms` it will need.
**Strongest argument against:** Without the inference metric, the baseline cannot show the third clause of the repeat rule, and N3.1 will have no baseline value for the 1000 ms threshold.
**Why it loses:** A latency model invented now would fix the N3.1 result by construction. Queueing is in trace seconds and service time in ms, and the way they combine (a service that is up versus a burst waiting for its pod) decides whether 1000 ms is reachable. That is a modelling choice for the engineering-manager or the owner. The baseline's raw events keep everything needed to compute it later, without rerunning.
**Reopen if:** The engineering-manager or the owner defines the inference latency model, at which point `make report` adds it to these runs.

## D-10: No kind job in CI at N2.1 (supersedes D-4's plan to add it here)

**Date:** 2026-12-06 · **Decided by:** engineering-manager direction, recorded by the builder (N2.1)

**Context:** D-4 deferred the Tech Spec section 7 kind job to "N2.1/N3.1, with the replay test it exists for".
**Decision:** N2.1 adds no CI job. `ci.yml` and `ALLOWED_CI_STEPS` are unchanged. The live tests (`tests_integration/`, N1.1 and the N2.1 replay test) run locally against kind with `make test-integration`, and their output is recorded in the node's RUN-STATE.md (D-3).
**Strongest argument against:** The Tech Spec plans a CI integration test, and without it the replay is proven by a recorded run, not on every push.
**Why it loses:** This is the engineering-manager's direction for this node. A kind job needs Docker on the runner and relaxes the exact-steps allowlist, and nothing is pushed without the owner's go. The unit suite covers the replayer end to end against a fake cluster on every run.
**Reopen if:** The engineering-manager or owner asks for the CI job (N3.1 is the natural point, with the gang-policy assertion).

## D-11: Fairness is Jain's index across teams; the prereg verdict names what it did not check

**Date:** 2026-12-06 · **Decided by:** builder (N2.1, after the verifier), for engineering-manager review

**Context:** Tech Spec section 3 lists a fairness index in the summary. The PRD measures fairness as each team's share of GPU-hours against its quota, but there are no quotas before N3.1. The N2.1 verifier also found that a bare "pass" overstated a check that covered 2 of the prereg's 3 metrics.
**Decision:**
- `fairness_jain_team` is Jain's index (sum x)^2 / (n * sum x^2) over teams, where x_team is the mean of duration_s / JCT over the team's completed jobs. A team whose jobs never wait scores 1; equal treatment gives 1, and one team taking everything gives 1/n.
- When N3.1 adds quotas, the PRD's GPU-hours-against-quota share is added next to it.
- The set summary's `verdict` is a sentence, e.g. "pass (2 of 3 prereg metrics; inference p95 not evaluable, D-9)", with `verdict_status` holding the bare pass | fail | incomplete. A metric missing (or NaN) in any repeat makes the verdict fail and is named in it.
- Hand-written context (the cause of the spread, the verifier's extra repeat) lives in `results/annotations.json`. It is embedded and labelled in the summary, and never changes a number or the verdict.
- `python -m gcs.collect report --rederive` rewrites only the derived files (jobs, nodes, summary) from events.jsonl when a metric is added. run.json and events.jsonl are never rewritten.
**Strongest argument against:** A JCT-based index counts the kubelet's fixed finish overhead (D-8) and long gangs alike, so it is not a pure share.
**Why it loses:** Without quotas there is no entitled share to compare GPU-hours against. Every completed job eventually gets its requested GPU-hours, so a share-based index would sit at 1 and say nothing. Slowdown by team shows who waited, which is what the PRD's users ask about. The overhead hits every team alike.
**Reopen if:** N3.1 defines quotas (then report quota share as the primary fairness metric), or a team's jobs differ so much in length that mean slowdown misleads.

## D-12: SLURM in containers: Debian packages, munge, no slurmdbd, cgroups off, placeholder GPU devices

**Date:** 2026-12-06 · **Decided by:** builder (N4.1), for engineering-manager review

**Context:** N4.1 needs a SLURM cluster on the laptop that mirrors the kind cluster's SIMULATED GPU mix (4, 4 and 8) and runs on the colima-gcs Docker daemon. The Tech Spec names "docker compose SLURM cluster" only. Community images (e.g. slurm-docker-cluster) build SLURM from source and bring MariaDB and slurmdbd.
**Decision:**
- `slurm/Dockerfile` installs Debian trixie's packages on `debian:trixie-slim@sha256:8aa5a7bf...` (pinned by digest): `slurmctld`, `slurmd`, `slurm-client` `24.11.5-4+deb13u1`, `munge 0.5.16-1.1~deb13u1`, `python3 3.13.5-1`. The image is built locally as `gcs-slurm:24.11.5-1`; every run records the built image id (`image` = tag@sha256). `sinfo --version` says `slurm-wlm 24.11.5`, which every run records.
- `slurm/docker-compose.yml`: `slurmctld` plus slurmd nodes `c1`, `c2`, `c3`. The munge key is made at start-up in the compose volume, never in the image or the repo.
- gres.conf points at placeholder char devices `/dev/simgpu<i>` that the entrypoint makes with `mknod`. No GPU, no driver. Node features say `simulated` and the simulated model.
- `CgroupPlugin=disabled`: slurmd in a container cannot reach systemd's dbus, so it refuses to start otherwise. `proctrack/linuxproc`, `task/none`. Nothing is confined, and nothing here needs to be.
- 16 CPUs configured per node (`SlurmdParameters=config_overrides`), so CPUs never bind before GPUs. Every task asks for 1 CPU. Memory is not a consumable (`CR_CPU`).
- No slurmdbd, so no sacct. The metrics come from polled `squeue` (D-13), which times events far finer than sacct's whole seconds. SLURM's own record of each job is the `jobcomp/filetxt` log (the record SLURM keeps without a database). It is stored as `jobcomp.jsonl` beside each run's events, and each run records the largest gap between it and the polled times (`jobcomp_max_dev_s`).
- `slurm/etc/*.conf` are generated from `gcs.cluster.GPU_MIX` by `python -m gcs.slurm conf`; a test fails on drift.
- The live tests are in `tests_integration_slurm/` (`make test-integration-slurm`), outside the default suite and outside `make test-integration`, as D-3 does for kind.
**Strongest argument against:** slurmdbd plus sacct is how a real site reads job history, and QOS (the usual way to carry queue priority) needs it.
**Why it loses:** sacct times are whole seconds, which is 30 trace seconds at speedup 30, coarser than every wait the comparison is about. The partitions carry the priorities without QOS (D-13). The jobcomp log still gives SLURM's own view as a cross-check. A database container would add MariaDB and a second daemon to pin, for no number the comparison uses.
**Reopen if:** a later node needs fairshare or QOS (both need slurmdbd), or the real-VM run (N5.1) wants SLURM on real GPUs (then gres AutoDetect=nvml and cgroups on).

## D-13: SLURM replay: train + exp subset, tasks as the gang, partitions carry priority, an in-container agent polls squeue

**Date:** 2026-12-06 · **Decided by:** builder (N4.1), for engineering-manager review

**Context:** The SLURM side must run the same jobs as the kind side, at the same time compression, and produce events that the N2.1 formulas (D-9, D-11) can read unchanged.
**Decision:**
- **Subset.** The Tech Spec (section 5) says "SLURM comparison on the training + experiment subset only". `traces/trainexp-synthetic-v1-seed42` holds the 29 train and exp jobs of `synthetic-v1-seed42`, unchanged (same ids, arrivals, shapes and durations): 16 train and 13 exp. The 11 inference jobs are left out. The per-kind metrics give the train-only view.
- **Gang and GPUs.** A job becomes `--ntasks=<gang_size> --gpus-per-task=<gpus_per_pod> --cpus-per-task=1`. This is a GRES request under `select/cons_tres`, and the tasks may share a node the way the kind pods may. `--gres=gpu:N` is per node, so a 2 x 4 gang would have to be pinned either to two nodes (`--nodes=2 --gres=gpu:4`) or to one (`--gres=gpu:8`), which kube-scheduler is not.
- **Queues and priority.** One partition per queue (`training`, `experiments`, `inference`), each spanning all three nodes, with `PriorityJobFactor` set to the queue's trace priority (100, 10, 1000) and only `PriorityWeightPartition` set in `priority/multifactor`. A job whose priority differs from its partition's factor is refused, never silently changed. SLURM therefore orders training ahead of experiments. Under the default kube policy, priority is only a label (D-8). This is a real difference between the two, and the comparison states it.
- **Time limits.** `--time` = ceil((duration_s / 30 + 15 s) / 60) minutes. SLURM limits are whole minutes, so every job here asks for 1 or 2 minutes for a 15-59 s run. Backfill plans with these limits, which overestimate the run by 1.41x to 4.0x (corrected 2026-12-06 after verification; the range is computed from the subset in `tests/test_n41_caveats.py`). That is realistic for user estimates, but it is not exact knowledge, and the SLURM results depend on it: a reservation planned around a job's limit can hold an 8-GPU job back after the real job has ended (README, "Backfill relies on the declared time limits").
- **Scheduler.** `sched/backfill` with `bf_interval=1` (the minimum), `bf_resolution=1`, `bf_continue`. SLURM's control loop works in roughly 1 s ticks, so a newly submitted job waits up to about 1 real s for its first scheduling pass (up to 30 trace s). That is a compression artefact, as kube's 49 s finish lag is (D-8), and it is reported, not corrected.
- **Agent.** `gcs.slurm_agent` (standard library only, bind-mounted into the controller) submits each job at `submit_s / speedup` and polls `squeue -j <its own ids>` every 0.05 s. It reads `scontrol show job -d` when a job first runs, and stamps every observation on CLOCK_BOOTTIME. The batch scripts stamp `/proc/uptime` (the same clock, shared by every container on the VM) before and after their sleep. Running the agent in the controller avoids a `docker exec` per poll (about 0.1 s each).
- **Events.** A job of gang_size n becomes n virtual pods laid out on the nodes scontrol reports. `scheduled` is the first poll showing RUNNING, so it lags the real start by up to one poll plus the squeue call. The script's own start stamp can come before it, so start overhead can be negative (about -1 trace s). `finished` is the first poll showing COMPLETED, when the job has left COMPLETING and its GPUs are free, which mirrors the pod reaching a terminal phase. The N2.1 metrics are then computed unchanged. Partial-gang waste is 0 by construction.
- **Tags.** Results say `scheduler: slurm` in run.json and on every row (events, jobs, nodes, summary, jobcomp). Runs without the field are Kubernetes runs; the N2.1 runs are never rewritten. The SLURM run.json drops the Kubernetes-only fields (namespace, k8s_version, watch_reconnects) and adds slurm_version, polls, poll_p50_s, jobcomp_max_dev_s and slurm_conf_sha256. Runs written after the verification of 2026-12-06 also store `realtime_t0`, the agent's wall-clock start, so jobcomp_max_dev_s can be recomputed from run.json, events.jsonl and jobcomp.jsonl. Committed runs are not rewritten. Without it, their value can be checked only as written.
**Strongest argument against:** Carrying priority into SLURM while the kube default ignores it mixes two differences (backfill with reservations, and priority ordering) into one comparison.
**Why it loses:** The task is to compare "how SLURM and Kubernetes handle the same trace". A SLURM site carries queue priority as partitions or QOS, and dropping it would compare a SLURM nobody runs. The per-kind waits show where the priority went (train against exp). A no-priority SLURM run would be one config line and one more set if the engineering-manager wants the effect split out.
**Reopen if:** the engineering-manager wants backfill isolated from priority, or the real traces carry per-job priorities that partitions cannot express (then QOS, with slurmdbd, D-12).

## D-14: The comparison: fresh kube runs on the subset; the restricted N2.1 baseline is context only; descriptive verdict

**Date:** 2026-12-06 · **Decided by:** builder (N4.1), for engineering-manager review

**Context:** The SLURM side runs 29 jobs. The committed N2.1 baseline ran 40 jobs on the same 16 GPUs. The question is whether restricting that baseline's events to the 29 jobs gives a fair kube side.
**Decision:**
- It does not. In the N2.1 runs the 29 jobs queued behind 11 inference jobs (21% of the trace's requested GPU-hours), so their waits and JCTs carry load the SLURM side never sees. Restricting the events also drops that load from utilisation, fragmentation and makespan. The kube side is therefore a fresh `make replay` of the unchanged default policy on `trainexp-synthetic-v1-seed42`: 3 repeats, speedup 30, on the same source code as the SLURM set (`src/` identical to f076ac7; the later commits changed only results, tests and docs).
- `results/comparisons/slurm-vs-kube-trainexp-synthetic-v1-seed42-set<n>.json`, one per pair of sets since D-15 (built by `make report` with `gcs.compare`), holds, for each metric, both sides' per-repeat values and medians, the difference slurm - kube and its percentage of the kube median. The restricted N2.1 baseline (job-level metrics only, re-derived from the committed events) sits beside it, labelled "not comparable, context only".
- Repeatability: the prereg 5% rule is applied to each side on the metrics it names that apply (utilisation, wait_p95_s, wait_p95_s_train). Inference p95 is not evaluable: the subset has no inference jobs.
- Verdict: descriptive. docs/prereg.md sets no SLURM threshold, and none is invented or added here.
- Superseded in part by D-15: the comparison now pairs the n-th set of each side instead of taking the latest set.
**Strongest argument against:** The restricted baseline needs no new runs, and a reader may expect the comparison to be against the committed baseline.
**Why it loses:** Its waits are measured under more load than the SLURM side carries, and with no way to correct for it. The fresh kube set costs about 25 minutes of laptop time ($0). The restricted numbers stay visible, so the size of the load effect can be seen.
**Reopen if:** the owner adds a SLURM threshold to the prereg (then the comparison gets a verdict), or the subset changes (then both sides rerun).

## D-15: A second set of each scheduler, both sets published; a replay-validity label for every run (owner, 2026-12-06)

**Date:** 2026-12-06 · **Decided by:** owner (relayed by the engineering manager); the bound is the builder's call, fixed here before the second set ran

**Context:** The first SLURM and kube sets on the subset ran while the host's load average was 215-305 (a jamf security extension and other sessions). Kube r0 submitted jobs up to 151 trace s late. The kube set fails the prereg 5% rule; the SLURM set passes.
**Decision (owner):**
- Today's two sets stay published exactly as measured. Each scheduler gets a second 3-repeat set on the same subset with the same scheduling code, published beside the first. Neither replaces the other. Each set's prereg 5% verdict is reported on its own; sets are never pooled, and none is chosen over another. `gcs.compare` writes one file per pair (`slurm-vs-kube-<trace>-set<n>.json`: the n-th SLURM set against the n-th kube set), replacing the single latest-set file.
- Before each set the host's 1, 5 and 15 minute load averages are read once and stored in each of its runs as `host_loadavg`. There is no gate that waits for a quiet host.
- From now on every run carries a replay-validity label. The label is applied retroactively, as a label only: no run is removed, replaced or re-weighted, and the label never changes a verdict.
**Decision (builder, the bound):** `replay_valid` = `submit_lag_max_s <= 3.0` trace seconds (`metrics.REPLAY_LAG_BOUND_S`), stored in each run's derived `summary.json`. Because it is derived, `make report --rederive` adds it to every run without touching run.json or events.jsonl. The three clean N2.1 runs had a largest submit lag of 0.301 to 0.302 trace s, which is the replayer's 10 ms loop at speedup 30. The bound is 10x that, rounded: 3.0 trace s, or 0.1 real s. Ordinary jitter cannot reach it, and it stays below the closest two arrivals in the trace (9.4 s apart), so a run within the bound can never swap two arrivals. Applied to the first sets, it labels SLURM r0 valid and r1 (3.508) and r2 (20.489) invalid, and all three kube runs invalid (150.832, 3.093, 7.780). All N2.1 runs are valid.
**Strongest argument against:** A bound set after the first sets are known could be tuned to them.
**Why it loses:** It is fixed from the N2.1 runs alone, by a rule written down before the second set runs. The label hides nothing, because every run and every verdict stays published.
**Reopen if:** the replayer's loop period changes (then rescale the bound), or a trace has arrivals closer together than 3 trace s.

## D-16: The real-VM run: AWS g6.xlarge (1x L4) on demand, a 2.5 h session capped at 4 h by an auto-shutdown

**Date:** 2026-12-06 · **Decided by:** builder (N5.1), for the owner's go; no account, VM or credential was used to decide it

**Context:** The PRD caps the real-VM run at $10 (this repo's share of the workspace's $30). It needs one Ubuntu VM with one small GPU where the driver can be installed by hand, so container-only GPU services are out, and so are images that ship the driver preinstalled. Prices were read on 2026-12-06 from public price lists (sources and links in `runbook/README.md`): AWS g6.xlarge (L4) $0.8048/h and g4dn.xlarge (T4) $0.526/h in us-east-1 (AWS public price list, published 2026-12-03); GCP g2-standard-4 (L4) $0.7068/h in us-central1 (gcloud-compute.com, an aggregator; Google's own page did not render for the fetch); Azure NC4as_T4_v3 (T4) $0.526/h (instances.vantage.sh, region not stated); Lambda 1x A10 $1.29/h (lambda.com, driver stack preinstalled).
**Decision:**
- Provider and VM: AWS EC2 `g6.xlarge` in us-east-1, on demand, Canonical Ubuntu 24.04 (the plain AMI), 100 GB gp3 root deleted on termination, SSH from the owner's IP only. The L4 matches the simulator's `simulated-L4` nodes (23034 MiB), so the comparison is like for like. Fallback: `g4dn.xlarge` (T4) on the same steps if no L4 quota; GCP `g2-standard-4` as the second provider.
- Cost plan: about 2 h of work in a 2.5 h budget, about $2.05 (compute $0.8048/h + gp3 about $0.011/h + public IPv4 $0.005/h). Worst case for one session is the 4 h auto-shutdown: $3.28. Two sessions stay under $6.60.
- Safeguards: `00-safeguard.sh` writes an absolute deadline (first run + 240 min) to `/var/lib/gcs-runbook/deadline` and arms an OS power-off at it; re-run after every reboot (step 1 reboots, and a reboot clears systemd's schedule in `/run`), it re-arms to the same deadline, never later, and powers off at once if the deadline has passed (the script refuses windows over 300 min); the instance's shutdown behaviour is Terminate, so the power-off ends all billing; a $5 AWS Budget with alerts; `05-workloads.sh` refuses to start without a scheduled shutdown; a teardown checklist in the README.
- Every session: the owner's go first, then a row in docs/compute-log.md with hours and cost.
**Strongest argument against:** GCP g2-standard-4 is about $0.10/h cheaper for the same GPU, and g4dn.xlarge about $0.28/h cheaper.
**Why it loses:** On a 2.5 h session the saving is $0.25 to $0.70. The AWS price comes from AWS's own price list; the GCP one could only be read from an aggregator today. The T4 matches no simulated node. Both other choices remain written fallbacks with the same scripts.
**Reopen if:** the owner prefers another provider or already holds credits there, the L4 quota is refused, or the prices change by more than 20% before the run.
**Superseded (2026-12-08) by D-25:** the owner moved the session to Google Cloud. The AWS plan, its prices and its go stay here as history.

## D-17: How the real-VM runbook works: pinned vendor packages, a standalone exporter, synthetic jobs, a descriptive comparison

**Date:** 2026-12-06 · **Decided by:** builder (N5.1), for engineering-manager review

**Context:** The Tech Spec asks for a hand install of driver, CUDA, container toolkit and DCGM exporter on one VM, "one t2s job and one ibench service", DCGM metrics captured, and the simulator compared with the real run.
**Decision:**
- **Expected outputs** of vendor tools come from the vendor's source at the pinned tag, cited by file and line in the README (L-11): deviceQuery `Result = PASS` (deviceQuery.cpp line 331), vectorAdd `Unified Memory: CPU and GPU answers match` (vectorAdd.cu line 128).
- **Packages:** everything NVIDIA comes from NVIDIA's CUDA apt repository for Ubuntu 24.04 (cuda-keyring checked by sha256). Driver 620.70.10, the build `cuda-compat-13-5` comes from, held by `nvidia-driver-pinning-620.70.10`, with open kernel modules (`nvidia-open`). CUDA toolkit `cuda-toolkit-13-5=13.5.0-1` (2026-12-08: now `13.5.1-1`, the newest in the repo; the meta package Depends on its parts with `>=`, so 13.5.0-1 already pulled the 13.5.1 parts, and the pin now says so; release 13.5 is unchanged). Container toolkit 1.20.2-1 (all four packages pinned and held). Docker is Ubuntu's `docker.io`, not pinned: its version is recorded in run.json. Images are pinned by digest. Every pin lives in `runbook/versions.env`.
- **Exporter:** DCGM exporter 4.10.0 with embedded DCGM 4.8.0, standalone in Docker (not Kubernetes mode, so no pod labels), on 127.0.0.1 only, collect interval 1 s. No host DCGM packages: the exporter embeds DCGM, and a second host engine could compete for the profiling fields.
- **Metric names:** exporter 4.9.0 renamed the default metrics and changed units (percent to 0-1 ratio, MiB to bytes). The simulator mirrors the old names. `gcs.realvm.METRIC_MAP` reads both schemes and converts to the simulator's units, so N1.1's dashboards and the simulator need no change. The `gcs.simgpu` docstring's claim that "dashboards carry over" now says this. The exporter's host label is `hostname` since 4.8.3 (the simulator's `Hostname`); the comparison treats them as one. Three simulated metrics have real counterparts; `gpu_allocated` and `exporter_scrape_ok` do not, and the comparison says so.
- **Jobs:** the training job is a synthetic PyTorch MLP (`runbook/workloads/train_synthetic.py`) standing in for the train-to-serve LoRA job, which is not published yet (TS-02 still building). The inference service is vLLM 0.34.0 serving Qwen2.5-0.5B-Instruct FP16 (prefix caching off, memory fraction 0.90, both set explicitly per L-9), loaded by the pinned ibench `run` (short cell, concurrency 16). Both are labelled synthetic load: `synthetic_workload: true` in run.json.
- **Comparison:** the prediction comes from `gcs.simgpu.samples` itself (one node of the real GPU's model and memory; a held GPU uses the simulator's defaults of 90% and half the memory). Per window (idle, whole job, steady state), the real series' statistics sit beside the simulated value. Descriptive: the prereg has no threshold for the real run, and none is invented here.
- **Runbook location:** `runbook/README.md`, beside its scripts (Tech Spec layout). The PRD's `docs/runbook-real-gpu.md` path is left for N6.1 to link or redirect.
- **The contract proof** (`tests/test_n51_real_run.py`) skips until `results/real-vm/realvm-*/run.json` is committed, as inference-bench IB-02 does, so N5.1 cannot converge before the paid run.
**Strongest argument against:** Running the real train-to-serve job and a full ibench `bench` would make the comparison closer to the Tech Spec's wording.
**Why it loses:** The train-to-serve job does not exist yet, and waiting for it would hold N5.1 and N6.1. The simulator models a job only as "a pod holding N GPUs", with no model of the job's internals, so any job that keeps the GPU busy tests the same thing. The README says which jobs ran.
**Reopen if:** train-to-serve publishes its job before the paid run (then swap the training job: one line in `05-workloads.sh`), or the owner adds a prereg threshold for the real run.

## D-18: N3.1 starts now on synthetic service times; a measured run follows when inference-bench lands (owner, 2026-12-06)

**Date:** 2026-12-06 · **Decided by:** owner (relayed by the engineering manager)

**Context:** The N2.1 hand-off asked for an inference latency model grounded in inference-bench's measured latency. inference-bench has not published job-level results yet, and N3.1 would otherwise wait for it.
**Decision (owner's words):** "Start now, synthetic times (Recommended)": build all four policies now on the kind cluster. The latency model is fixed in a decision before any run, and the result is labelled as using synthetic service times. When inference-bench lands, a second labelled run uses the measured times. Both are published, nothing swapped.
**Strongest argument against:** A threshold met on synthetic service times says less than one met on measured times.
**Why it loses:** The owner's call. The label travels with every result, and the measured run is published beside the synthetic one, not instead of it.
**Reopen if:** The owner changes it.

## D-19: Inference latency model: demand arrives from submit, one request per trace second, latency = wait until the service is up + service_ms

**Date:** 2026-12-06 · **Decided by:** approved by engineering manager, 2026-12-06 (D-9 names EM or owner); proposed by the builder (N3.1) and fixed before any measured N3.1 run. Switched on in code (`gcs.latency.APPROVED = True`)

**Context:** D-9 left the model to N3.1 because the way trace-second queueing and per-job `service_ms` combine decides whether the prereg's 1000 ms is reachable. D-18 fixes the service times as the trace's synthetic `service_ms` for the first run.
**Decision (proposed):** The full model is in specs/N3.1-policies/spec.md ("Inference latency model").
- Inference jobs are every `kind == "infer"` trace job (11 in `synthetic-v1-seed42`).
- An inference job is a request burst. Its requests arrive from the replayer's submit stamp for `duration_s` trace seconds, one per trace second, whether or not the service is running.
- The service is up while `gang_size` of its pods have started and not ended (`preempted` ends a pod too).
- A request costs `service_ms` while the service is up; otherwise `(next up time - arrival) x 1000 + service_ms`. A request with no later up time is unserved and ranks above every served one.
- `inference_p95_ms` is the pooled 95th percentile (N2.1 linear interpolation) over every request. Published beside it: p50, p99, the share of requests that arrived while the service was down, unserved requests, the worst job's p95, and the label "D-19 v1, synthetic service_ms".
- "Preemption on" means the `quota-preempt` policy (D-20): Kueue preemption plus kube-scheduler priority preemption, victims re-run from the start. Inference has the highest priority and is never a victim.
- No N3.1 policy places an inference pod on a shared GPU, so `service_ms` is never scaled.

**What makes it fail:** On this trace `service_ms` is 171-548 ms, so only down time can push a request over 1000 ms. The p95 stays under 1000 ms only if the services are down for less than about 5% of their pooled demand window: about 1,000 of 20,050 trace s, or about 91 trace s (3 real s) per service on average. A preview on the committed baseline events (computed in a scratch script, written nowhere) gives down time 5.7%, 6.0% and 5.3% and inference p95 29,738, 57,990 and 11,932 ms: the baseline fails. quota-preempt passes only if inference starts within about 3 real seconds of arrival on average, container start and preemption of running jobs included.
**Strongest argument against:** A real inference service is deployed before it takes traffic, so requests should start when its pod starts.
**Why it loses:** With requests starting at pod start, every request costs `service_ms` (at most 548 ms) under every policy. 1000 ms would then hold by construction, and the threshold would test nothing about scheduling, which is the outcome D-9 was written to prevent. The trace defines an inference job as a request burst (Tech Spec section 5), and a burst arrives when it arrives. Two weaker objections: (1) time compression multiplies container start and victim termination by 30, so the down time is overstated. That bias pushes latency up, never down, so it cannot turn a fail into a pass. The published split (down before bind, from bind to start) bounds the container-start part (at most 0.2% of requests in every run) but cannot separate compressed control-plane delay before bind, such as Kueue admission and waits after a preemption, from waiting for free GPUs (corrected 2026-12-06; it said the split "shows its size"). (2) A pooled p95 can let a long, well-served service hide a short, starved one. The worst job's p95 is published next to it, and the prereg names one inference p95.
**Reopen if:** The engineering manager or owner changes the model; inference-bench publishes (then the same model runs with measured service times, labelled measured, D-18); a policy shares inference GPUs (then service time must scale with co-tenants); or the trace's service times come near 1000 ms.

## D-20: How the N3.1 policies run: Volcano for gang, a second kube-scheduler for pack and spread, a node patch for time-slicing, Kueue for quotas and preemption; reset and restart between repeats

**Date:** 2026-12-06 · **Decided by:** builder (N3.1), for engineering-manager review

**Context:** The PRD lists gang (Kueue or Volcano), packing vs spreading, time-slicing, and quotas with preemption, KAI optional. The cluster is kind v0.33.0 with kindest/node v1.37.0 on a 4-CPU, 8 GB VM. D-8 said to reopen if policies install components that keep state between runs.
**Decision:**
- **gang:** Volcano v1.16.1, `installer/volcano-development.yaml` at the tag (sha256 `af984f3f...`), vendored in `cluster/policies/vendor/`. One PodGroup per job (`minMember = gang_size`), pods with `schedulerName: volcano`. The scheduler config is the vendor's minus `binpack` and `drf`, so neither packing nor fair-share ordering rides along with gang. The schedule period is 100 ms instead of 1 s, because a 1 s tick is 30 trace s under compression. Images are pulled with `IfNotPresent` (vendor: `Always`). Volcano's compatibility table stops at Kubernetes 1.36; the live smoke on 1.37 is the evidence it works here.
- **pack / spread:** a second kube-scheduler, the cluster's own image, with two profiles. Each scores with `NodeResourcesFit` alone, over `nvidia.com/gpu` alone: `MostAllocated` (gcs-pack) or `LeastAllocated` (gcs-spread). Both are as kube-scheduler is, apart from scoring.
- **timeslice:** D-21.
- **quota-preempt:** Kueue v0.20.9, the release's `manifests.yaml` (sha256 `41d05d71...`), vendored. One ResourceFlavor, three ClusterQueues in cohort `gcs`. Nominal GPUs are the teams' shares of the trace's requested GPU-hours, rounded by largest remainder: research-a 6, product 4, research-b 6. Borrowing is unlimited. Preemption: `withinClusterQueue: LowerPriority` and `reclaimWithinCohort: Any` in every queue; product also has `borrowWithinCohort: LowerPriority` up to priority 100. PriorityClasses carry the trace priority, so kube-scheduler preempts for node fit too. Install waits, by server-side dry-run of the queues (at most 180 s), until Kueue's webhook answers: in the first smoke the Deployment reported ready while the webhook still refused connections. Jobs carry `podFailurePolicy` Ignore on `DisruptionTarget`, so a victim's pod is replaced and runs again from the start.
- **Images** (tags from the vendored manifests; digests as pulled in the 2026-12-06 smoke, `crictl inspecti`): `volcanosh/vc-controller-manager:v1.16.1@sha256:1aabd4dc38f75f4549e9571c7f5dccd959d89dd04e02908b7ad4a49259455292`, `volcanosh/vc-scheduler:v1.16.1@sha256:e47ed26b079cc4312df23ffe95a9e392d3161e78a847bd0d3b7d1708f5c3f950`, `volcanosh/vc-webhook-manager:v1.16.1@sha256:42557997cb5bf50233e9785c0bb004894b368cecf014c698b85db0478ec35ccf`, `registry.k8s.io/kueue/kueue:v0.20.9@sha256:03af4435f6446a76fc4f780e77ee1c70fa6ed751bae053ac7ae568395ad4df74`, `busybox:1.37.0@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec`. `registry.k8s.io/kube-scheduler:v1.37.0` is the copy preloaded in kindest/node v1.37.0 (image id `sha256:384eabc4fe526377d6dc985f482a20bb1b00f40948361bbac1eb163424996121`), never pulled.
- **KAI Scheduler** is not built: it is optional in the PRD, it would be a fifth scheduler stack on an 8 GB VM, and it adds no threshold.
- **State between repeats:** before each repeat the run refuses to start while any PodGroup or Workload exists, or while a Volcano Queue or Kueue ClusterQueue reports work or usage, or while the advertised resources differ from the policy's. Then it restarts the policy's controllers (and, for Kueue, checks that the webhook answers a dry-run Job). Each policy still gets a fresh cluster (D-8).
**Strongest argument against:** Kueue alone could do gang (admission with `waitForPodsReady`) and quotas, which is one component instead of two.
**Why it loses:** Kueue admits on quota, not node fit: an admitted 2 x 4 gang can still bind one pod and leave the other pending, which is the partial gang that gang scheduling exists to remove. Volcano's gang plugin binds all members or none. The cost is a different scheduler binary for the gang policy, which the README states.
**Reopen if:** Volcano misbehaves on Kubernetes 1.37 (then the native Workload API, beta in 1.37 behind `GenericWorkload`); the repeats of a policy disagree in a way traced to controller state; or the engineering manager wants KAI.

## D-21: Time-slicing is simulated on one node, for 1-GPU experiments, with a pessimistic slowdown

**Date:** 2026-12-06 · **Decided by:** approved by engineering manager, 2026-12-06, before the measured timeslice set; proposed by the builder (N3.1)

**Context:** The NVIDIA device plugin applies time-slicing to every GPU on a node: with `renameByDefault` the node advertises `nvidia.com/gpu.shared` replicas instead of `nvidia.com/gpu`. Requests for more than one replica give no more compute. The replay's sleep containers run a fixed time whatever their co-tenants, so sharing would look free unless the duration is modelled.
**Decision:**
- `gcs-worker2` (4 SIMULATED L4) advertises `nvidia.com/gpu.shared: 8` (2 replicas per GPU) and `nvidia.com/gpu: 0`. The other nodes are unchanged (12 dedicated GPUs).
- The jobs that share are the 1-GPU, single-pod experiments (9 of 40). They request `nvidia.com/gpu.shared: 1`. Training and inference never share.
- A shared pod runs `R x u x duration_s`: 2 replicas times the experiments' declared demand of 0.8 (`SIM_UTIL`), so 1.6x. This assumes its GPU always has a co-tenant, which is pessimistic for time-slicing.
- Utilisation counts a slice as 1/2 of a physical GPU (G stays 16).
- MIG-style partitions are not built (cut by the owner, D-23).
- The summary, the verdict file and the page say plainly that timeslice runs with 12 dedicated GPUs plus 8 time-shared slots on 4 GPUs, and publish its partial-gang waste as a result of the policy (engineering manager, at approval).
**Expected effect, stated before the run:** the shared node's 4 GPUs are closed to training and inference, while the 9 small jobs ask for about 1.9 GPU-hours. On this trace time-slicing is likely to lower utilisation and raise training waits.
**Strongest argument against:** A smaller shared pool (1 GPU) would fit the demand better.
**Why it loses:** The real device plugin cannot time-slice part of a node. Simulating what the plugin cannot do would flatter the policy, and the node is the smallest pool the cluster has.
**Reopen if:** The engineering manager prefers another pool or no slowdown.

## D-22: How the prereg thresholds are read for N3.1

**Date:** 2026-12-06 · **Decided by:** engineering manager, 2026-12-06, written before any measured N3.1 run (proposed by the builder in specs/N3.1-policies/spec.md, "Prereg evaluation"). docs/prereg.md is unchanged.

**Context:** docs/prereg.md names three thresholds, written by the owner. It does not say which policy is "best", which jobs are "multi-GPU training jobs", or whether "stays under" holds per repeat or on the median.
**Decision:** `gcs.verdicts` reads only committed, complete set summaries of `synthetic-v1-seed42`:
- **Utilisation.** The best policy is the N3.1 policy (gang, pack, spread, timeslice, quota-preempt) with the highest median utilisation over its 3 repeats. It passes iff that median is at least 0.10 above the baseline median (10 points of D-9's allocated share). D-9's utilisation stays the headline. Beside it, `useful_utilisation` leaves out GPU time lost to preemption, and the verdict says whether the pass depends on lost work (the best policy passes on utilisation but not on useful utilisation). The useful-utilisation column was added at the engineering manager's request.
- **Gang.** Pass iff the gang policy's median `wait_p95_s_train` is at most 70% of the baseline median. "Multi-GPU training jobs" means every training job: all 16 request at least 2 GPUs (8 x (2 pods x 1 GPU), 3 x (2 x 2), 3 x (2 x 4), 2 x (1 x 8)).
- **Inference.** Pass iff `inference_p95_ms` (D-19) is under 1000 ms in each of the 3 quota-preempt repeats (the stricter reading of "stays under"; the median is published too). The pooled down-time share it needs (under about 5%) is published beside it.
- **Repeatability.** Each set's 5% verdict is published on its own (N2.1 rule, D-15 labels). Sets are never pooled or chosen.
**Strongest argument against:** Judging the best policy after the runs lets the choice of policy drift towards whichever passes.
**Why it loses:** The best policy is fixed by a rule (highest median utilisation) written before any measured run. The rule names no policy, and every policy's numbers are published whichever passes.
**Reopen if:** The owner rewrites a threshold, or a second complete set of a policy is committed (D-15: the engineering manager names the reading).

## D-23: MIG-style partitions are cut from the project and recorded as a limit (owner, 2026-12-06)

**Date:** 2026-12-06 · **Decided by:** owner (relayed by the engineering manager)

**Decision, in the owner's words:** "Cut, record as a limit (Recommended)": drop MIG from this project's scope, and say so in the PRD and README with the reason (it can't be meaningful on simulated GPUs); time-slicing already covers GPU sharing.
**What changes:** PRD goal 3 no longer lists MIG-style partitions; the PRD's cut list and the README's limits say why. D-21 no longer leaves MIG open.

## D-24: How the VM session lands: an untrusted folder, a checked landing, a labelled place for failures, a drafted cost row

**Date:** 2026-12-07 · **Decided by:** builder (N5.1), for engineering-manager review; no account, VM or credential was used

**Context:** README step 6 copied the session straight into `results/real-vm/`, so the contract test would see unchecked files, and step 8 (the compute-log row) was manual. The results come from a rented VM, so they are data to check, never code to run (D-16 safeguards, L-12).
**Decision:** `gcs.landvm` (`make land-vm DIR= START= [END=]`) replaces the copy-then-record steps.
- **Input:** a fresh folder (or a tar or zip of it) holding exactly the run folder and `step0-safeguard.txt` (the step-0 command in the README tees the script's output, the deadline, the clock and `/run/systemd/shutdown/scheduled` into it, after every run). It is copied into a new temporary folder first, with absolute paths, `..`, symlinks and hard links, special files, names outside `A-Za-z0-9._+=@-`, duplicates (also by case), more than 5000 entries, 8 levels, 128 MiB a file, 256 MiB in all or an unexpected layout refused; sizes are counted on the bytes read, not the headers. The module has no way to run anything (no subprocess, import of data, eval or extract); every landed file is mode 0644.
- **Checks:** the pins in `runbook/versions.env` (driver, CUDA, container toolkit, exporter image and digest, and the digest `docker image inspect` measured), vendor success output (L-11), the renamed ratio and byte DCGM metrics and their units, `g6.xlarge` / aws / us-east-1, `hourly_usd` 0.8048, all six phases, the capture's coverage, a fresh comparison, the synthetic workloads' own results (train end event, an ibench vLLM run that is not the mock), the session start and end against the phases, and the step-0 evidence (`MODE=poweroff` at or before one deadline of at most 240 min that never moved, armed before the measured session).
- **Landing:** a passing session in `results/real-vm/<run_id>/`; a failed or partial one in `results/real-vm/not-passing/<run_id>/` with `LANDING.json` (status, every problem, times). Both are published (results are published pass or fail); the second place keeps a failed run from turning the contract test red for everyone. A session is never overwritten: the same bytes again change nothing, other bytes under the same run id, or the same id in the other place, are refused.
- **Cost:** hours (start to termination, to two decimals) x $0.8208/h (D-16: $0.8048 compute + $0.011 disk + $0.005 IPv4; inside the contract's 5% around hours x hourly_usd), against the plan ($2.05), one session's cap ($3.28) and the repo's $10 (all logged `realvm-` sessions counted, failed ones too, this one never twice). No termination time given: the VM may still be running, which is a loud warning and a provisional row. (Since D-25 the session is Google Cloud g2-standard-4: $0.7255/h, plan $1.81, cap $2.90; the checks read `gcp` / `g2-standard-4` / `us-central1` and 0.7068.)
- **Never:** commit, push, tag, edit the catalog or the compute log, or run git. It prints the row and the exact next commands.
**Strongest argument against:** one more tool and one more README step for a session that happens once; the owner could check by eye.
**Why it loses:** the session is the repo's only paid run and cannot be redone for free; a typo in the row or an unarmed safeguard costs money, and the files arrive from a machine nobody inspects. The tool costs no compute and every check has a test.
**Reopen if:** the real exporter's RepoDigests entry is not the pinned index digest (the `exporter_repo_digest` check would then fail a good run), or the owner would rather land failures in `results/real-vm/` itself.

## D-25: The real-VM session moves to Google Cloud: g2-standard-4 (1x L4) in us-central1, deleted by the cloud at 4 h (owner, 2026-12-08)

**Date:** 2026-12-08 · **Decided by:** owner (the provider); builder (N5.1) for the plan below, for engineering-manager review. No account, VM or credential was used, and nothing was spent.

**Decision, in the owner's words:** "Now - I want to use GCP instead of AWS, guide step by step"
**What changes (builder, from that call; every fact cited in `runbook/README.md`, read on 2026-12-08 from Google's own pages):**
- **Provider and VM:** Google Cloud Compute Engine `g2-standard-4` (1x NVIDIA L4 24 GB, 4 vCPU, 16 GB), us-central1 (zone us-central1-a, -b or -c: G2 is not offered in -f, and L4 capacity differs by zone on the day), standard (on-demand) provisioning, the plain Canonical Ubuntu 24.04 LTS image (`ubuntu-os-cloud`, family `ubuntu-2404-lts-amd64`; not a Deep Learning image, which G2 cannot boot from anyway), a 100 GiB `pd-balanced` boot disk deleted with the VM (G2 does not support `pd-standard`), no service account, Secure Boot off, its own VPC network with SSH from the owner's IP only. The GPU is the same L4 as D-16's plan, so the simulated-L4 comparison stays like for like.
- **Prices (Google's pricing pages, fetched 2026-12-08; the pages show no last-updated date):** g2-standard-4 $0.706832276/h with the L4 included, used as $0.7068/h; pd-balanced $0.000136986 per GiB-hour, so 100 GiB = $0.0137/h; one ephemeral external IPv4 on a standard VM $0.005/h; data out to North America, Europe and Asia free for the first 1 GiB a month (the results are far smaller). All in: $0.7255/h.
- **Cost plan:** about 2.5 h, about $1.81. Worst case for one session is the cloud-side cap: 4 h x $0.7255 = $2.90. Two sessions cost at most $5.80, inside this repo's $10.
- **Safeguards:** (1) the VM is created with `--max-run-duration=4h --instance-termination-action=DELETE`, so Compute Engine deletes it, and its auto-delete boot disk, 4 h after it started running; an in-guest reboot keeps that time, a stop clears it; (2) `--maintenance-policy=TERMINATE` (GPU VMs cannot live-migrate) with `--no-restart-on-failure`, so a host event never restarts it with a fresh 4 h; (3) step 0's OS power-off stays as the backstop, but on Google Cloud a power-off from the guest only STOPS the VM, which still bills its disk ($0.0137/h) until deleted, so step 7 always deletes the instance and checks for leftover disks, static IPs, snapshots, images and the firewall rule; (4) a $5 Cloud Billing budget with alerts at 50/80/100% (alerts only: Compute Engine has no spend cap); (5) a laptop check right after launch that the cap is set. D-16's "shutdown behaviour = Terminate" does not exist on Google Cloud and is dropped.
- **Pins:** unchanged. Google's own table asks for driver branch R580 or later and CUDA 13.0 or later on G2 (L4); the pins are driver 620.70.10 and CUDA 13.5 from NVIDIA's Ubuntu 24.04 repository, which is the same on any cloud. gVNIC is not needed at g2-standard-4's 10 Gbps. No script changed except step 0's closing message, which now says what a power-off does on Google Cloud.
- **The landing tool** (`gcs.landvm`, D-24) accepts the D-25 session only: `gcp`, `g2-standard-4`, `us-central1`, `hourly_usd` 0.7068, costed at $0.7255/h against $1.81, $2.90 and $10. Run folders may now carry hyphens in the instance name (`realvm-gcp-g2-standard-4-<time>`).
- **The owner's go of 2026-12-06** was for one AWS g6.xlarge session (about $2.05, cap about $3.28). It is superseded by this change and does not carry over: the GCP session waits for the owner's go.
**Strongest argument against (the builder's details, not the owner's call):** keep AWS g6.xlarge as a second accepted plan in the landing tool, so that if the L4 quota or capacity on Google Cloud is refused, an AWS session lands as PASS without a code change.
**Why it loses:** a session on AWS would need a new decision and a new go anyway (the 2026-12-06 go is superseded), and the runbook no longer carries the AWS launch and teardown steps (they stay in git history, commit 9cdebfe). Accepting a provider nobody approved would let an unplanned paid session land as passing. With one plan an AWS session still lands, labelled not passing and published; switching back is two constants and their tests.
**Reopen if:** no L4 quota or capacity in us-central1-a, -b or -c; the prices change by more than 20% before the run; the remaining Free Trial credit turns out not to cover the VM and that matters to the owner; or the owner changes provider again.

## D-26: The landing requires the cloud's own launch record, cross-checked against what the VM says it is (engineering manager, 2026-12-08)

**Date:** 2026-12-08 · **Decided by:** engineering manager (the orchestrating session, not the owner), answering the open question in the pre-run review of a8de0db; written up by the builder (N5.1). No account, VM or credential was used, and nothing was spent.

**Decision:** yes, `gcs.landvm` requires the cloud's own launch record.
- The README's launch check tees `gcloud compute instances describe $VM --format="yaml(...)"` into `$IN/launch-check.yaml`, a laptop file in the fresh incoming folder; step 6 copies the results beside it; the layout check accepts it (and nothing else new).
- landvm checks, each as its own problem: `machineType` g2-standard-4; `zone` us-central1-a, -b or -c; `provisioningModel` STANDARD; `instanceTerminationAction` DELETE; `maxRunDuration` 14400 s; `onHostMaintenance` TERMINATE; `automaticRestart` false; `enableSecureBoot` false; `creationTimestamp` within 60 s of the START given. A session without the record, with one it cannot read, or with any difference lands as NOT PASSING with the reason (published, as every session is).
- 05-workloads.sh records `gce_machine_type` and `gce_zone` in run.json from the VM's metadata server (no service account needed; basenames only), and landvm requires them to be the plan's and to equal the launch record's: the VM that ran is the VM that was launched.
- The record is read by landvm's own small parser for the plain YAML gcloud prints (no YAML library: anchors, aliases, tags, lists and the like are problems, never interpreted). It lands only as `launch-check.json`, the checked fields with names in place of gcloud's URLs, because those URLs carry the project id and the repo is public. The GC-05 contract test requires `launch-check.json` on a committed run.
**Strongest argument against:** the owner's own check of the same output at launch is enough; requiring a file adds one more way for a good session to land as not passing (a lost terminal, a missed `tee`).
**Why it loses:** the owner's eyes at launch leave no record a verifier can check, and the 4 h DELETE cap is the safeguard the whole cost plan rests on. A missing file costs a not-passing label, not the results: the session still lands and is published, and the record can be re-created while the VM exists.
**Reopen if:** gcloud's YAML output changes shape (the parser then names the line it cannot read), the launch moves off gcloud, or the owner decides the launch-time check alone is enough.

## D-27: A pre-reviewed fallback: us-central1 first, then us-east4, us-east1, us-west1, each at its own price (engineering manager, 2026-12-08)

**Date:** 2026-12-08 · **Decided by:** engineering manager (the orchestrating session, not the owner), after all three us-central1 G2 zones returned `ZONE_RESOURCE_POOL_EXHAUSTED` / stockout at 18:05Z on 2026-12-08 (no VM was created); written up by the builder (N5.1). No VM, network or credential was used by the builder; prices are from Google's public pages.

**Decision:** the plan stays us-central1. If none of its zones has capacity, the session moves to the first region in this order that has, each region costed at its own price (g2-standard-4 from https://cloud.google.com/products/compute/pricing/accelerator-optimized, the page's region list; pd-balanced from the same page's disk table; external IPv4 $0.005/h in every region from https://cloud.google.com/vpc/network-pricing; all fetched 2026-12-08). All in = the price used (4 dp) + 100 GiB x $/GiB-month / 730 + $0.005:
1. us-central1, zones us-central1-a, us-central1-b, us-central1-c: $0.706832276/h (0.7068), disk $0.10/GiB-month ($0.0137/h), $0.7255/h all in, plan $1.81, 4 h cap $2.90 (D-25).
2. us-east4, zones us-east4-a, us-east4-c: $0.704517824/h (0.7045), disk $0.11/GiB-month ($0.0151/h), $0.7246/h, plan $1.81, cap $2.90.
3. us-east1, zones us-east1-b, us-east1-c, us-east1-d: $0.706832276/h (0.7068), disk $0.10/GiB-month ($0.0137/h), $0.7255/h, plan $1.81, cap $2.90.
4. us-west1, zones us-west1-a, us-west1-b, us-west1-c: $0.706832276/h (0.7068), disk $0.10/GiB-month ($0.0137/h), $0.7255/h, plan $1.81, cap $2.90.
- Zones are the ones a read-only `gcloud compute machine-types list` showed offering g2-standard-4 on 2026-12-08. Google's zone table lists G2 in fewer (not us-east1-d, not us-west1-c); a VM can only be created where the machine type is offered, so the landing tool accepts the wider list.
- The landing tool and the GC-05 contract test accept any listed region at ITS price: run.json's `region` must be listed, its `hourly_usd` that region's price, its `gce_zone` and the launch record's zone a zone of that region (and equal). Any other combination lands as not passing, with each disagreement named. The session is costed at run.json's region (or, if that is not listed, the launch zone's region, else us-central1's price), against that region's plan and cap.
- The 4 h DELETE cap, the image, the pins and every other check are unchanged. Worst case is $2.90 in every listed region: two sessions (a failed one and its repeat) $5.80, three $8.70, inside the $10 repo cap, with a paid session that never landed logged as `realvm-gcp-g2-standard-4-<launch UTC stamp>-nolanding` and counted the same way (D-26's M2 rule).
- The subnet is regional: a fallback region gets its own subnet on the same `gcs-n51-net` network (`gcs-n51-subnet-us-east4` 10.10.1.0/24, `gcs-n51-subnet-us-east1` 10.10.2.0/24, `gcs-n51-subnet-us-west1` 10.10.3.0/24; non-overlapping), made only when needed and deleted in step 7. The firewall rule targets the network tag and covers it.
**Strongest argument against:** wait for us-central1 capacity instead; one region keeps the plan, the price and the checks single, and the retry loop may succeed within hours.
**Why it loses:** waiting has no bound, and the fallback costs nothing until used: every listed region has the same 4 h cap and a worst case of $2.90, the checks stay exact (each region's own price and zones), and switching is a variable change in one shell, reviewed now rather than improvised on the day. us-west4 ($0.79610514/h, $0.11 disk) and the non-US regions are left out: dearer, or further from the plan, and the owner's go was for a US session.
**Reopen if:** prices change by more than 20%, a listed region loses G2 or the L4 quota there is refused, or the owner wants a region outside the list (that needs a new decision and the owner's go).

## D-28: The kernel is pinned: 6.8.0-1077-gcp, installed by step 1a, and step 1 refuses any kernel outside the 6.8 series

**Date:** 2026-12-10 · **Decided by:** builder (N5.1), for engineering-manager review, after the third session's step 1 failed on the image's kernel (L-25). No VM, network or credential was used to decide it; the evidence is the session's own logs.

**Context:** D-17 pins every NVIDIA package and every image by digest, and left the kernel to the image family `ubuntu-2404-lts-amd64` on the day. On 2026-12-10 that image booted 7.0.0-1021-gcp (`linux-image-gcp` 7.0.0-1021.23~24.04.1), and the DKMS build of the pinned driver 620.70.10, the newest `nvidia-open` in NVIDIA's ubuntu2404 repository, failed for it (`uvm_dmabuf_test.c:291`, `dma_buf_move_notify` undeclared, `-Werror`). The same driver built and loaded on 6.8.0-1077-gcp (linux-image 6.8.0-1077.85, noble-updates/main) the same day, and steps 2 to 5 ran on it (run `realvm-gcp-g2-standard-4-20261210T084152Z`, run.json `kernel`).
**Decision:**
- `runbook/versions.env` pins `GCS_KERNEL_VERSION=6.8.0-1077-gcp` (the kernel the measured session ran on) and `GCS_KERNEL_SERIES=6.8` (the series step 1 accepts).
- New step 1a, `runbook/01a-kernel.sh`, before step 1: it stops first if `GRUB_DISABLE_SUBMENU` is `y` or `true` (the `GRUB_DEFAULT` below then names no entry); it purges a half-installed driver if a failed step 1 left one (only packages dpkg reports in a state other than `installed`, so a cleanly installed driver stays); installs `linux-image-`, `linux-modules-` and `linux-headers-6.8.0-1077-gcp` with `--no-install-recommends`; holds `linux-image-gcp` only; purges the `linux-gcp` and `linux-headers-gcp` metas and every headers package that is not the pinned kernel's own, naming only packages dpkg reports as present; writes `GRUB_DEFAULT="Advanced options for Ubuntu>Ubuntu, with Linux 6.8.0-1077-gcp"` to `/etc/default/grub.d/99-gcs-kernel.cfg`; runs `update-grub` and checks the entry and its `submenu 'Advanced options for Ubuntu'` are in `/boot/grub/grub.cfg`; then asks for the reboot, a check that the reconnect reached the rebooted system (the boot id changed, `uname -r` is the pin), and step 0. These are the commands that worked in the third session, with its two faults removed (L-25).
- Step 1 refuses, before any install, a running kernel outside the 6.8 series and installed headers of a kernel outside it, and names step 1a.
- The image's own kernel (7.0.0-1021-gcp on the day) stays installed as a GRUB entry; only its headers go, so DKMS builds for the pinned kernel alone.
**Strongest argument against:** pin the image instead (`--image=ubuntu-2404-noble-amd64-v2026...` with a 6.8 kernel), which needs no extra step and no extra reboot.
**Why it loses:** an image version in `ubuntu-os-cloud` can be deprecated and removed after newer ones arrive (not checked for this image), so a pinned image may be gone by the next session; and the launch line is shared with the retry, the guard and four rounds of review; changing it reopens all of them. A pinned kernel package is installed on the reviewed image, costs one extra reboot and is checked by step 1 whatever the image does next. A newer driver is not an option: 620.70.10 is the newest in NVIDIA's repository.
**Reopen if:** `linux-image-6.8.0-1077-gcp` leaves the Ubuntu archive (step 1a then stops with that message), NVIDIA publishes a driver that builds on the 7.0 GCP kernel, the CUDA pins move, or the owner wants the session on the image's own kernel.

## Owner-written decisions

The owner writes these entries in the owner's own words, once the evidence exists. Build sessions leave them alone and never draft them.

- [ ] why gang scheduling matters for multi-GPU training
- [ ] packing vs spreading, and when each wins
- [ ] time-slicing vs MIG: isolation, latency and utilisation trade-offs
- [ ] how quotas and preemption protect inference latency
- [ ] what SLURM does better and worse than Kubernetes for this workload
- [ ] what broke in the real driver/CUDA setup and how you fixed it
- [ ] what changes at 1,000 GPUs across racks.
