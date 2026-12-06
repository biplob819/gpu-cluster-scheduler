# N3.1: Scheduling policies

## Problem
The PRD asks for at least four scheduling policies, each measured on the same trace as the N2.1 default-scheduler
baseline, with the prereg thresholds evaluated pass or fail: the best policy's utilisation gain, the training p95
wait with gang scheduling, and the inference p95 latency with preemption on. The third threshold needs an inference
latency model, which N2.1 left open on purpose (D-9): how queueing in trace seconds and the per-job `service_ms`
combine decides whether 1000 ms is reachable, so the model is fixed in a decision before any run (D-19, approved
by the engineering manager on 2026-12-06). The owner chose to build now on synthetic service times (D-18);
when inference-bench publishes, a second labelled run uses the measured times, and both are published.

## Scope
Delivers:
- `gcs.policies`: one record per policy (scheduler, the objects each trace job becomes, the objects each repeat's
  namespace needs, the advertised GPU resources, the components to install, the reset check between repeats).
- Policy manifests under `cluster/policies/<policy>/`, vendor manifests under `cluster/policies/vendor/` (released
  files, pinned by version and sha256, L-11), `make policy P=<policy>` to install them on a fresh cluster.
- Replayer and collector changes: jobs made of more than one object (Volcano PodGroup + Job), per-repeat namespace
  objects (Kueue LocalQueues), a second watch on Kueue Workloads (job-level `admitted` and `evicted` events), jobs
  whose pods are re-run after preemption, and the time-sliced resource.
- Metric extensions (below), each reducing exactly to the N2.1 formula for a run with one attempt per pod and no
  shared GPUs, so the committed N2.1 and N4.1 numbers do not change.
- `gcs.latency`: the inference latency model (D-19), switched off until the engineering manager approves it.
- `gcs.verdicts`: the prereg thresholds evaluated from the committed sets into
  `results/comparisons/policies-<trace>.json`, published pass or fail.
- The measured sets: 3 repeats per policy on `synthetic-v1-seed42`, speedup 30, labelled synthetic service times.
  **Not started until the engineering manager approves D-19 and the prereg reading.**

Does not deliver: KAI Scheduler (optional in the PRD; not built, see D-20), MIG-style partitions (the PRD's
"time-slicing; MIG-style partitions simulated": time-slicing is built, MIG is left for the engineering manager to
cut or schedule, see Open questions), a CI kind job (D-10 stands), the measured-service-time run (after
inference-bench publishes, D-18).

## Policies
All policies replay the identical trace (`synthetic-v1-seed42`, 40 jobs, 16 SIMULATED GPUs: 4 + 4 + 8), at speedup
30, with the same pod template (`busybox:1.37.0` sleeping `duration_s / speedup`, D-8), the same collector, and 3
repeats, each on one fresh cluster per policy (D-8). Each policy changes one thing against the baseline, except
`quota-preempt`, which is the PRD's bundle "team quotas with preemption for urgent inference".

