# N1.1 acceptance criteria

<!-- Name every capability id of this node; node_start.py checks they all appear. -->

- GC-01: `make cluster` creates kind cluster `gcs` whose three workers advertise `nvidia.com/gpu` capacity
  and allocatable of 4, 4 and 8, labelled with a simulated GPU model; a pod requesting GPUs is scheduled only on
  a node with enough free GPUs and stays Pending (FailedScheduling, Insufficient nvidia.com/gpu) when none has
  them; Prometheus scrapes a simulated DCGM-style exporter whose per-GPU utilisation and memory follow which
  pods hold which GPUs; Grafana serves a provisioned "Simulated GPUs" dashboard. Every simulated metric says
  simulated in its name and labels. Unit tests run in the normal suite; the live checks run with
  `make test-integration` and their output is recorded in RUN-STATE.md.
