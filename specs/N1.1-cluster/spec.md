# N1.1: Cluster, simulated GPUs, monitoring

## Problem
Every later node (replay, policies, SLURM comparison) needs a cluster whose nodes advertise GPUs, so the
Kubernetes scheduler places GPU pods only where capacity exists. A laptop has no GPUs, so the GPUs must be
simulated, and anything simulated must say so, or a reader could take a simulated metric for a measured one.

## Scope
Delivers:
- `make cluster`: a kind cluster `gcs` (1 control plane, 3 workers) whose workers advertise `nvidia.com/gpu`
  as an extended resource: 2 nodes with 4 simulated L4 GPUs, 1 node with 8 simulated A100-80GB GPUs,
  labelled with the GPU model and `gcs.simulated/gpu=true`.
- A simulated DCGM-style exporter (`src/gcs/simgpu.py`, stdlib only) that reads nodes and pods from the
  Kubernetes API and exposes per-GPU utilisation and framebuffer memory, driven by which pods hold which GPUs.
  Every metric name starts `gcs_simulated_` and every sample carries `simulated="true"`.
- Prometheus (scrapes the exporter) and Grafana (anonymous viewer, provisioned datasource and a
  "Simulated GPUs" dashboard as JSON in the repo), as plain manifests in `cluster/monitoring/`.
- Fast unit tests in `tests/` (manifest generation, exporter logic) and live-cluster integration tests in
  `tests_integration/` run by `make test-integration`.

Does not deliver: the replayer, collector or any policy (N2.1, N3.1); a CI kind job (see decisions); any
measured run (nothing here produces results/).

## Design
- GPUs are advertised by a node-status patch (`kubectl patch node --subresource=status`), the upstream
  documented way to advertise an extended resource. No device-plugin image to build or load. Rejected:
  a device-plugin stub (gRPC server, image build, more moving parts for no scheduling difference).
  Recorded as D-2.
- The node mix lives in one Python table (`gcs.cluster.GPU_MIX`); `cluster/kind.yaml` and the status
  patches are generated from it, and a test fails if the committed kind.yaml drifts.
- The exporter assigns GPU indices per node deterministically: pods bound to the node that are not
  finished, ordered by creation time then namespace/name, take the lowest free indices, and keep them (by pod uid) until the pod finishes or goes; nothing is reshuffled. A held GPU reports
  the pod's declared utilisation and memory (annotations, with defaults); a free one reports 0.
- Every kubectl call names `--context kind-gcs`, so the tooling can never act on another cluster.
- Integration tests live outside the default `testpaths` so the normal suite never collects (or skips) them;
  when run without a cluster they fail. Recorded as D-3.
