# N3.1 run state

## History
- 2026-12-06: owner decision D-18 (start now on synthetic service times). Spec, criteria, tasks written from the
  Tech Spec (M3), the PRD and D-6..D-17.

- 2026-12-06: `node_start.py N3.1 --mark-building` GO (baseline 31c97aaef0b7). D-19..D-21 written as builder
  proposals (D-19 and D-21 pending engineering-manager approval).
- 2026-12-06: live probes on colima-gcs (kind v0.33.0, kindest/node v1.37.0) before the code:
  - Kueue v0.20.9 (release `manifests.yaml`, API `kueue.x-k8s.io/v1beta2`): a 2 x 4 research-b job borrowing
    quota was preempted for a product inference job (`Evicted: Preempted`, `Preempted: InCohortReclamation`); its
    pods were DELETED while Running, with no DisruptionTarget condition; after the inference job ended the Workload
    was admitted again and two new pods ran. So the collector watches Workloads for job-level events, and a
    deleted pod counts as lost work.
  - Volcano v1.16.1 (`installer/volcano-development.yaml`) on Kubernetes 1.37 (outside its compatibility table,
    which stops at 1.36): with an 8-GPU job on gcs-worker3 and a 1-GPU job on gcs-worker2, a 2 x 4 PodGroup
    (minMember 2) stayed fully unbound until the 1-GPU job ended, then both members bound in the same tick (about
    40 ms after the pod ended). The vendor's schedule period is 1 s and its images are pulled `Always`.
  - kindest/node v1.37.0 preloads `registry.k8s.io/kube-scheduler:v1.37.0` on every node (crictl), used by the
    second scheduler with `imagePullPolicy: Never`.
- 2026-12-06: failing tests first: tests/test_n31_{metrics,latency,policies,replay,verdicts}.py (ImportError or
  9 of 10 metrics tests failing before the code; the 10th is a reduction guard that passes on N2.1 code by design).
  Then `gcs.policies`, `gcs.latency`, `gcs.verdicts`, replayer, collector, kube client and metrics changes,
  `cluster/policies/`, Make targets `policy` and `test-integration-policy`.
- 2026-12-06: `python -m gcs.collect report --rederive` on the committed N2.1 and N4.1 runs: only summary.json
  changed in each run (8 new fields: evictions 0, lost_gpu_h 0, inference fields null), set summaries gained
  `lost_gpu_h` and `inference_p95_ms` medians (null); every existing value, every jobs/nodes/events file and both
  comparison files are byte-identical (checked against HEAD by a scratch script).

