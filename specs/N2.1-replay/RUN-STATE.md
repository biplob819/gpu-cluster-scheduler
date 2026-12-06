# N2.1 run state

## History
- 2026-12-06: spec, criteria, tasks written from the Tech Spec (M2, section 3 schemas, section 7 tests);
  `node_start.py N2.1 --mark-building` GO (baseline 635cce5f4892).
- 2026-12-06: live probe on colima-gcs (kind v0.33.0, kindest/node v1.37.0) before design: `kubectl proxy` watch
  gives newline JSON; a Job create takes ~7 ms; container start ~0.1 s after bind; the pod reaches Succeeded
  ~2.4 s after its sleep ends (kubelet status lag). `kind load docker-image busybox` fails on the multi-arch
  index ("content digest not found"), so `make images` runs `crictl pull` on each node instead.
- 2026-12-06: failing tests first: tests/test_n21_{traces,metrics,replay,collect,kube,results}.py and
  tests_integration/test_n21_replay_live.py (ImportError before the code). Then `gcs.traces`, `gcs.metrics`,
  `gcs.kube`, `gcs.collect`, `gcs.replay`, Make targets. Two test expectations corrected against the formulas
  (a hand value of 1 that is 2; a 6-decimal rounding tolerance).
- 2026-12-06: live run found `partial_gang_jobs` = 0 for a gang whose second pod waited: its only pending event
  came before the sibling bound (later identical reasons are de-duplicated). Redefined (spec updated): a gang
  job counts when a member was bound before another member that had a pending event.
- 2026-12-06: N1.1 nit folded in: the GC-01 contract proof patches `gcs.cluster.time` with a fake clock.

- 2026-12-06: code committed (8f34bdd), then the baseline on that clean tree: `make replay CLUSTER=gcs`
  (default policy, `synthetic-v1-seed42`, speedup 30, 3 repeats), set `20261205T190829Z` (UTC):
  - `default-synthetic-v1-seed42-20261205T190829Z-r0`: 40/40 jobs, utilisation 0.654637, wait p95 4093.366 s,
    makespan 13644.194 s, wall 456 s
  - `...-r1`: 40/40, utilisation 0.644771, wait p95 4297.3 s, makespan 13846.62 s, wall 463 s
  - `...-r2`: 40/40, utilisation 0.653774, wait p95 4112.933 s, makespan 13661.001 s, wall 457 s
  - `make report`: all 3 runs re-derived from events.jsonl; prereg verdict on the planned repeats **pass (2 of 3
    prereg metrics; inference p95 not evaluable, D-9)** (spreads: utilisation 1.51%, wait_p95_s 4.96%,
    wait_p95_s_train 3.67%).
  - Cause of the spread (found by the verifier, confirmed with its diffruns tool): kube-scheduler picks a node
    at random among equally scored nodes. The pods' CPU and memory requests are tiny and the simulated GPUs are not part of
    default scoring, so nodes tie. 21 of 40 jobs ran on different nodes across r0-r2, and in r1 the training
    chain j024 -> j031 -> j026 waited about 204 s longer. Host load is not the cause (my earlier caveat said it
    might be; that was wrong).
  - The pass is fragile. A fourth run (verifier re-run, not part of the prereg set, not committed as a result)
    gave utilisation 0.6533, wait p95 4,077 s and train p95 5,496 s. With it, 2 of the 4 possible 3-repeat
    triples fail (p95 wait spreads 5.38% and 5.35%). The planned 3 repeats remain the prereg verdict; the
    context is in results/annotations.json and the summary.
