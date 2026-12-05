# N2.1 acceptance criteria

- GC-02: A seeded synthetic trace generator writes the `gcs-trace-1` schema (same seed, same bytes) and every row
  of a synthetic trace says `synthetic: true` and `simulated: true`. `python -m gcs.replay run` submits each trace
  job to the kind cluster as a Job of `gang_size` pods requesting `gpus_per_pod` simulated GPUs, at
  `submit_s / speedup`; the collector records per-pod submit, created, pending (with the scheduler's reason),
  scheduled, started and finished events and the GPU allocation per node over time, and writes
  `results/raw/<run_id>/` in the ibench conventions (typed rows checked by `ibench.results.check_raw_row`,
  manifest, refusal to overwrite), with `simulated` and `synthetic` on every row. Queue wait p50/p95, job
  completion time, allocation share over time, utilisation, fragmentation and makespan follow the formulas in
  spec.md and are re-derived from the committed events by `python -m gcs.collect report`. The default-scheduler
  baseline on `synthetic-v1-seed42` (3 repeats) is committed with the prereg 5% verdict, published pass or fail,
  and logged in docs/compute-log.md. ibench is pinned by git tag v0.2.0. The live replay tests run with
  `make test-integration` and their output is recorded in RUN-STATE.md.