| policy | what changes | how |
| --- | --- | --- |
| `default` | nothing (N2.1 baseline, not re-run) | kube-scheduler; trace priority is a label only |
| `gang` | all-or-nothing start of each job's pods | Volcano v1.16.1 scheduler; one PodGroup per job with `minMember = gang_size`; the vendor scheduler config minus `binpack` and `drf`, so neither packing nor fair-share ordering rides along; schedule period 100 ms instead of 1 s (a 1 s tick is 30 trace s under compression) |
| `pack` | place each pod on the node with the most GPUs already allocated | a second kube-scheduler (the cluster's own v1.37.0 image) with profile `gcs-pack`: score = `NodeResourcesFit` `MostAllocated` over `nvidia.com/gpu` only (every other score plugin off) |
| `spread` | place each pod on the node with the fewest GPUs allocated | the same scheduler, profile `gcs-spread`: `LeastAllocated` over `nvidia.com/gpu` only |
| `timeslice` | small jobs share GPUs | `gcs-worker2` (4 SIMULATED L4) advertises `nvidia.com/gpu.shared: 8` (2 time-sliced replicas per GPU, the NVIDIA device plugin's `renameByDefault` form) and no `nvidia.com/gpu`; 1-GPU experiments (9 jobs) request `nvidia.com/gpu.shared: 1` and run `1.6 x duration_s` (D-21) |
| `quota-preempt` | team quotas, borrowing, priorities, preemption | Kueue v0.20.9: one ClusterQueue per team in cohort `gcs` (nominal GPUs research-a 6, product 4, research-b 6: shares of the trace's requested GPU-hours, largest remainder), unlimited borrowing; PriorityClasses from the trace priority (inference 1000, training 100, experiments 10); preemption within a queue by lower priority, reclaim within the cohort, and product may preempt priority <= 100 while borrowing; pods carry the PriorityClass, so kube-scheduler also preempts for node fit; victims re-run from the start (`podFailurePolicy` ignores `DisruptionTarget`) |

KAI Scheduler is not built (D-20). Details, pins and the reasons for each choice: D-20 (components and how each
policy runs), D-21 (time-slicing model), D-19 (inference latency model).

## State between repeats (D-8 reopened by N3.1)
Gang and quota-preempt install controllers that keep state. Before every repeat `run_set` refuses to start unless:
- no simulated GPU is allocated (N2.1);
- the advertised resources equal the policy's (`timeslice` included);
- no PodGroup (gang) or Workload (quota-preempt) exists in any namespace;
- every Volcano Queue (gang) reports nothing running, pending or allocated; every Kueue ClusterQueue
  (quota-preempt) reports zero admitted, reserving and pending workloads and zero GPU usage.

Then it restarts the policy's controllers (`kubectl rollout restart` + `rollout status`: vc-scheduler and
vc-controller-manager; kueue-controller-manager, followed by a server-side dry-run Job create that must pass the
Kueue webhook; the gcs-scheduler for pack/spread), so no in-memory cache survives a repeat. Each refusal has its own
test that removes nothing else (L-10).

## Metric extensions (all reduce to the N2.1 formulas)
- **Attempts.** A job may have more pods than `gang_size` (a preempted pod is replaced, or a Kueue-evicted job is
  admitted again with new pods). Bind time `bind_s` = the first full placement: walk the job's binds and ends in time
  order; a pod counts from its bind, stops counting if it ends without `finished` (preempted, deleted, failed), and
  keeps counting once finished; `bind_s` is the first moment the count reaches `gang_size`. At the same instant an end
  applies before a bind. Because finished pods keep counting, for a job with one attempt per pod this is N2.1's max
  bind even when its pods were never all placed at the same moment (27 job runs in the committed results,
  tests/test_n31_metrics.py::test_27_committed_gang_runs_were_never_all_bound_at_one_moment). `start_s` follows the same
  rule over starts (first full start). Wait `W_j = bind_s - s_j`. Until 2026-12-06 both read "the `gang_size`-th
  earliest bind (start)", which can count a pod that had already ended. The strict rule moves exactly one committed
  job, j013-train in quota-preempt r1 (bind 3338.976 -> 3339.122, start 3343.284 -> 3343.294), checked by
  tests/test_n31_metrics.py::test_on_the_committed_events_the_strict_bind_and_start_move_one_job_only.
  Completed = at least `gang_size` pods ended with `finished`; `end_s` = the latest end among them. With one attempt
  per pod these are N2.1's "max bind" and "all finished".
- **Partial gang, for jobs that run more than once.** N2.1's definition, "GPUs held by members while another member
  waited", over the job's whole life: the GPUs held by bound, not yet ended pods, integrated over every interval in
  which fewer than `gang_size` members are placed (counted as for `bind_s`). A gang partly placed again after an
  eviction or preemption counts again. With one attempt per pod it equals N2.1's sum_p g_p * (min(max bind, e_p) -
  b_p). Until 2026-12-06 it stopped at the first full placement; only re-admitted quota-preempt jobs moved
  (tests/test_n31_metrics.py::test_on_the_committed_events_partial_gang_time_counts_every_partial_interval). It also
  counts the brief teardown after an eviction, while the first pod is deleted and its partner still holds GPUs: 13
  slivers of 0.008-0.161 trace s, 3.091 GPU-s across the three quota-preempt runs, negligible
  (tests/test_n31_results.py::test_partial_gang_counts_brief_eviction_teardown_slivers_and_they_are_negligible).
  Known rounding limit, not changed: the summary's `partial_gang_gpu_h` sums per-job values already rounded to 3 dp,
  which moves its 6th decimal by 1 in two committed runs, default-trainexp r0 and timeslice r0
  (tests/test_n31_results.py::test_the_spec_states_the_summary_rounding_limit_with_the_runs_it_moves).
- **Per-job fields for jobs that run more than once.** Every job-row field that comes from events, for a job whose
  pods were replaced or re-admitted (the trace fields are unchanged): `submit_s` the first submit; `admit_s` the
  first Kueue admission; `first_bind_s` and `first_start_s` the earliest bind and start over every attempt, ended pods
  included; `bind_s` and `start_s` the first full placement and first full start (Attempts, above); `wait_s` =
  `bind_s` - `submit_s`; `end_s` the latest end among the finished pods, and `completed` true once `gang_size`
  pods finished; `jct_s` = `end_s` - `submit_s`; `partial_gang_gpu_s` the whole-life partial-gang time
  (above); `preempted` the number of the job's pods with a `preempted` event, over every attempt; `nodes` every node
  any attempt was bound to; `pending_reasons` the distinct pending messages over every attempt, in first-seen order.
  Checked by tests/test_n31_metrics.py::test_a_gang_waits_for_a_whole_placement_and_every_partial_interval_counts
  and ::test_the_spec_states_re_run_behaviour_for_every_per_job_field.
- **Job events.** `admitted` and `evicted` (Kueue Workload conditions `Admitted` and `Evicted`, with the reason in
  `detail`) are job-level events with `pod: null`, like `submit`. `admit_s` = first `admitted` (null otherwise).
  `evictions` (summary) counts `evicted` events.
- **Lost work.** `lost_gpu_h` = GPU-hours held by pods that ended without `finished` (preempted, evicted, failed).
  Utilisation (D-9) counts them as allocated; `lost_gpu_h` is published beside it so a rise from re-run work shows.
- **Time-sliced GPUs.** A run may carry `shared` = `"<node>=<replicas>"`. On that node a pod's `gpus` counts slices;
  it holds `slices / replicas` physical GPUs in A(t), utilisation, idle and per-team GPU-hours (G stays 16
  physical GPUs). Fragmentation and `frag_blocked_s` are computed over the nodes that advertise `nvidia.com/gpu`
  (a 1-slice request can never be blocked by fragmentation). nodes.jsonl reports physical GPUs on every node.
- **Repeat rule.** With D-19 approved, `inference_p95_ms` joins `utilisation`, `wait_p95_s`,
  `wait_p95_s_train` in the 3-repeat check on every trace with inference jobs (the committed baseline's verdict
  changed accordingly; README and specs/N2.1-replay/RUN-STATE.md say why).
- **Useful utilisation** (engineering manager, 2026-12-06): `useful_utilisation` = (allocated GPU-seconds - GPU
  time lost to preemption) / (G x makespan), published beside D-9's utilisation for every run. Equal to it when
  nothing is lost.

## Inference latency model (D-19, approved by the engineering manager 2026-12-06)
Which jobs: every trace job with `kind == "infer"` (11 jobs in `synthetic-v1-seed42`, team product, queue
inference, priority 1000, 1 or 2 GPUs, one pod each).

1. **Demand.** An inference job is a request burst. Its requests arrive from the moment the job is submitted (the
   replayer's submit stamp `s_j`) for `duration_s` trace seconds, whether or not the service is running: the
   demand does not wait for the scheduler. Requests are a fixed grid, one per trace second:
   `a_k = s_j + k`, `k = 0 .. ceil(duration_s) - 1`. No randomness, so the model adds no spread of its own and the
   pooled percentile is a time-weighted one.
2. **Up.** The service is up at t when at least `gang_size` of its pods have started (container running,
   `started`) and not yet ended (`finished`, `failed`, `deleted` or `preempted`, whichever comes first). A
   preempted service is down until its replacement pod starts.
3. **Latency.** A request at `a` costs `service_ms` if the service is up at `a`. Otherwise it waits for the next
   moment `u >= a` the service is up: `L = (u - a) * 1000 + service_ms`, trace seconds counted as the modelled
   cluster's seconds. If the service is never up after `a` (only in an incomplete run) the request is unserved and
   ranks above every served request. No N3.1 policy puts an inference pod on a shared GPU, so `service_ms` is never
   scaled; a policy that did would need this model extended first.
4. **Metric.** `inference_p95_ms` = the 95th percentile (the N2.1 linear interpolation) over every request of every
   inference job, pooled; null if it falls on an unserved request (then the threshold fails). Also published:
   `inference_p50_ms`, `inference_p99_ms`, `inference_down_frac` (share of requests that arrived while the service
   was down), `inference_unserved`, the worst job's p95, and the model label
   `"D-19 v1, synthetic service_ms"` (the measured run will say `measured`).
5. **What "preemption on" means.** The `quota-preempt` policy: Kueue preemption (within a team's queue by lower
   priority, reclaim within the cohort, product preempting priority <= 100 while borrowing) and kube-scheduler pod
   priority preemption for node fit, with victims re-run from the start. Inference is the highest priority and is
   never a victim.

**What makes it fail.** On this trace `service_ms` is 171-548 ms, so a request costs over 1000 ms only while its
service is down. The p95 is under 1000 ms only if the services' pooled down time is under about 5% of their pooled
demand window: 20,050 trace s in all, so about 1,000 trace s across the 11 services, or about 91 trace s (3 real s)
per service on average, container start and any preemption of a running job included. Preview on the committed
baseline events (not written to any result; the model is not approved): down time 1,141.5 / 1,202.4 / 1,063.0 trace
s (5.7% / 6.0% / 5.3%), inference p95 29,738 / 57,990 / 11,932 ms. The baseline fails the threshold under this
model, and quota-preempt passes only if preemption gets inference running within about 3 real seconds of its
arrival on average. Time compression multiplies control-plane delays (container start, victim termination) by 30,
which can only push the latency up, never down. The published split (down time before bind, and from bind to start)
bounds the container-start part (bind to start, at most 0.2% of requests in every run); on its own it cannot separate
compressed control-plane delay before bind (Kueue admission, waits after a preemption) from waiting for free GPUs.
For quota-preempt the events do: about 1.0 wall s from eviction to admission every time (README).
(Corrected 2026-12-06: this read "shows how much of it is that".)

## Prereg evaluation (D-22: approved by the engineering manager 2026-12-06, before any measured run; docs/prereg.md is not edited)
`gcs.verdicts` reads only committed set summaries of `synthetic-v1-seed42`:
- **Utilisation.** Best policy = the N3.1 policy (gang, pack, spread, timeslice, quota-preempt) with the highest
  median utilisation over its 3 repeats. Pass iff its median minus the baseline median (0.653774) is at least
  0.10 (10 percentage points of the allocated share, D-9). The verdict names the policy, both medians, its
  `lost_gpu_h` and its repeat verdict, and whether the pass depends on lost work (it passes on utilisation but its
  `useful_utilisation` does not gain 10 points).
- **Gang.** Pass iff the `gang` median of `wait_p95_s_train` is at most 70% of the baseline median (5,542.604 s),
  i.e. at most 3,879.823 s. "Multi-GPU training jobs" = every `train` job: all 16 request at least 2 GPUs
  (8 x (2 pods x 1 GPU), 3 x (2 x 2), 3 x (2 x 4), 2 x (1 x 8)).
- **Inference.** Pass iff `inference_p95_ms` < 1000 in each of the 3 `quota-preempt` repeats (the stricter
  reading of "stays under"; the median is published too).
- **Repeatability.** Each set's 5% verdict is published on its own (N2.1 rule, D-15 labels).

## Results
Measured 2026-12-06: `results/comparisons/policies-synthetic-v1-seed42.json` (thresholds and the per-policy table),
set summaries in `results/summaries/`, README "Scheduling policies (N3.1)". Utilisation fail, gang fail, inference
pass, all on SYNTHETIC service times (D-18).
Same layout as N2.1 (D-7). New optional run fields: `shared` (time-slicing), `policy_components` (installed
versions, e.g. `volcano v1.16.1`), `latency_model` once approved. Every row keeps `simulated: true` and
`synthetic: true`; every policy summary and the verdict file add `service_times: "synthetic"` (D-18).

## Answers (engineering manager and owner, 2026-12-06, before the measured sets)
1. D-19 approved as proposed; `gcs.latency.APPROVED = True`. The down-time figure it needs is published beside the
   result.
2. D-21 approved. Timeslice runs with 12 dedicated GPUs plus 8 time-shared slots on 4 GPUs, said plainly in the
   summary and the verdict file; its partial-gang waste is published as a result of the policy.
3. The prereg reading approved: D-22.
4. The baseline's verdict change is published (re-derived: "fail (3 of 3 prereg metrics)"; it was "pass (2 of 3
   prereg metrics; inference p95 not evaluable, D-9)"). Since the verifier fixes it reads "fail (3 of 3 prereg
   metrics evaluated; inference p95 outside 5%: 154.88%)".
5. D-9's utilisation stays the headline; `useful_utilisation` is added and the verdict says if the pass depends on
   lost work.
6. MIG-style partitions cut by the owner, recorded as a limit (D-23).
7. KAI stays out.
8. The gang live check (all binds within one 100 ms schedule period) accepted; partial-gang GPU-hours stay published.