- 2026-12-06: SMOKE replays (slice 20:32 of synthetic-v1-seed42, 12 jobs, x30, one repeat each, written to pytest
  temp folders, never to results/; labelled SMOKE in run_id and note; NOT measured results):
  - gang (fresh cluster): 12/12 jobs, utilisation 0.578, wait p95 3148 s. The live test FAILED its first check,
    `partial_gang_gpu_h == 0`: the value was 7.2e-05 GPU-h, because the two members of each gang bind 35-78 ms
    of trace time apart (1-3 ms wall), in the same Volcano session; each bind is its own API call and the watch stamps
    receipt. Zero is physically unreachable, so the check was wrong, not the gang. Restated as the invariant: every
    gang's binds lie within one schedule period (100 ms wall = 3 trace s), and partial waste is bounded by that.
    The N2.1 baseline breaks it in 7 of 14 gangs in each repeat (spreads up to 3,458 trace s, 3.8-4.7 partial
    GPU-h), so the check still separates gang from default.
  - pack (fresh cluster): PASS; utilisation 0.690, wait p95 1926 s, fragmentation 0.280, partial gang 0.141 GPU-h.
  - spread (same cluster, after the scheduler restart): PASS; utilisation 0.521, wait p95 3779 s, fragmentation
    0.539, partial gang 2.032 GPU-h.

  - timeslice (fresh cluster): FAILED before any job, HTTP 422 creating the namespace: the smoke run_id
    `smoke-timeslice-slice20-32-synthetic-v1-seed42-<stamp>-r0` is 66 characters and is the `gcs.run-id` label
    value (at most 63). Measured run_ids are at most 53. Fix (tests first): the slice trace id is `slice<a>-<b>`
    (parent in its params), and `run_set` refuses a run_id over 63 before touching the cluster.
  - quota-preempt (fresh cluster): install FAILED: the Kueue Deployment reported ready while its webhook still
    refused connections, so the queue apply failed. Fix (tests first): install dry-runs the queues until the webhook
    answers (at most 180 s), retrying only connection-type errors.
  - re-runs, each on a fresh cluster, all PASS:
    - gang: utilisation 0.577, wait p95 3144 s, gang bind spreads <= 0.1 trace s, partial 9.1e-05 GPU-h (first run:
      0.578 / 3148 s).
    - timeslice: utilisation 0.595, wait p95 2848 s; the 1-GPU experiments ran on gcs-worker2's slices. With 4 GPUs
      in the shared pool, only 12 are dedicated: the 2 x 4 gang j024 bound one pod on gcs-worker and waited 1813 s
      for the second (partial 2.01 GPU-h). A consequence of D-21 to report, not a bug.
    - quota-preempt: utilisation 0.696, wait p95 2109 s, 4 evictions (product's two borrowing experiments, reclaimed
      twice by research-a, `Preempted: InCohortReclamation`), lost 0.344 GPU-h, every job admitted through Kueue;
      inference admitted < 1 trace s after submit, never a victim. The first admission after the controller restart
      took 39 trace s (1.3 s wall).
  - image digests recorded in D-20. Cluster deleted, `colima stop -p gcs` (default profile untouched).

- 2026-12-06: mutation testing (scratch script, my subfolder only; each mutation applied alone and restored by
  sha256): 58 mutations over every guard and formula; first pass 55 caught, 3 survived (job end over all pods,
  inference p95 left out of the repeat rule once approved, plain rounding of quotas). Three tests added; all 58 now
  caught. One mutation (the smoke results/ refusal disabled) let its test write a smoke run into the repo's
  results/; the 7 stray files were deleted, `report --rederive` restored the manifest, and the test now uses a
  stand-in root so a broken guard can only write into tmp.
- 2026-12-06: the policy live test moved to `tests_integration_policies/` (own Make target), so
  `make test-integration` is unchanged. Contract proof `tests/test_n31_results.py` skips visibly until the measured
  sets are committed. Suite: 357 passed, 2 skipped (N5.1 paid-run proof, and the N3.1 contract proof). ruff clean.
  `node_converge.py N3.1`: PASS (proofs and proofs-run SKIP while the row is building).

- 2026-12-06: engineering manager's review: approved with additions (answers in spec.md). D-19 approved
  (`APPROVED = True`), D-21 approved, D-22 (prereg reading), D-23 (owner: MIG-style partitions cut, PRD goal 3 and
  README limits edited). Added, tests first: `useful_utilisation` beside D-9's utilisation; the utilisation verdict
  says whether the pass depends on lost work; a per-policy table in the verdict file (setup, partial-gang GPU-h, lost
  GPU-h); the timeslice setup ("12 dedicated GPUs plus 8 time-shared slots on 4 GPUs") in its run record and set
  summary; the down-time share beside the inference verdict; traces without inference jobs say so in their note.
- 2026-12-06: `report --rederive` with D-19 on. The baseline's verdict changed from "pass (2 of 3 prereg metrics;
  inference p95 not evaluable, D-9)" to "fail (3 of 3 prereg metrics)" (inference p95 29,738 / 57,990 / 11,932 ms,
  spread 154.9%); README and specs/N2.1-replay/RUN-STATE.md carry dated notes. N4.1 sets: verdicts unchanged
  (no inference jobs), comparison files byte-identical; only new fields and the inference note changed. The N2.1 and
  N4.1 assertions that pinned the old wording now derive the verdict from the data. GC-02 proofs: 3 passed.
