# GPU Cluster Scheduler Tech Spec

Companion to the GPU Cluster Scheduler PRD. Repo: biplob819/gpu-cluster-scheduler. Package: `gcs`. Depends on `ibench` (pinned) for schemas and site components.

## 1. Architecture

```
traces (ibench inference requests, t2s training jobs, synthetic experiments)
        │
        ▼
replayer ──► Kubernetes API (kind/k3d cluster)            replayer ──► SLURM (containers)
               │  nodes advertise nvidia.com/gpu (SIMULATED: fake device plugin / KWOK)
               ▼
        scheduler under test: default | Kueue (quota, gang) | Volcano (gang, binpack) | time-slicing | KAI (optional)
               │
        job lifecycle events ──► collector ──► results/raw ──► results builder ──► site/
               │
        Prometheus ◄── simulated GPU metrics exporter (laptop) / DCGM exporter (real VM)
               ▼
            Grafana (dashboards as JSON in repo)
```

## 2. Repo layout
```
src/gcs/
  traces.py      # load ibench/t2s results into a job trace; synthetic generator (seeded)
  replay.py      # submit Jobs at trace times (speed-up factor); pod specs with GPU requests, priority, team
  collect.py     # watch pod/job events: submit, admit, start, finish, preempt; node GPU allocation
  metrics.py     # utilisation, wait time p50/p95 by job type, fairness per team, idle GPU-hours
  simgpu.py      # simulated GPU metrics exporter (Prometheus format), labelled simulated
  slurm.py       # sbatch submission + sacct parsing for the SLURM comparison
  site.py
cluster/
  kind.yaml | k3d.yaml
  fake-gpu/       # device plugin or KWOK node manifests
  kueue/, volcano/, timeslicing/, kai/   # one folder per policy (Helm values / manifests)
  monitoring/     # kube-prometheus-stack values, Grafana dashboards JSON
slurm/            # docker compose SLURM cluster
runbook/          # real-VM scripts: driver, CUDA, container toolkit, DCGM exporter
results/, site/, tests/
```

## 3. Data and schemas
- **jobs**: job_id, policy, team, kind (train|infer|exp), gpus_req, priority, submit_s, admit_s, start_s, end_s, preempted (n), node.
- **nodes**: policy, t_s, node, gpus_total, gpus_allocated (simulated or real flag).
- **summary**: policy, utilisation, wait_p50/p95 by kind, completion time, fairness index, preemptions, inference_p95_ms (from replayed ibench latencies plus queueing).
- Every row carries `simulated: true|false`.

## 4. CLI and Make targets
- `make cluster` (create kind/k3d + fake GPUs + monitoring), `make policy P=kueue-gang`, `make replay TRACE=v1 SPEEDUP=60`, `make slurm-replay`, `make report`, `make site`, `make clean-cluster`.
- `make runbook-check` runs on the real VM only.

## 5. Method
- One trace (v1) mixing: 2-GPU training jobs (from t2s), inference request bursts (from ibench, modelled as long-running services with latency SLOs), short experiments; fixed seed.
- Each policy: fresh cluster, same trace, same speed-up, 3 repeats.
- Inference latency under contention = measured ibench service time + queueing/preemption delay from the replay (stated as modelled).
- SLURM comparison on the training + experiment subset only.
- Real VM: one 1-GPU machine; hand-install driver/CUDA/toolkit; run one t2s job and one ibench service; capture DCGM metrics; compare with the simulator's prediction for the same two jobs.

## 6. Dashboard
- Live Grafana (local): GPU utilisation per node, queue depth, jobs per team, preemptions, inference latency.
- Static Pages: Overview, Policy comparison, Placement timeline per policy, Fairness, SLURM vs Kubernetes, Real-VM run, Runbook highlights.

## 7. Tests and CI
- Unit: trace generator determinism; metrics maths on hand-made event logs; fairness index.
- Integration (CI, no GPU): kind cluster in GitHub Actions with fake GPUs; replay a 20-job trace under default and gang policies; assert the gang policy never starts a 2-GPU job with 1 GPU.
- Manifest lint (kubeconform); site builds from fixtures; portfolio.yml shape test.

## 8. Milestones
- **M0 Scaffold + prereg.** *Accept:* prereg committed.
- **M1 Cluster + fake GPUs + monitoring** on the laptop. *Accept:* pods requesting nvidia.com/gpu schedule; Grafana shows simulated metrics.
- **M2 Replayer + collector + default policy baseline.** *Accept:* baseline summary committed.
- **M3 Policies** (gang, binpack/spread, time-slicing, quota + preemption; KAI optional). *Accept:* comparison table, prereg thresholds evaluated.
- **M4 SLURM comparison.** *Accept:* same subset run on both.
- **M5 Real-VM runbook** (≤ $10, logged). *Accept:* DCGM metrics captured; simulator vs real compared.
- **M6 Dashboard + README + GIF + diagrams.**

## 9. Risks
- Fake GPU plugins vary → pin versions; CI integration test guards behaviour.
- Laptop resources limit node count → KWOK for many lightweight simulated nodes.
- Real-VM provider quirks → runbook records every failure and fix (that is part of the deliverable).
