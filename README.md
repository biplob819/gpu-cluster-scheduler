# GPU Cluster Scheduler

Compare GPU scheduling policies (gang, bin-packing, sharing, quotas with preemption) on a laptop Kubernetes cluster with simulated GPUs, replaying real inference and training traces, plus SLURM and a hand-built real GPU machine.

**Status:** in build. Built node by node with [Build Harness](https://github.com/biplob819/build-harness); progress is in [docs/graph/graph.md](docs/graph/graph.md). Results, the dashboard and the walkthrough appear here as each node ships. No numbers are published until they come from committed results.

- [PRD](GPU%20Cluster%20Scheduler%20PRD.md)
- [Tech Spec](GPU%20Cluster%20Scheduler%20Tech%20Spec.md)
- [Pre-registered thresholds](docs/prereg.md)
- Dashboard (once live): https://biplob819.github.io/gpu-cluster-scheduler/

Small-scale and hands-on by design: single node, one or two small GPUs, synthetic load. Anything simulated is labelled simulated.

Licence: Apache-2.0.