- 2026-12-06: mutation checks (each break alone, cited proof run, file restored byte-for-byte, sha checked):
  - logical `test_metrics_on_a_hand_made_event_log`: 11/11 (wait to first bind, nearest-rank percentile,
    allocation from start, fragmentation inverted, blocked ignores largest block, makespan from first pod,
    partial gang over whole run, JCT from start, idle ignores allocation, partial-gang count without waiting,
    finished not ending a pod). The partial-gang-count break first passed; a jitter-only gang case was added.
  - contract `test_replay_submits_trace_jobs_at_compressed_times_and_collects_their_events`: 11/11 (gang not
    requested, duration not compressed, arrivals mis-compressed, GPUs per job not per pod, watch not stopped,
    return before pods end, pending reason dropped, scheduled before bind, trace time unscaled, done after one pod
    per gang, finished on Running). The last two first passed; the fake cluster now staggers gang members and the
    proof checks finished - started = duration.
  - safety `test_every_synthetic_trace_and_result_says_synthetic_and_simulated`: 9/9 code breaks (source/synthetic
    check, synthetic-implies-simulated, generator drops simulated, writer accepts unflagged runs, simulated and
    synthetic flags not enforced, events lose synthetic, jobs lose simulated, note drops SYNTHETIC), plus 2 data
    breaks (a `synthetic: false` row in a committed nodes.jsonl; `simulated: false` in the committed summary).
  - N1.1 nit: with patch_gpus patching nothing, the GC-01 contract proof fails in 0.04 s (it waited 90 s before).
  - Incident: another session wrote its own `mutate.py` into the shared scratchpad, and one of my runs started
    its script, which targets train-to-serve. I interrupted it during its first mutation; its try/finally
    restored `src/t2s/guards.py`, and `git diff` there shows that file unchanged from HEAD. My scripts now use
    unique names.

- 2026-12-06: verifier FAIL (the numbers reproduced; untested behaviour and an overstated verdict). Fixed, failing
  test first where the behaviour was new:
  1. Spread cause and the fragile pass stated in RUN-STATE, README and the summary (via results/annotations.json).
  2. Prereg fail path: set_summary tests where a metric spreads more than 5% (`fail`), with 2 repeats
     (`incomplete`), and with a metric None or NaN in a repeat (`fail`, named, no NaN in the JSON).
  3. Watch timestamps: a stubbed stream checks each event is stamped within 20 ms of the line being read, that
     bookmarks are skipped, and that a reconnect resumes from the last resourceVersion. cli_run's dirty-tree
     refusal, `--allow-dirty` and capacity check are tested with a stub KubeCluster. These pass on the correct
     code; their failing-first proof is the verifier's mutations, below.
  4. Verdict text "pass (2 of 3 prereg metrics; inference p95 not evaluable, D-9)" plus `verdict_status`; a test
     requires the text to name every metric not evaluated (D-11).
  5. D-8 overhead corrected to the measured ~49 trace s mean, 61 s p95, ~4% of the mean pod duration.
  6. D-7, README and spec say "follows ibench file conventions; not readable by ibench's load_manifest/build".
  7. Fairness computed: `fairness_jain_team` (Jain's index of per-team mean duration / JCT; D-11); baseline
     median 0.985. The committed runs were rebuilt with `python -m gcs.collect report --rederive`, which rewrote
     only summary.json (one new field each; events and run.json unchanged).
- 2026-12-06: mutation set round 2 (scratch script in my own subfolder, each break alone, restored byte-for-byte):
  logical 15/15 (my 11, two fairness breaks, the verifier's "wait from trace submit_s", which first got through
  and is now caught by a lagged-submit case, and its unweighted-utilisation break); contract 12/12 (my 11 plus
  the verifier's late submit stamp); safety 9/9; whole suite 15/15 on the verifier's other breaks (spread over
  mean, verdict always pass, watch stamps 0.5 s late, repeat keys drop wait_p95_s, CLI accepts a dirty tree,
  CLI skips the capacity check, run_set skips the idle check, generator unseeded, inference note dropped) and
  this round's (NaN not missing, verdict hides the unevaluated metric, verdict hides a missing metric,
  annotations unlabelled, rederive cannot repair, bookmarks become events).

## Integration run (recorded output)
`make test-integration CLUSTER=gcs` on colima-gcs, cluster from `make cluster` (now including `images`):
N1.1's 6 live tests passed in the same session (52.96 s, the N2.1 test failing on `partial_gang_jobs` before
the redefinition above); after the fix:

