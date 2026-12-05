# Decisions

<!-- One entry per decision, newest last. Read the last entry for the next number; never reuse one. -->

## D-1: Use Build Harness for this repository

**Date:** 2026-12-05 · **Decided by:** owner

**Context:** Agents repeat mistakes and drift without gates and memory.
**Decision:** Build node by node behind `node_start.py` and `node_converge.py`; record decisions here and lessons in `docs/lessons.md`.
**Strongest argument against:** The ceremony slows the first week.
**Why it loses:** Each gate is written once and then runs for free on every node.
**Reopen if:** The gates cost more time than the defects they catch.

## D-2: Simulated GPUs are advertised by a node-status patch

**Date:** 2026-12-05 · **Decided by:** builder (N1.1), for engineering-manager review

**Context:** N1.1 needs kind workers that advertise `nvidia.com/gpu` so the scheduler places GPU pods only where capacity exists. Options: a fake device-plugin stub, KWOK nodes, or a node-status patch.
**Decision:** `gcs.cluster patch-gpus` runs `kubectl patch node <n> --subresource=status --type=json` to add `status.capacity["nvidia.com/gpu"]` on each kind worker (the upstream "advertise an extended resource" method); the kubelet copies it into allocatable. The node mix (2 x 4 simulated-L4, 1 x 8 simulated-A100-SXM4-80GB) lives in `gcs.cluster.GPU_MIX`, and `cluster/kind.yaml` (with the model labels) is generated from it. Checked live: the capacity survives a kubelet restart. The cluster name has one source: the Makefile's `CLUSTER` (default `gcs`) is passed to kind, kubectl (`kind-<name>`), `patch-gpus --cluster` and the integration tests.
**Strongest argument against:** A device-plugin stub hands each container real device IDs, as the NVIDIA plugin does, so "which pod holds which GPU" would come from the kubelet instead of from the exporter's own assignment.
**Why it loses:** The scheduler sees the same extended resource either way. The stub needs a gRPC server, an image build and an image load into kind, all for IDs that point at no hardware. The exporter's sticky per-pod assignment (documented in `gcs.simgpu`) gives the per-GPU view the dashboards need. KWOK loses for a different reason than first written: a mixed cluster could keep the exporter and Prometheus on kubelet nodes, but pods placed on KWOK nodes never run a container. Their start, finish and failure would come from KWOK stage rules rather than from a kubelet, so job durations in the N2.1 replay would be scripted, not run. It also adds a KWOK controller to install and pin. KWOK stays the route if the node count outgrows the laptop (Tech Spec risk 2).
**Reopen if:** A policy (time-slicing, MIG-style partitions in N3.1) needs per-device IDs in the container, a node-status patch stops surviving node restarts, or the replay needs more nodes than kubelet containers allow (then KWOK).

*Amended 2026-12-05 after the N1.1 verifier: the argument against KWOK was corrected; the decision stands.*

## D-3: Live-cluster tests live in tests_integration/, outside the default suite

**Date:** 2026-12-05 · **Decided by:** builder (N1.1), for engineering-manager review

**Context:** The live checks need a kind cluster. The normal suite (`testpaths = ["tests"]`, CI, converge) has none, and lessons L-1/L-4 forbid proofs that pass by skipping.
**Decision:** The live tests are in `tests_integration/` and run with `make test-integration` (the pinned test command plus the path). The default `testpaths` never collects them, so they can never show up as skipped or passed in the normal suite. Without a cluster they fail; they contain no skip. A unit test (`test_integration_tests_live_outside_the_default_suite`) holds this in place. The catalog proof cells cite unit tests under `tests/`, because the harness takes proofs only from `tests/` and `proofs-run` has no cluster. The live run's output is recorded in the node's RUN-STATE.md.
**Strongest argument against:** The behaviour that matters most (pods scheduled only where the GPUs are) is then proven by a recorded run, not by a gate that re-runs on every converge.
**Why it loses:** A gate that needs Docker and three minutes of cluster start-up would either skip on CI (the thing L-4 bans) or make every converge depend on a local daemon. The unit proofs pin the inputs the scheduler acts on (the advertised capacity and labels), and the integration path is one command away for the verifier.
**Reopen if:** CI gets a kind job (see D-4), at which point the integration tests can run there on every push.

## D-4: No kind job in CI at N1.1

**Date:** 2026-12-05 · **Decided by:** builder (N1.1), for engineering-manager review

**Context:** Tech Spec section 7 plans a CI integration test on a kind cluster (replay a 20-job trace under the default and gang policies). The CI steps are an exact allowlist in `tests/test_w01_harness.py`, with a single `runs-on`.
**Decision:** CI is unchanged at N1.1: the new unit tests run in the existing pytest step. The allowlist is not touched. The kind job is added with the replay test it exists for (N2.1/N3.1), as a deliberate allowlist change with its own decision.
**Strongest argument against:** The live tests from N1.1 could start running on every push now.
**Why it loses:** No push happens until the owner's go, so a CI job added now could not be watched running before N2.1 anyway. Adding it means relaxing the single-`runs-on` and no-`with:` rules, which deserves its own review rather than riding along with the cluster node.
**Reopen if:** The owner or engineering-manager wants the live tests in CI before N2.1.

## D-5: Monitoring as plain manifests; the exporter runs the repo module from a ConfigMap

**Date:** 2026-12-05 · **Decided by:** builder (N1.1), for engineering-manager review

**Context:** The Tech Spec names kube-prometheus-stack values. Helm is not installed locally, and the stack (operator, node exporter, kube-state-metrics, alertmanager) is heavy for a 4-CPU/8 GB laptop VM. The exporter needs to run in the cluster.
**Decision:** `cluster/monitoring/` holds plain manifests: Prometheus (`prom/prometheus:v3.5.0`, static scrape of the exporter, 6 h retention, no PVC), Grafana (`grafana/grafana:12.1.0`, anonymous Viewer, provisioned datasource and the "Simulated GPUs" dashboard from `cluster/monitoring/dashboards/`), and the exporter. `src/gcs/simgpu.py` uses the standard library only. `make monitoring` ships it as ConfigMap `simgpu-code` and runs it on `python:3.12-slim`, so the cluster runs the same file the unit tests cover, with no image build. Images are pinned by tag. PyYAML is a dev-only dependency, used by the manifest tests.
**Strongest argument against:** kube-prometheus-stack is what a real cluster runs, and its ServiceMonitor pattern is closer to production.
**Why it loses:** N1.1 needs one scrape target and one dashboard. The plain manifests start in seconds, need no Helm, and every line is checked by a test. The dashboard JSON carries over to any Prometheus.
**Reopen if:** A later node needs kube-state-metrics (queue depth, pods per team in N2.1/N3.1), or the real-VM run (N5.1) wants the same stack as the laptop.

## Owner-written decisions

The owner writes these entries himself, in his own words, once the evidence exists. Build sessions leave them alone and never draft them.

- [ ] why gang scheduling matters for multi-GPU training
- [ ] packing vs spreading, and when each wins
- [ ] time-slicing vs MIG: isolation, latency and utilisation trade-offs
- [ ] how quotas and preemption protect inference latency
- [ ] what SLURM does better and worse than Kubernetes for this workload
- [ ] what broke in the real driver/CUDA setup and how you fixed it
- [ ] what changes at 1,000 GPUs across racks.
