# N4.1: SLURM comparison

## Problem
The PRD promises "a small SLURM cluster (in containers) running the same training jobs, with a short comparison of
how SLURM and Kubernetes handle the same trace". The Tech Spec narrows it: "SLURM comparison on the training +
experiment subset only", accepted when the "same subset [is] run on both" (M4). The comparison is only worth
reading if both sides see the same jobs, the same arrival times, the same time compression, the same simulated
GPU mix, and their metrics come from the same formulas (N2.1 spec, "Metrics"; D-9, D-11).

## Scope
Delivers:
- `slurm/`: a SLURM 24.11.5 cluster in containers on the colima-gcs Docker daemon: `slurmctld` plus three `slurmd`
  nodes `c1`, `c2`, `c3` with 4, 4 and 8 SIMULATED GPUs (gres.conf over placeholder device nodes
  `/dev/simgpu<i>`; no GPU exists), munge for auth. Image built from `slurm/Dockerfile` (Debian trixie-slim pinned
  by digest, SLURM and munge pinned by package version). `slurm/etc/slurm.conf`, `gres.conf` and `cgroup.conf`
  are generated from `gcs.cluster.GPU_MIX` by `python -m gcs.slurm conf` (a test fails on drift). D-12.
- `traces/trainexp-synthetic-v1-seed42`: the train + exp jobs of `synthetic-v1-seed42`, unchanged (same job ids,
  arrival times, shapes, durations), written by `python -m gcs.traces subset`. Still SYNTHETIC and SIMULATED.
- `gcs.slurm`: the converter (trace job -> sbatch arguments), the run (`python -m gcs.slurm run`), and the
  conversion of the agent's observations into the N2.1 event rows. `gcs.slurm_agent` (standard library only) runs
  inside the controller container: it submits each job at `submit_s / speedup` and polls `squeue`. D-13.
- Results in the N2.1 layout (`results/raw/<run_id>/`), checked by the same writer, re-derived by the same
  `make report`, every row tagged `scheduler: slurm`, `simulated: true`, `synthetic: true`.
- `gcs.compare` and `results/comparisons/slurm-vs-kube-trainexp-synthetic-v1-seed42-set<n>.json` (one per pair of
  sets, D-15): SLURM backfill against
  the default kube-scheduler on the same subset, 3 repeats each, with the N2.1 baseline restricted to the same
  jobs as context. D-14.

Does not deliver: slurmdbd/sacct (D-12: no metric needs it; the jobcomp file is the scheduler's own record and is
kept beside the events as a cross-check), SLURM preemption or fairshare, inference jobs on SLURM (Tech Spec), a
SLURM threshold (the prereg has none; the comparison is descriptive).

## Converter (one trace job -> one sbatch job)
| trace field | sbatch |
| --- | --- |
| job_id | `--job-name=<job_id>` |
| gang_size, gpus_per_pod | `--ntasks=<gang_size> --gpus-per-task=<gpus_per_pod> --cpus-per-task=1` (a GRES request under select/cons_tres; tasks may share a node, as pods may) |
| queue | `--partition=<queue>`; partitions `training`, `experiments`, `inference` span all three nodes |
| priority | the partition's `PriorityJobFactor` (100, 10, 1000 from SYNTHETIC_V1); a job whose priority differs from its partition's factor is refused, never silently changed |
| duration_s | the batch script sleeps `duration_s / speedup` s; `--time` = ceil((duration_s / speedup + 15) / 60) minutes (SLURM limits are whole minutes) |
| submit_s | submitted at `submit_s / speedup` real seconds after the run starts |

The batch script writes the node's `/proc/uptime` to `/shared/ev/<slurm id>.start` before the sleep and `.end`
after it. Everything runs as root inside the lab containers.

## Scheduler settings
`sched/backfill` with `bf_interval=1` (the minimum, 1 real s = 30 trace s at speedup 30), `bf_resolution=1`,
`bf_continue`; `select/cons_tres` with `CR_CPU` (16 CPUs configured per node, so CPUs never bind before GPUs);
`priority/multifactor` with only `PriorityWeightPartition`; no preemption, no fairshare, no accounting database.

## Events (same schema as N2.1)
The agent stamps every observation on `CLOCK_BOOTTIME` (the clock behind `/proc/uptime`, shared by every
container on the VM) relative to its start; `t_s = t_real_s * speedup`, as in N2.1. A SLURM job of gang_size n is
recorded as n virtual pods `<job_id>-<i>` of `gpus_per_pod` GPUs each, laid out on the nodes `scontrol show job -d`
reports (per-node GPU count / gpus_per_pod pods per node).
- `submit`: just before `sbatch` (replayer clock, as in N2.1).
- `created` (each pod): when `sbatch` returns.
- `pending` (each pod): each new `squeue` reason while PENDING (Resources, Priority).
- `scheduled` (each pod, its node): first poll that shows RUNNING. SLURM allocates the whole job at once.
- `started` (each pod): the batch script's start stamp.
- `finished` (each pod): first poll that shows COMPLETED (the job has left COMPLETING, so its GPUs are free);
  `failed` for any other terminal state, with the state as detail.
Metrics: `gcs.metrics.derive` unchanged. Partial-gang waste is 0 by construction (all-or-nothing allocation).

## Comparison
- Apples to apples means the same jobs under the same load. The N2.1 baseline ran the full trace, so its train and
  exp jobs shared the 16 GPUs with 11 inference jobs. Restricting its events to the subset keeps that extra load in
  the waits and JCTs and drops it from utilisation, so it is not comparable. The kube side of the comparison is
  therefore a fresh `make replay` of the default policy on the subset trace (3 repeats, same speedup). The
  restricted N2.1 numbers are reported beside it as context, labelled.
- Metrics: queue wait p50/p95 (all and train), JCT p50/p95, utilisation, fragmentation_mean, frag_blocked_s,
  makespan, fairness_jain_team, partial_gang_gpu_h, start overhead. Each side: per-repeat values and median;
  the difference is (slurm - kube) / kube on the medians.
- Repeatability: the prereg 5% rule on utilisation, wait_p95_s and wait_p95_s_train for each side. Inference p95
  is not evaluable: the subset has no inference jobs.
- Verdict: descriptive. docs/prereg.md sets no SLURM threshold, and none is invented here.
