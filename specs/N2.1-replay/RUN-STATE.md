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
- D-6..D-9 are builder calls for engineering-manager review; D-10 records the engineering-manager's direction.
- Inference p95 latency has no model yet (D-9): the 3-repeat rule's third metric is "not evaluable" at N2.1.

**Now:** code built; baseline run next.
