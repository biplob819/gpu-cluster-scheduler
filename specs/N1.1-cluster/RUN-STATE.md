# N1.1 run state

## History
- 2026-12-05: spec written; `node_start.py N1.1 --mark-building` GO (baseline dd47eb4db2ce).
- 2026-12-05: failing tests first (tests/test_n11_*.py, tests_integration/test_n11_live_cluster.py; ImportError before the code), then `gcs.cluster`, `gcs.simgpu`, `cluster/` manifests, Makefile. Unit suite: 34 passed (W0.1 tests included).
- 2026-12-05: live run on Docker context colima-gcs (kind v0.33.0, kindest/node v1.37.0, kubectl 1.37.3). Found and fixed on the real stack: a Prometheus target label `simulated` clashed with the exporter's sample label and renamed it to `exported_simulated`; the label was dropped and both the unit and integration tests now check for it. Integration namespaces now wait for deletion so leftover pods from one test cannot hold GPUs in the next.
- 2026-12-05: mutation checks (scratch script, each break applied alone, cited proof run, file restored):
  - logical `test_gpus_are_assigned_from_the_pods_bound_to_each_node` failed for each of: finished pods keep GPUs; a pod takes one GPU only; pods counted on the wrong node; util ignores the holder's annotation; assignment order reversed.
  - contract `test_nodes_advertise_the_simulated_gpu_mix` failed for each of: 8-GPU node advertises 4; patch writes allocatable instead of capacity; no `--subresource=status`; model label dropped; kind workers out of order.
  - safety `test_every_simulated_output_says_simulated` failed for each of: real (unlabelled) GPU nodes reported; `simulated="true"` dropped; HELP text loses SIMULATED; metric name loses the `gcs_simulated_` prefix.
  - All three pass again after restore.
  - Live mutation: worker3 capacity patched to 4 by hand: `test_workers_advertise_simulated_gpus` (assert '4' == '8') and `test_gpu_pods_schedule_only_where_capacity_exists` (8-GPU pod never binds) failed; `make gpus` restored it.
  - Without a cluster the integration tests fail (1 failed in 0.12s), they do not skip.
- 2026-12-05: kubelet restart on gcs-worker: nvidia.com/gpu capacity and allocatable stayed 4/4 (D-2).
- 2026-12-05: cluster deleted (`make clean-cluster`); `kind get clusters` → none.

## Integration run (recorded output)

Fresh `make cluster` (exit 0, 158 s): docker daemon colima-gcs; `SIMULATED GPUs advertised: gcs-worker=4xsimulated-L4, gcs-worker2=4xsimulated-L4, gcs-worker3=8xsimulated-A100-SXM4-80GB`; simgpu-exporter, prometheus and grafana rolled out.

`make test-integration` (final run, after the Prometheus label fix):

```
pending as expected: five, sixteen; reason: 0/4 nodes are available: 1 node(s) had untolerated taint(s), 3 Insufficient nvidia.com/gpu. preemption: 0/4 nodes are available: 4 Preemption is not helpful for scheduling.
placements: eight->gcs-worker3 (then deleted), four-a/four-b->['gcs-worker', 'gcs-worker2'], five->gcs-worker3, sixteen pending
gcs_simulated_dcgm_fi_dev_gpu_util{simulated="true",Hostname="gcs-worker3",gpu="0",UUID="SIM-gcs-worker3-0",modelName="simulated-A100-SXM4-80GB",namespace="gcs-it-…",pod="holder"} 77
gcs_simulated_dcgm_fi_dev_gpu_util{simulated="true",Hostname="gcs-worker3",gpu="1",UUID="SIM-gcs-worker3-1",modelName="simulated-A100-SXM4-80GB",namespace="gcs-it-…",pod="holder"} 77
prometheus: 16 simulated GPU series, exporter target up
grafana 12.1.0: dashboard 'Simulated GPUs (laptop cluster, not measured)', 8 panels
PASSED tests_integration/test_n11_live_cluster.py::test_workers_advertise_simulated_gpus
PASSED tests_integration/test_n11_live_cluster.py::test_gpu_pods_schedule_only_where_capacity_exists
PASSED tests_integration/test_n11_live_cluster.py::test_exporter_metrics_follow_which_pods_hold_which_gpus
PASSED tests_integration/test_n11_live_cluster.py::test_prometheus_scrapes_the_simulated_exporter
PASSED tests_integration/test_n11_live_cluster.py::test_grafana_serves_the_simulated_dashboard
5 passed in 18.75s
```

## Open
- D-2..D-5 are builder calls for engineering-manager review.
- CI kind job deferred to N2.1/N3.1 (D-4).

**Now:** built; GC-01 left `building` for the verifier.
