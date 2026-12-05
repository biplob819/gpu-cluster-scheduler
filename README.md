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

Prereg repeatability verdict on the three planned repeats:
**pass (2 of 3 prereg metrics; inference p95 not evaluable, D-9)**. Spreads ((max - min) / median): utilisation 1.5%, p95 wait 4.96%, training p95 wait 3.7%.
Inference p95 latency cannot be checked until its model is defined in N3.1 (docs/decisions.md D-9).

The pass is fragile. The repeats differ because kube-scheduler picks a node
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

Small-scale and hands-on by design: single node, one or two small GPUs, synthetic load. Anything simulated is labelled simulated.

Licence: Apache-2.0.
