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

Small-scale and hands-on by design: single node, one or two small GPUs, synthetic load. Anything simulated is labelled simulated.

Licence: Apache-2.0.
