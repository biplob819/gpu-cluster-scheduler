# GPU Cluster Scheduler

Compare GPU scheduling policies (gang, bin-packing, sharing, quotas with preemption) on a laptop Kubernetes cluster with simulated GPUs, replaying real inference and training traces, plus SLURM and a hand-built real GPU machine.

**Status:** in build. Built node by node with [Build Harness](https://github.com/biplob819/build-harness); progress is in [docs/graph/graph.md](docs/graph/graph.md). Results, the dashboard and the walkthrough appear here as each node ships. No numbers are published until they come from committed results.

- [PRD](GPU%20Cluster%20Scheduler%20PRD.md)
- [Tech Spec](GPU%20Cluster%20Scheduler%20Tech%20Spec.md)
- [Pre-registered thresholds](docs/prereg.md)
- Dashboard (once live): https://biplob819.github.io/gpu-cluster-scheduler/

## Run the simulated cluster (laptop, no GPU)

Needs Docker, [kind](https://kind.sigs.k8s.io/) and kubectl. The GPUs are **simulated**: three kind workers
advertise `nvidia.com/gpu` (2 nodes with 4 simulated L4s, 1 node with 8 simulated A100-80GBs) through a
node-status patch, and a simulated DCGM-style exporter reports per-GPU utilisation and memory from the pods
holding each GPU. Every simulated metric starts `gcs_simulated_` and carries `simulated="true"`; nothing in it is
measured. The exporter keeps each pod's GPU indices in memory, so after an exporter restart the
per-GPU series may jump once as indices are reassigned in pod-creation order.

```bash
make cluster            # kind cluster "gcs" + simulated GPUs + Prometheus + Grafana
make test               # unit tests (the normal suite; CI runs the same)
make test-integration   # live checks against the cluster: scheduling, exporter, Prometheus, Grafana
make clean-cluster      # delete the cluster
```

Grafana: `kubectl --context kind-gcs -n monitoring port-forward svc/grafana 3000` then open
http://localhost:3000 (anonymous, read-only), dashboard "Simulated GPUs". The integration tests are not
part of the normal suite and fail, rather than skip, when no cluster is running (docs/decisions.md D-3).

## Replay a trace (N2.1)

The replayer submits each job of a trace to the cluster as a Kubernetes Job at its arrival time, compressed by
`SPEEDUP` (30 trace seconds per real second by default). The collector records every pod's events (submit,
pending with the scheduler's reason, scheduled, started, finished) and the GPU allocation per node over time.
The first trace, `traces/synthetic-v1-seed42`, is **SYNTHETIC**: 40 generated jobs (multi-GPU training gangs,
inference services, short experiments), not recorded ones. The real inference-bench and train-to-serve traces
replace it when they exist. Every row of it, and of every result, says `synthetic: true` and `simulated: true`.

```bash
make trace     # regenerate the SYNTHETIC trace from its seed (byte-identical)
make replay    # default scheduler, 3 repeats -> results/raw/<run_id>/ (refuses without the prereg)
make report    # re-derive every number from the events; rebuild results/summaries and the manifest
```

The metric formulas (queue wait, completion time, allocation share, fragmentation, makespan) are in
[specs/N2.1-replay/spec.md](specs/N2.1-replay/spec.md).

**Baseline (default kube-scheduler, SIMULATED GPUs, SYNTHETIC trace, speedup 30, 3 repeats).** Medians from
[results/summaries/default-synthetic-v1-seed42-20261205T190829Z.json](results/summaries/default-synthetic-v1-seed42-20261205T190829Z.json),
runs `default-synthetic-v1-seed42-20261205T190829Z-r0`, `-r1`, `-r2`:

| Metric (trace seconds) | Median | Per repeat |
| --- | --- | --- |
| GPU allocation share (utilisation) | 0.654 | 0.655, 0.645, 0.654 |
| Queue wait p50 / p95, all jobs | 0.4 s / 4,113 s | p95: 4,093, 4,297, 4,113 |
| Queue wait p95, multi-GPU training | 5,543 s | 5,525, 5,728, 5,543 |
| Job completion time p50 / p95 | 1,480 s / 5,939 s | |
| Makespan | 13,661 s | 13,644, 13,847, 13,661 |
| Fragmentation (mean) / time blocked by fragmentation | 0.327 / 4,681 s | |
| GPU-hours held by partly started gangs | 4.72 | 4.72, 3.82, 4.73 |
| Fairness across teams (Jain's index of mean duration / JCT) | 0.985 | 0.985, 0.985, 0.986 |
| Inference p95 latency (D-19 model, SYNTHETIC service times) | 29,738 ms | 29,738, 57,990, 11,932 |
| Share of inference requests that arrived while their service was down | 5.7% | 5.7%, 6.0%, 5.3% |

Prereg repeatability verdict on the three planned repeats:
**fail (3 of 3 prereg metrics evaluated; inference p95 outside 5%: 154.88%)**. Spreads ((max - min) / median): utilisation 1.5%, p95 wait 4.96%, training p95 wait 3.7%, inference p95 154.9%. Of the 5.7% down time (median repeat), 5.56% of requests arrived before the service's pods were bound and 0.17% between bind and start, so for the baseline the down time is mostly waiting for placement, not container start stretched by x30 (N3.1 table below).

**Note, 2026-12-06: this verdict changed.** The set was first published as
**pass (2 of 3 prereg metrics; inference p95 not evaluable, D-9)**. On 2026-12-06 the engineering manager
approved N3.1's inference latency model (docs/decisions.md D-19), and D-9 says that once the model is defined,
`make report` adds it to these runs. The events did not change. Re-derived, the inference p95 per repeat is 29,738 /
57,990 / 11,932 ms (requests arrive from submit and wait while their service is down; services were down for 5.7%,
6.0% and 5.3% of their requests). That spread is far over 5%, so the 3-metric rule gives fail. The old verdict
stays in git history and in specs/N2.1-replay/RUN-STATE.md. Later on 2026-12-06 the verdict wording was changed so
it names the metric that failed: it first read "fail (3 of 3 prereg metrics)", which looked as if all three had
failed.

The original 2-metric pass was fragile. The repeats differ because kube-scheduler picks a node
at random among equally scored nodes: the pods' CPU and memory requests are tiny and the simulated GPUs are not
part of default scoring, so nodes often tie. 21 of the 40 jobs ran on different nodes across the three repeats,
and in r1 one training chain (j024, j031, j026) waited about 204 s longer. Host load is not the cause.
A fourth run (verifier re-run, not part of the prereg set, and not committed as a result) gave utilisation
0.6533, p95 wait 4,077 s and training p95 wait 5,496 s. With it, 2 of 4 possible 3-repeat triples fail the 5%
rule (p95 wait spreads of 5.38% and 5.35%). The planned repeats stay the prereg verdict, and this context is kept
in [results/annotations.json](results/annotations.json).

Each pod also holds its GPUs about 49 trace seconds (p95 61 s) past its sleep, while the kubelet reports it
finished. That is about 4% of the mean pod duration, and it inflates completion times and the waits of jobs
queued behind it (D-8). These numbers come from a laptop with simulated GPUs and generated jobs: they show how
the default scheduler behaves on this trace, not how any real cluster performs.

Results follow ibench's file conventions (raw run folders, typed rows, manifest), but they are not readable by
ibench's `load_manifest` or `build`: the schema version and run fields differ (D-7).

## Scheduling policies (N3.1)

Five policies replay the same trace (`synthetic-v1-seed42`, speedup 30, 16 SIMULATED GPUs), each on a fresh cluster
with 3 repeats, against the N2.1 baseline: gang (Volcano), pack and spread (a second kube-scheduler scoring GPUs
only), timeslice (time-slicing on one node) and quota-preempt (Kueue team quotas with preemption). Inference latency
uses the approved model D-19 with the trace's SYNTHETIC service times (D-18); a run with measured service times
follows when inference-bench publishes. How each policy is installed and reset is in docs/decisions.md D-20 and D-21.

```bash
make clean-cluster cluster policy P=gang     # one fresh cluster per policy
make replay POLICY=gang                      # 3 repeats -> results/raw/
make report                                  # re-derive; writes results/comparisons/policies-synthetic-v1-seed42.json
```

Medians over 3 repeats, from
[results/comparisons/policies-synthetic-v1-seed42.json](results/comparisons/policies-synthetic-v1-seed42.json)
(set summaries and run IDs in `results/summaries/`). Utilisation is the allocated share (D-9); useful utilisation
leaves out GPU time lost to preemption. Times are trace seconds.

| Policy | Setup | Utilisation | Useful utilisation | Training p95 wait (s) | Partial-gang GPU-h | Lost GPU-h | Inference p95 (ms) | Worst job's inference p95 (ms) | 5% repeat rule |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| default | 16 dedicated GPUs, default kube-scheduler | 0.654 | 0.654 | 5,543 | 4.72 | 0.00 | 29,738.2 | 391,237.2 | fail |
| gang | 16 dedicated GPUs, Volcano gang | 0.684 | 0.684 | 5,510 | 0.00 | 0.00 | 548.1 | 217,033.2 | pass |
| pack | 16 dedicated GPUs, kube-scheduler MostAllocated on GPUs | 0.656 | 0.656 | 5,493 | 4.37 | 0.00 | 83,923.7 | 415,742.2 | fail |
| quota-preempt | 16 dedicated GPUs, Kueue team quotas 6/4/6 with preemption | 0.699 | 0.635 | 6,538 | 0.81 | 4.01 | 548.1 | 548.1 | fail |
| spread | 16 dedicated GPUs, kube-scheduler LeastAllocated on GPUs | 0.637 | 0.637 | 5,842 | 4.01 | 0.00 | 16,075.0 | 393,925.2 | fail |
| timeslice | 12 dedicated GPUs plus 8 time-shared slots on 4 GPUs (gcs-worker2, D-21) | 0.608 | 0.608 | 7,953 | 5.69 | 0.00 | 237,594.0 | 688,353.2 | pass |

The worst job's p95 is each inference job's own p95, the largest of them (D-19), next to the pooled p95. Down time,
split by where the service was when a request arrived (parts from the median repeat, so they add up before rounding; the per-column
medians are in the verdict file): default 5.73% = 5.56% before bind + 0.17% bind to start; gang 2.15% = 1.98% before bind + 0.17% bind to start; pack 6.41% = 6.24% before bind + 0.17% bind to start; quota-preempt 0.60% = 0.42% before bind + 0.18% bind to start; spread 5.39% = 5.23% before bind + 0.16% bind to start; timeslice 12.15% = 11.98% before bind + 0.18% bind to start. Bind to start (container start, stretched by x30) is at most 0.2% of
requests in every run. The down time is mostly waiting for placement for the baseline, gang, pack, spread and timeslice
(before bind is over 90% of it). For quota-preempt the events show what the 0.42% before bind is. Most inference
jobs were bound 0.87-2.33 trace s after submit (Kueue admission, then the bind). Five waited longer (j022, j025, j029
in r0; j022, j025 in r1): Kueue evicted a workload for each +0.48 to +0.90 trace s after submit, the victims' pods were
gone by +1.10 to +1.75 (j029 r0's victim had no running pod), and admission came +29.92 to +32.68. That is 0.98-1.06
wall s from eviction to admission every time: a fixed Kueue control-plane interval stretched by x30, not waiting for
GPUs. Compression bias of this kind only pushes latency up, so the inference verdict stands.

Prereg thresholds (reading in D-22), published as they came out:
- **utilisation: fail**. The best policy is quota-preempt: 0.699209 against the baseline's 0.653774, a gain of +4.54 points where +10 is needed. Its useful utilisation is 0.635226, -1.85 points against the baseline, because preemption threw away 4.009544 GPU-hours (median) of work that then ran again.
- **gang: fail**. The gang policy's median training p95 wait is 5,509.7 s against the baseline's 5,542.604 s, a 0.59% fall where 30% (at most 3,879.823 s) is needed. Gang scheduling did remove the partly started gangs: 0.000225 GPU-hours held by partly started gangs against the baseline's 4.719345. Training waits barely changed.
- **inference: pass**. Under quota-preempt the inference p95 is 548.1, 548.1, 548.1 ms in the 3 repeats, the trace's largest service time. Services were down for 0.7%, 0.6%, 0.3% of their requests, under the roughly 5% the model needs. This does not show that preemption protected the services: gang, with no preemption, also got 548.1 ms in all 3 repeats (down 2.1-3.3%), and spread did in 1 of 3. The pass shows the inference services stayed up under quota-preempt, nothing more.

Timeslice runs with 12 dedicated GPUs plus 8 time-shared slots on 4 GPUs. Keeping one node for sharing costs the
gangs dedicated GPUs: it leaves 5.687832 GPU-hours held by partly started gangs (median), the most of any policy, and the
longest training p95 wait (7,953.219 s). The 5% repeat rule fails for pack, spread, quota-preempt and the baseline: their
repeats differ (pack's utilisation ranges from 0.636 to 0.708; Kueue evicted work 10, 8 and 6 times in the quota-preempt repeats). Every run is labelled valid (submit lag
within 3 trace s, D-15). These are SIMULATED GPUs, a SYNTHETIC trace and SYNTHETIC service times on a laptop cluster at 30x
compression, which multiplies control-plane delays by 30: they compare the policies on this trace, not on any real cluster.

Corrections (2026-12-06), from the review of the published sets, with the old and new values in
specs/N3.1-policies/RUN-STATE.md: wait and start now use the first full placement and first full start as defined
(one job moved, j013-train in quota-preempt r1, by 0.146 s and 0.010 s), and partial-gang GPU-hours now count a gang
partly placed again after re-admission (quota-preempt only: median 0.35 to 0.81). The whole-life count also takes in
the brief teardown after an eviction, while the first pod is deleted and its partner still holds GPUs: 13 slivers of
0.008-0.161 trace s, 3.091 GPU-s across the three quota-preempt runs, which is negligible.

Under gang, Volcano tended to place pods on the most-allocated node that fit. Two readings of the committed events,
counting a bind on the most-allocated feasible node (one with enough free GPUs) by allocated share before the bind.
Reading 1, only binds where the feasible nodes differed in share: gang 15/22, 21/28, 9/16 against default 7/16, 7/18,
8/15 (repeats 0-2). Reading 2, every bind with two or more feasible nodes, a bind on a node tied for most-allocated
counted as most: gang 23/30, 25/32, 14/21 against default 10/19, 10/21, 11/18. Both are recomputed by
tests/test_n31_results.py. So part of gang's +3 utilisation points over the baseline may come from that placement,
not from gang semantics. Every gang in the committed gang runs bound all its pods within one Volcano schedule period
(largest spread 0.069, 0.172, 0.07 trace s against the 3 trace s period at x30); in every baseline run 7 of 14 gangs did not.

## Limits

- The cluster is simulated: a laptop kind cluster whose nodes advertise SIMULATED GPUs, and the trace is SYNTHETIC.
- MIG-style partitions are cut: they can't be meaningful on simulated GPUs, and time-slicing already covers GPU
  sharing (owner, 2026-12-06, docs/decisions.md D-23).

## SLURM comparison (N4.1)

`make slurm-up` starts SLURM 24.11.5 in containers: slurmctld, munge and three slurmd nodes with 4, 4 and 8
**SIMULATED** GPUs (gres.conf over placeholder devices, no GPU). `make slurm-replay` submits the train + exp jobs of
the trace (`traces/trainexp-synthetic-v1-seed42`, 29 jobs, still **SYNTHETIC**) as sbatch jobs at the same
compressed arrival times. A gang becomes tasks, a queue becomes a partition carrying its priority, and the N2.1
formulas give the metrics (D-12, D-13). The kube side is a fresh replay of the default scheduler on the same 29
jobs (D-14).

Two sets per scheduler, published side by side and never pooled (owner, 2026-12-06; D-15). Medians of 3 repeats
from [set 1](results/comparisons/slurm-vs-kube-trainexp-synthetic-v1-seed42-set1.json) and
[set 2](results/comparisons/slurm-vs-kube-trainexp-synthetic-v1-seed42-set2.json). All times are trace seconds at
speedup 30.

| Metric | Set 1 SLURM | Set 1 kube | Set 2 SLURM | Set 2 kube |
| --- | --- | --- | --- | --- |
| Queue wait p50 / p95, all jobs | 22.7 / 2,152 | 5.3 / 2,502 | 18.0 / 2,134 | 0.4 / 1,794 |
| Queue wait p95, training | 2,689 | 4,129 | 2,661 | 3,134 |
| Job completion time p50 / p95 | 1,126 / 3,811 | 1,260 / 4,244 | 1,122 / 3,785 | 1,157 / 3,506 |
| GPU allocation share (utilisation) | 0.662 | 0.602 | 0.661 | 0.631 |
| Fragmentation (mean) / time blocked by it | 0.219 / 244 | 0.357 / 2,253 | 0.219 / 268 | 0.286 / 1,280 |
| Makespan | 10,370 | 12,520 | 10,324 | 11,252 |
| GPU-hours held by partly started gangs | 0 | 2.32 | 0 | 1.74 |
| Fairness across teams (Jain) | 0.998 | 0.992 | 0.997 | 0.992 |
| Prereg 5% repeatability | pass | fail | pass | fail |
| Runs with replay_valid (submit lag <= 3 s) | 1 of 3 | 0 of 3 | 3 of 3 | 3 of 3 |
| Host load before the set (1, 5, 15 min) | not recorded (~300 by the end) | not recorded (~215) | 6.8, 20.1, 16.7 | 11.0, 14.3, 11.8 |

Runs: set 1 `slurm-backfill-trainexp-synthetic-v1-seed42-20261205T202629Z-r0..r2` and
`default-trainexp-synthetic-v1-seed42-20261205T211746Z-r0..r2`; set 2
`slurm-backfill-trainexp-synthetic-v1-seed42-20261206T043006Z-r0..r2` and
`default-trainexp-synthetic-v1-seed42-20261206T045113Z-r0..r2`. Each verdict is on 2 of 3 prereg metrics:
inference p95 is not evaluable because the subset has no inference jobs. Since 2026-12-06 each set's verdict text
names the metrics outside 5% (in `results/summaries/`), e.g. kube set 2: "fail (2 of 3 prereg metrics evaluated;
p95 wait outside 5%: 17.52%; training p95 wait outside 5%: 17.13%; ...)". The prereg sets no SLURM threshold, so
the comparison is descriptive: it reports differences and passes no verdict on them. In both sets SLURM has the
lower training p95 wait, higher utilisation, less fragmentation and the shorter makespan; the kube default has
the lower median wait. Kube's set 2 fails the 5% rule on p95 wait (spread 17.5%). Every run in that set is
replay-valid, so the cause is the default scheduler's random tie-break between equally scored nodes (see N2.1
above), not the host.

Read it with these caveats:
- **Set 1 ran under heavy host load** (a security extension plus other sessions; load average about 215-300).
  Kube r0 submitted up to 151 trace s late, and only SLURM r0 meets the replay-validity bound. SLURM r1 (largest
  submit lag 3.508 trace s) and kube r1 (3.093) sit just above the 3.0 s bound. Set 1 stays published as
  measured; context is in [results/annotations.json](results/annotations.json).
- **Priority is not the same on both sides.** SLURM carries queue priority (training ahead of experiments), while
  the default kube policy treats it as a label (D-8, D-13). That is one reason SLURM's training p95 wait is lower.
- **Backfill relies on the declared time limits.** SLURM plans its reservations with each job's `--time`, which
  overestimates the compressed run by 1.41x to 4.0x (whole minutes; D-13). In every SLURM run 10 jobs start ahead
  of an earlier-submitted job of equal or higher priority that is still pending (5 exp and 5 training jobs, most
  of them ahead of the 8-GPU j026). An overestimate can cost the job it plans around. In set-2 r0, j024 (2 x 4
  GPUs on c1 and c3) had a limit that predicted its end at 8,260 trace s, so j032 and j034 (2 x 1 GPU each) were
  backfilled onto c3 at 5,804 and 5,835 s, because their limits ended before that. j024 actually ended at 6,431,
  and j026, which needs all 8 GPUs of c3, started only once j032 and j034 had finished: about 580 trace s later.
- **Compression artefacts differ.** SLURM's higher p50 wait is the scheduling cadence compressed 30x, not
  priority: SLURM's control loop works in roughly 1 real s ticks (30 trace s), so even a job that finds free GPUs
  waits for the next pass. In set 2 the jobs that never pended waited 2 to 31 trace s, spread across that range.
  The kubelet, for its part, holds GPUs for tens of trace seconds past a pod's end, while SLURM frees them in a
  few. The per-run values are in the comparison files as `finish_lag_s`.
- The N2.1 baseline restricted to the same 29 jobs is in the file as context only. Those jobs queued behind 11
  inference jobs, so their numbers are not comparable (D-14).

Small-scale and hands-on by design: single node, one or two small GPUs, synthetic load. Anything simulated is labelled simulated.

Licence: Apache-2.0.