- 2026-12-06: mutation testing round 2: 64 mutations (the new code included), 63 caught; the survivor (an incomplete
  set counted) was caught earlier only because of the stray results files, so a direct test was added: 64 of 64.
  (Correction, 2026-12-06: that count was wrong. The verifier found a mutation I had not tried, dropping only
  `inqueue` from the Volcano queue refusal, which survived the full suite; mutation 46 dropped three keys at once and
  was caught by the `running` case. `inqueue` and `unknown` now have their own cases, see the verifier fixes below.)

- 2026-12-06: commits. The engineering manager accepted one results commit per set after the code commit 659f545:
  the replayer refuses a dirty tree (D-8) and each set adds results, as in N4.1. Code 659f545; sets gang d6b17e2,
  pack 1328968, spread 4d903b4, timeslice 8c8f8d5, quota-preempt fc661c4 (src identical throughout); then a records
  commit. Nothing pushed.
- 2026-12-06: measured sets (synthetic-v1-seed42, x30, 3 repeats each, a fresh cluster per policy, 13:31-15:52 UTC;
  every run labelled valid, submit lag <= 0.435 trace s, the largest in quota-preempt r1; first written here as
  <= 0.33, corrected 2026-12-06). Medians (utilisation / useful / training p95 wait s /
  partial-gang GPU-h / lost GPU-h / inference p95 ms / 5% rule):
  - default (baseline): 0.654 / 0.654 / 5,543 / 4.72 / 0 / 29,738 / fail
  - gang: 0.684 / 0.684 / 5,510 / 0.0002 / 0 / 548.1 / pass
  - pack: 0.656 / 0.656 / 5,493 / 4.37 / 0 / 83,924 / fail (utilisation 0.636-0.708 across repeats)
  - spread: 0.637 / 0.637 / 5,842 / 4.01 / 0 / 16,075 / fail (inference p95 spread)
  - timeslice: 0.608 / 0.608 / 7,953 / 5.69 / 0 / 237,594 / pass (12 dedicated GPUs plus 8 time-shared slots)
  - quota-preempt: 0.699 / 0.635 / 6,538 / 0.35 / 4.01 / 548.1 / fail (10, 8, 6 evictions); partial-gang GPU-h
    corrected to 0.81 on 2026-12-06 (re-review, below)
  Prereg (D-22): utilisation FAIL (best quota-preempt +4.54 points; useful -1.85); gang FAIL (0.59% fall, needs 30%);
  inference PASS (548.1 ms in each quota-preempt repeat, services down 0.3-0.7%). No set was re-run.
- 2026-12-06: the first `make report` after the sets raised KeyError while printing (it assumed every comparison
  file was SLURM-vs-kube); files were already written and unchanged. Fixed test-first (`describe_comparison`).
  README section "Scheduling policies (N3.1)", every table row and verdict checked against the verdict file
  (tests/test_n31_results.py). Compute log: 5 rows. Cluster deleted, `colima stop -p gcs`.

