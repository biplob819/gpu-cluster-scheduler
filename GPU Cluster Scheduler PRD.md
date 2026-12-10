# GPU Cluster Scheduler PRD

Status: in build. Each capability is built node by node with Build Harness (see docs/graph/graph.md).

## Problem
Several teams share a small pool of GPUs. Some run large training jobs that need all their GPUs at once, some run inference that must answer quickly, and some run short experiments. Without good scheduling, GPUs sit idle while jobs wait, big jobs starve, or inference latency spikes. The platform owner has to pick policies (all-at-once start, tight packing, sharing one GPU, quotas, preemption) and show their effect on utilisation, wait time and fairness.

## Users
- **Platform owner / infra PM:** wants to choose scheduling policies with evidence.
- **Research and product teams:** want predictable wait times and fair access.

## Goals
1. **A cluster you can run on a laptop.** A local Kubernetes cluster (kind or k3d) with simulated GPU nodes (a fake GPU device plugin, or KWOK nodes advertising nvidia.com/gpu), labelled simulated everywhere.
2. **Real workloads, replayed.** Job traces from project 1 (inference requests) and project 2 (2-GPU training jobs), plus synthetic experiment jobs, replayed at a fixed speed-up.
3. **Compare policies.** At least four, each measured on the same trace:
   - default Kubernetes scheduling (baseline)
   - all-at-once start for multi-GPU jobs (gang scheduling, via Kueue or Volcano)
   - tight packing vs spreading
   - GPU sharing for small jobs (time-slicing)
   - team quotas with preemption for urgent inference.
   Optionally NVIDIA's open-source KAI Scheduler as a fifth.
4. **A small SLURM cluster** (in containers) running the same training jobs, with a short comparison of how SLURM and Kubernetes handle the same trace.
5. **Monitoring.** Prometheus and Grafana with GPU metrics (DCGM exporter on the real run; simulated metrics on the laptop cluster, labelled simulated).
6. **One real machine, set up by hand.** On a rented GPU VM: install the NVIDIA driver, CUDA, the container toolkit and the DCGM exporter yourself, run one training and one inference job, and write it all up as a runbook (commands, failures, fixes). It shows the hands-on Linux side of GPU infrastructure that a simulated cluster cannot: drivers, kernel and packages on a real machine.

## Success thresholds (written in docs/prereg.md before the first run)
- The best policy raises GPU utilisation by at least 10 points (prereg) over the baseline on the replayed trace.
- p95 wait time for multi-GPU training jobs falls by at least 30% (prereg) with gang scheduling.
- Inference p95 latency stays under 1000 ms (prereg) with preemption on.
- If a threshold fails, the page says so.

## Scope
**Build**
- Cluster setup scripts (kind or k3d, fake GPU plugin, Kueue / Volcano), all as code (Helm values or kustomize).
- A trace replayer and a metrics collector.
- Policy configs, one per experiment, versioned.
- The SLURM-in-containers setup.
- Grafana dashboards (exported JSON in the repo) and the static results dashboard.
- The real-VM runbook.

**Cut (say so on the page)**
- Real multi-node GPU hardware: one real GPU VM only; the cluster is simulated.
- Network fabric (InfiniBand, NVLink topology) beyond a written explanation.
- A production control plane or multi-tenant security.
- MIG-style partitions: they can't be meaningful on simulated GPUs, and time-slicing already covers GPU sharing (owner, 2026-12-06, D-23).

**Later**
- Topology-aware placement (NVLink / rack) in the simulator.
- Cost per team (chargeback) from the utilisation data.

## How it works
1. The cluster scripts stand up Kubernetes with N simulated GPU nodes.
2. The replayer submits jobs from the trace as Kubernetes Jobs (or SLURM jobs).
3. The scheduler under test places them; the collector records queue time, start time, GPUs used and finish time per job, plus node-level utilisation.
4. Prometheus scrapes metrics; Grafana shows them live.
5. The results builder turns each run into tables for the static dashboard.

Stack: kind or k3d, Kubernetes, a fake GPU device plugin or KWOK, Kueue / Volcano (optionally KAI Scheduler), SLURM in Docker, Prometheus, Grafana, DCGM exporter (real run), Python, Plotly.

## Dashboard
- **Live (local):** Grafana with GPU utilisation per node, queue depth, running jobs per team and inference latency.
- **Static (GitHub Pages):**
  - utilisation, wait time and fairness per policy on the same trace
  - a timeline view of job placement per policy
  - the SLURM vs Kubernetes comparison
  - the real-VM run: GPU metrics captured with the DCGM exporter.

## Evals
- Every policy runs on the identical trace with a fixed seed; results reproduce within 5% (prereg).
- Fairness measured per team (share of GPU-hours vs quota).
- The simulator is checked against the one real-VM run for the jobs that fit on it.

## Metrics on the page
GPU utilisation, p50/p95 wait time by job type, job completion time, fairness per team, preemptions, inference p95 latency, idle GPU-hours.

## Open source
Repo: biplob819/gpu-cluster-scheduler (Apache-2.0). `make cluster`, `make replay POLICY=...` and `make report` reproduce every result on a laptop with no GPU. The runbook is in docs/runbook-real-gpu.md.

## Compute
Laptop for the simulated cluster. Up to $10 for a few hours on one rented GPU VM for the hand-built setup and DCGM metrics.
