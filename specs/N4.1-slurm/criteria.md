# N4.1 acceptance criteria

- GC-04: `make slurm-up` starts a SLURM 24.11.5 cluster in containers (slurmctld, munge, three slurmd nodes with
  4, 4 and 8 SIMULATED GPUs from gres.conf over placeholder devices), from an image pinned by base digest and
  package versions, with its configuration generated from `gcs.cluster.GPU_MIX`. `python -m gcs.slurm run`
  converts every job of the train + exp subset of `synthetic-v1-seed42` to an sbatch job (GPUs per task, gang as
  tasks, partition per queue carrying the trace priority, duration, time limit), submits it at `submit_s / speedup`
  (speedup 30), records submit, created, pending, scheduled, started and finished events per virtual pod, and
  writes `results/raw/<run_id>/` through the N2.1 writer with `scheduler: slurm`, `simulated: true` and
  `synthetic: true` on every row; the N2.1 formulas give the metrics and `make report` re-derives them. Three SLURM
  repeats and three default kube-scheduler repeats on the same subset trace are committed with their prereg 5%
  verdicts, and `results/comparisons/` holds the SLURM vs Kubernetes comparison (wait p50/p95, JCT, utilisation,
  fragmentation, makespan, fairness) with the N2.1 baseline restricted to the same jobs as labelled context and a
  descriptive verdict (no SLURM threshold in the prereg). Runs are logged in docs/compute-log.md. The live tests run
  with `make test-integration-slurm` and their output is recorded in RUN-STATE.md.
