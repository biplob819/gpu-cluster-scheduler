# N2.1: Replayer, collector, baseline

## Problem
Every policy in N3.1 is judged against the default kube-scheduler on the same trace. That needs three things
first: a trace format that both the real traces (inference-bench requests, train-to-serve job records) and
synthetic jobs fit; a replayer that submits the trace to the kind cluster at its arrival times; and a collector
that records what the scheduler did, with metrics defined exactly enough that a second run, or a reader, gets the
same numbers from the same events. The real traces do not exist yet, so the first trace is synthetic, and it must
say so everywhere it appears.

## Scope
Delivers:
- `gcs.traces`: the trace schema (`gcs-trace-1`), a seeded synthetic generator, read/write/validate. A trace is
  `traces/<trace_id>/trace.json` (metadata) + `jobs.jsonl` (one job per line).
- `gcs.kube`: a small Kubernetes client over `kubectl --context kind-<cluster> proxy` (create, delete, list, watch).
- `gcs.replay`: turns each trace job into a `batch/v1` Job (gang = `parallelism = completions = gang_size`, each pod
  requesting `gpus_per_pod` simulated `nvidia.com/gpu`, a `sleep` container for `duration_s / speedup` seconds)
  and submits it at `submit_s / speedup` seconds after the run starts. CLI `python -m gcs.replay`.
- `gcs.collect`: watches the run's pods and records per-pod events (submit, created, pending + reason, scheduled,
  started, finished/failed/deleted, preempted); writes `results/raw/<run_id>/` (run.json, events.jsonl,
  jobs.jsonl, nodes.jsonl, summary.json), type-checked with `ibench.results.check_raw_row`; rebuilds
  `results/manifest.json` and the cross-repeat summary.
- `gcs.metrics`: the metrics below, computed only from events.jsonl plus the trace and the node capacities, so
  `python -m gcs.collect report` re-derives every committed number.
- The baseline: default kube-scheduler, trace `synthetic-v1-seed42`, 3 repeats, results committed.
- N1.1 nit: the GC-01 contract proof uses a fake clock, so a broken patch fails in milliseconds, not 90 s.

Does not deliver: any policy other than the default (N3.1); converters for real traces (the schema has the fields
they need; the mapping is below); an inference latency model (N3.1, see D-9); a CI kind job (D-10).

## Trace schema (`gcs-trace-1`)
`trace.json`: schema_version, trace_id, generator, seed (int, -1 for a recorded trace), params (JSON string),
n_jobs, jobs_sha256 (sha256 of jobs.jsonl bytes), synthetic, simulated, note.

`jobs.jsonl`, one row per job, all fields required (`?` = may be null):

| field | type | meaning |
| --- | --- | --- |
| job_id | str | unique, DNS-1123 label (it becomes the Job name) |
| kind | str | `train` (multi-GPU training), `infer` (inference service), `exp` (short experiment) |
| team | str | owning team (fairness, quotas in N3.1) |
| queue | str | queue name (Kueue LocalQueue in N3.1) |
| priority | int | larger is more urgent; the default policy only labels it (D-8) |
| gpus_per_pod | int | GPUs each pod requests, 1..8 (largest simulated node) |
| gang_size | int | pods that must all run for the job to make progress, >= 1 |
| submit_s | num | arrival, trace seconds from trace start; non-decreasing by row |
| duration_s | num | run time once started, trace seconds, > 0 |
| service_ms | num? | per-request service time for `infer` jobs (null otherwise) |
| source | str | `synthetic`, `ibench` or `t2s` |
| source_ref | str? | run id / job id in the source repo's results (null for synthetic) |
| synthetic | bool | true iff source == `synthetic` |
| simulated | bool | true for every synthetic row; a recorded row carries its source run's flag |

Real traces convert later without a schema change:
- ibench run -> one `infer` job: gpus_per_pod = tp_size, gang_size = 1, submit_s from the request start times,
  duration_s = the run's span, service_ms = p50 e2e_ms, source_ref = run_id.
- train-to-serve job record -> one `train` job: gpus_per_pod x gang_size from the job's GPU layout, duration_s =
  wall time, source_ref = its job id.

Synthetic generator v1 (`gcs.traces.synthetic`, seeded `random.Random(seed)`): Poisson arrivals over
`horizon_s`, kind by weight, shape and duration by kind (table in `SYNTHETIC_V1`). Same seed, same bytes.

## Results (ibench file conventions, D-7; not readable by ibench's load_manifest/build)
`results/raw/<run_id>/`: run.json (flat typed fields, schema_version `gcs-results-1`), events.jsonl, jobs.jsonl,
nodes.jsonl, summary.json. Every row of every file carries `simulated` and `synthetic`; a run from a synthetic
trace must say `synthetic: true` (the writer refuses otherwise) and every laptop run says `simulated: true`.
`results/manifest.json` lists runs, simulated_runs, synthetic_runs and the sha256 of every file.
`results/summaries/<policy>-<trace_id>-<set_id>.json` holds the per-repeat values, median and the prereg 5% verdict,
plus any hand-written context from `results/annotations.json`, labelled as such (it never changes a number).
`python -m gcs.collect report --rederive` rebuilds jobs, nodes and summary from events.jsonl after a metric is
added; run.json and events.jsonl are never rewritten.