```
GCS_CLUSTER=gcs PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml -o addopts= tests_integration/test_n21_replay_live.py -rA -s
{
 "utilisation": 0.611151,
 "wait_p50_s": 153.689,
 "wait_p95_s": 361.504,
 "makespan_s": 620.072,
 "fragmentation_mean": 0.363171,
 "partial_gang_gpu_h": 0.251518,
 "start_overhead_p50_s": 3.685,
 "submit_lag_max_s": 0.306
}
j001-train gcs-worker3 wait 0.321 jct 198.778 partial 0.0
j002-train gcs-worker,gcs-worker2 wait 0.471 jct 241.064 partial 0.628
j003-exp gcs-worker3 wait 168.84 jct 288.935 partial 0.0
j004-infer gcs-worker3 wait 153.689 jct 304.173 partial 0.0
j005-train gcs-worker3 wait 409.67 jct 559.766 partial 904.836
PASSED tests_integration/test_n21_replay_live.py::test_replay_runs_a_trace_on_the_live_cluster
1 passed in 27.38s
```

## Open
- D-6..D-9 and D-11 are builder calls for engineering-manager review; D-10 records the engineering-manager's
  direction.
- Engineering-manager answers (2026-12-06): (a) the baseline needs no threshold of its own; the prereg
  thresholds compare policies against it, so no prereg edit is needed. (b) Hand-off to N3.1: the N3.1 builder
  defines the inference p95 latency model in N3.1's spec before any N3.1 run, grounded in inference-bench's
  measured latency-vs-concurrency, labelled simulated, and recorded as a decision. `make report` then adds it to
  these baseline runs from their events (D-9).
- The default policy's random tie-breaking makes p95 wait swing about 5% between repeats on this trace. Expect
  the same for N3.1 policies that leave node choice to kube-scheduler.

**Now:** verifier round-1 findings fixed; GC-02 left `building` for the verifier.

## Verification (2026-12-06)
- Verifier round 1 (1f838d8): FAIL. Every number reproduced independently. Findings: the spread cause was misstated and the pass is fragile; the prereg fail path was untested; the watch-timestamp and CLI guards were untested; the verdict overstated (inference p95 not evaluated); the D-8 overhead figure was wrong; the ibench-readability caveat was missing; the fairness index was missing.
- Builder fixes in 81be1cc.
- Verifier round 2 (81be1cc): PASS. Raw events and run.json byte-identical to 1f838d8; fairness index recomputed independently (0.985); new mutations caught.
- Note for N3.1: with 3 teams, Jain's index is insensitive (team slowdowns 0.69 to 0.94 still give 0.985); D-11's quota-based measure comes in N3.1.
- GC-02 flipped green.
- 2026-12-06 (N3.1, verdict changed): the engineering manager approved the inference latency model (D-19), and
  `make report --rederive` added it to the baseline set `default-synthetic-v1-seed42-20261205T190829Z` (D-9). Old
  verdict: "pass (2 of 3 prereg metrics; inference p95 not evaluable, D-9)". New verdict: "fail (3 of 3 prereg
  metrics)". Why: inference p95 per repeat 29,738 / 57,990 / 11,932 ms, a spread of 154.9% against the 5% rule. The
  events and every other number are unchanged; utilisation and both p95 waits stay within 5%.
- 2026-12-06 (N3.1 verifier, minor 5): the verdict text now names the metrics outside 5%. The baseline reads "fail
  (3 of 3 prereg metrics evaluated; inference p95 outside 5%: 154.88%)"; "fail (3 of 3 prereg metrics)" read as if all
  three failed. Wording only; no number or status changed.