- 2026-12-06: verifier FAIL (2 blocking, 10 minor; no wrong number or verdict). Fixed test-first, re-derived from
  the committed events (no cluster run):
  - B1: down time split per run into `inference_down_frac_before_bind` (fewer than gang_size pods bound when the
    request arrived) and `inference_down_frac_bind_to_start` (bound, not all started); they add up to
    `inference_down_frac` (tested on every committed run). In set medians, beside the inference verdict (per
    repeat), in the verdict file (per-column medians and `down_split_median_repeat`, whose parts add up), and in the
    README ("parts from the median repeat"). Baseline per repeat 0.057257 = 0.055561 + 0.001696, 0.0602 = 0.058454 +
    0.001746, 0.053317 = 0.051571 + 0.001746; quota-preempt 0.007282 = 0.005486 + 0.001796, 0.005985 = 0.00419 +
    0.001796, 0.002893 = 0.000948 + 0.001945. Bind to start is 0.16-0.20% of requests in every policy run (re-review: first written 0.16-0.19%; gang r1 is 0.1995%); the
    baseline's 5.3-6.0% down time is waiting for placement.
  - B2: `inqueue` and `unknown` cases in the leftover-state test; both single-key mutations now caught.
  - Minor 3, published change: `bind_s` is now the first full placement as the spec defines it (gang_size pods
    placed at once; a pod that ended without finishing stops counting). The verifier reported that this changes no
    committed number; it missed one job, which I found on re-deriving: quota-preempt r1 (set 20261206T152705Z)
    j013-train, whose first pod bound at 1981.619 and was deleted at 2424.945 before its partner bound. bind_s and
    wait_s +0.146 s (bind 3338.976 -> 3339.122), partial_gang_gpu_s 1773.304 -> 1773.888, and r1 partial_gang_gpu_h
    0.895594 -> 0.895757. The engineering manager approved publishing it as a correction to the stated definition.
    No median, percentile or verdict moved; every other field of every committed file was checked against the
    previous commit. A test pins this case and checks that no other committed job changes.
  - Minor 2: an all-null quota-preempt p95 fails when the model was applied (`latency_model` set) and is not
    evaluable only when it was not. Minor 5: verdict text names the metrics outside 5%, e.g. the baseline "fail (3
    of 3 prereg metrics evaluated; inference p95 outside 5%: 154.88%)" (N2.1 and N4.1 notes updated). Minor 6: N4.1
    test pins the literal verdict. Minor 7: the verdict note says D-22 approved the reading. Minor 8: worst job p95
    in set medians, the verdict file (per repeat beside the inference verdict) and the README table. Minors 4, 9, 10:
    README inference bullet (gang also 548.1 ms in all 3 repeats, spread in 1 of 3), the Volcano placement caveat
    (gang 15/22, 21/28, 9/16 binds on the most-allocated node against default 7/16, 7/18, 8/15, counting only binds
    where the fitting nodes differed in share; the verifier's tie-counting gave 22/30, 15/32, 11/21) and a test that
    committed gang runs bind each gang within one schedule period (largest 0.069, 0.172, 0.07 trace s) while every
    baseline run breaks it (7 of 14 gangs). Minor 1: the submit-lag line above.
  - Mutation round 3: 8 new mutations (inqueue, unknown, old bind rule, finished pods stop counting, all-null p95,
    split parts swapped, failing metric not named, first repeat as median): 8 caught.

- 2026-12-06: re-review FAIL (3 blocking, 8 minor; the first-review fixes hold, every recomputed number right).
  Fixed test-first, re-derived from the committed events (no cluster run). Published corrections, decided by the
  engineering manager as corrections to the stated definitions (no threshold uses them; no verdict moved):
  - Partial-gang GPU time now covers the job's whole life ("GPUs held by members while another member waited", N2.1
    spec); it stopped at the first full placement, missing a gang partly placed again after re-admission. Every value
    that moved (all quota-preempt; default, gang, pack, spread, timeslice and the N2.1/N4.1 runs are unchanged at
    full precision, tested):
    - r0: j013-train 251.088 -> 1683.64 GPU-s, j017-train 0.368 -> 3.35, j032-train 0.13 -> 0.391; run
      partial_gang_gpu_h 0.071461 -> 0.470293.
    - r1: j013-train 1773.888 -> 3458.744 (adds 7189.354-7610.494, x22vc holding 4 GPUs while std8v waited, and
      0.296 GPU-s after the second eviction), j017-train 0.47 -> 1.996, j032-train 0.099 -> 0.297; run 0.895757 ->
      1.364251.
    - r2: j013-train 0.56 -> 1684.784; run 0.34669 -> 0.81453.
    - Set median 0.34669 -> 0.81453 (summary, verdict-file table, README table 0.35 -> 0.81).
  - `start_s` uses the strict rule too (first full start): j013-train r1 3343.284 -> 3343.294. Nothing else moves.
  - Spec: the strict-rule paragraph said both rules give the same values on the committed events; false, it moves
    j013-train r1 only (named test). The partial-gang definition for jobs that run more than once is added.
  - README: down time is mostly waiting for placement for the baseline, gang, pack, spread and timeslice; for
    quota-preempt the before-bind part is compressed control-plane delay (inference bound 0.87-2.33 trace s after
    submit; five waited 29.9-32.7 trace s for admission after Kueue evicted a workload, though the victims' pods
    were gone within 1.8 trace s, so the reviewer's "victims terminating" did not hold). D-19 and the spec no longer
    say the split shows the compression bias's size. Placement caveat: two readings with their rules, both
    recomputed by tests; the first reviewer's counts removed. A line points to these corrections.
  - Tests: tie order (an end applies before a bind at the same instant), submit lag (largest 0.435, quota-preempt
    r1, every run valid), the bind-to-start range above, pack/spread placement (pack chose the most-allocated
    feasible node in 17/17, 15/15, 14/14 binds with a choice, spread the least in 19/19, 20/20, 17/17, scored as
    the kube-scheduler scores, share after adding the pod).
  - GC-03 proofs: the harness takes one test per dimension. Logical is now the unit test of the strict bind, strict
    start, tie order and whole-life partial gang; the contract proof also checks policy behaviour on the committed
    events (gang within one schedule period and the baseline not; pack and spread placement).
  - Lessons L-13 to L-16 in docs/lessons.md.
  - Mutation round 4: 4 mutations of the new metric code (ends before binds at a tie, old start rule, partial gang
    stopping at the first full placement, finished members not counting in partial gang): 4 caught. Single-key
    mutations for every key of both refusal sets (Volcano running, pending, inqueue, unknown; Kueue
    admittedWorkloads, reservingWorkloads, pendingWorkloads): 7 of 7 caught (L-14). No total over all rounds is
    claimed: earlier rounds were not re-run against this code.

- 2026-12-06: third review PASS, no blocking findings; every number reproduced from the events. The reviewer
  agreed that the five long quota-preempt admission waits are about 1.0 wall s from eviction to admission (1.045,
  1.052, 0.981, 1.042, 1.059). Minors fixed test-first, docs and tests only, no published number moved:
  - README leads with the evidence for the long waits (eviction +0.48 to +0.90 trace s after submit, victims' pods
    gone by +1.10 to +1.75, j029 r0's victim had no running pod, admission +29.92 to +32.68, 0.98-1.06 wall s from
    eviction to admission), each figure pinned by a test; "the split cannot separate those delays" removed.
  - Contract proof: `policy_behaviour_problems` also checks that timeslice ran exactly the 1-GPU single-pod
    experiments (9 per run) on gcs-worker2's shared slots, and that quota-preempt evicted work (10, 8, 6 times) but
    never an inference job.
  - L-16: the spec states re-run behaviour for every per-job field, and a test checks both the spec and the values.
    The L-16 text now says 1684.856 GPU-s (the re-admission interval plus a 0.296 GPU-s teardown sliver).
  - README and spec: the whole-life partial gang counts eviction-teardown slivers (13, 0.008-0.161 trace s, 3.091
    GPU-s in all, negligible). Spec: the 3 dp rounding limit in `partial_gang_gpu_h` (6th decimal, default-trainexp
    r0 and timeslice r0), noted and not changed.
- 2026-12-06: GC-03 flipped green after the verifier PASS (as e901fa3 for GC-04); proofs and proofs-run run.

**Now:** GC-03 green. N3.1 done; nothing pushed.