## Metrics (trace seconds unless stated; computed by `gcs.metrics` from events.jsonl)
For pod p: g_p = GPUs requested, n_p = node, b_p = time it was bound (first `scheduled` event), e_p = time it
ended (first `finished`, `failed` or `deleted` event; the scheduler frees its GPUs then); a pod that never ends is
closed at the run's last event and its job counts as not completed. For job j with pods P_j:
s_j = submit time (replayer clock, just before the create call).

- **Queue wait** W_j = max_{p in P_j} b_p - s_j (until the whole gang is placed). p50 and p95 overall and per
  kind, over completed jobs.
- **Percentile** of n sorted values x_0..x_{n-1}: h = (n-1)q, x_floor(h) + (h - floor(h))(x_ceil(h) - x_floor(h))
  (linear interpolation, numpy's default). Empty set -> null.
- **Job completion time** C_j = max_{p in P_j} e_p - s_j. p50 and p95 overall and per kind.
- **Window and makespan**: T0 = min_j s_j, T1 = max over pods of e_p, makespan M = T1 - T0.
- **GPU allocation** A_n(t) = sum of g_p over pods on node n with b_p <= t < e_p; A(t) = sum_n A_n(t);
  G = total simulated GPUs (16). The share over time a(t) = A(t)/G is written as nodes.jsonl (one row per node
  at every change point).
- **Utilisation** (allocation share) U = (1/(G M)) * integral_{T0}^{T1} A(t) dt. Simulated GPUs have no real
  utilisation; this is the allocated share, the quantity the prereg's "GPU utilisation" refers to here.
- **Idle GPU-hours** = (G M - integral A dt) / 3600. **GPU-hours by team** = integral of A_team dt / 3600.
- **Fragmentation** at t: F(t) = sum_n (cap_n - A_n(t)), L(t) = max_n (cap_n - A_n(t)),
  f(t) = 1 - L(t)/F(t) if F(t) > 0 else 0. `fragmentation_mean` = (1/M) integral_{T0}^{T1} f(t) dt.
  `frag_blocked_s` = total time in [T0, T1] when some pending pod (created, not yet bound) has
  L(t) < g_p <= F(t): enough free GPUs in total, but not on any one node.
- **Partial gang** (default scheduler has no gang): for gang jobs, partial GPU-seconds =
  sum_{p in P_j} g_p * (min(max_q b_q, e_p) - b_p): GPUs held by members while another member waited.
  `partial_gang_gpu_h` sums it; `partial_gang_jobs` counts gang jobs in which a member was bound before another
  member that had to wait (one with a `pending` event).
- **Start overhead** = start - bind per pod (container start; compression multiplies it by the speedup), p50.
- **Fairness** `fairness_jain_team` = Jain's index (sum x)^2 / (n sum x^2) over teams with a completed job, where
  x_team = mean over the team's completed jobs of duration_s / C_j (1 = never waited); null if no team qualifies
  (D-11).
- **Preemptions** = pods with a `preempted` event (0 expected under the default policy, which runs no priorities).
- **Repeatability** (prereg): for each metric over the 3 repeats, (max - min) / median <= 0.05.
  Checked for utilisation, wait_p95_s and wait_p95_s_train. Inference p95 latency has no model until N3.1 (D-9),
  so it is reported as not evaluable. A metric missing or NaN in any repeat fails the set. The verdict is a
  sentence naming how many of the prereg's 3 metrics were checked and which were not, e.g. "pass (2 of 3 prereg
  metrics; inference p95 not evaluable, D-9)"; `verdict_status` carries the bare pass | fail | incomplete (D-11).

## Design
- Jobs, not bare pods: Kueue and Volcano (N3.1) act on Jobs. A gang is one Job with `gang_size` pods, so the
  default scheduler can start part of a gang; the partial-gang metric shows the waste gang scheduling removes.
- Durations are run, not scripted (D-2): the kubelet runs `sleep`, and the pod ends when the container exits.
- Time compression: one real second is `speedup` trace seconds. Kubelet and scheduler overheads are multiplied
  too; start overhead and submit lag are recorded so they can be seen.
- Event times are the collector's receive times on a monotonic clock (API timestamps have 1 s resolution).
- One cluster per policy, a fresh namespace per repeat, and a check that no GPU is allocated before a repeat starts.
- The run refuses to start if docs/prereg.md has an unfilled threshold (`ibench.prereg.prereg_unfilled`) or lacks
  the 3-repeat 5% rule, and records the prereg commit.
