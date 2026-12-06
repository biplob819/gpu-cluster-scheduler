# N3.1 acceptance criteria

- GC-03: `gcs.policies` defines the gang (Volcano v1.16.1 PodGroups), pack and spread (a second kube-scheduler with
  GPU-only `MostAllocated` / `LeastAllocated` profiles), timeslice (one node's SIMULATED GPUs advertised as
  time-sliced replicas for 1-GPU experiments) and quota-preempt (Kueue v0.20.9 team ClusterQueues, priorities and
  preemption) policies; every vendor manifest is a released file pinned by version and sha256, and `make policy`
  installs it on a fresh kind cluster. `python -m gcs.replay run --policy <p>` submits each trace job as the
  objects its policy needs, refuses to start a repeat while any policy state from an earlier repeat remains, and
  restarts the policy's controllers between repeats. The collector records Kueue admissions and evictions and
  re-run pods; the metric extensions reduce to the N2.1 formulas (the committed N2.1 and N4.1 results re-derive
  unchanged). The inference latency model is fixed in D-19 before any measured run and is approved by the
  engineering manager before it is switched on. Each policy's 3 repeats on `synthetic-v1-seed42` are committed
  with their prereg 5% verdicts and labelled synthetic service times (D-18), and `results/comparisons/` holds the
  prereg thresholds (best-policy utilisation, gang training p95 wait, inference p95 with preemption on) evaluated
  pass or fail against the N2.1 baseline. Runs are logged in docs/compute-log.md; smoke replays are labelled smoke
  and never written as results.
