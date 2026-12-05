# Changelog

<!-- One entry per node, tagged with the node id: the records gate looks for [<node>]. -->

## [W0.1] Repository and harness

- Build Harness installed: graph, catalog, gates, specs, decisions and lessons.
- 2026-12-05: PRD, Tech Spec, build graph seeded from the Tech Spec milestones, prereg template, Apache-2.0 licence and project docs.
- 2026-12-05: Prereg thresholds set by the owner. Tests for the harness self-tests, the pre-push hook, a clean secret scan, CI running ruff and pytest, and an unconditional prereg check (carried over from inference-bench, L-2).
- 2026-12-05: L-4: the hook test now requires a runnable hook; new `proofs-run` gate fails runtime-skipped proofs; prereg pattern widened; CI checked for `shell:`/`PYTEST_ADDOPTS`; PRDs quote prereg values; DATA_CARD filled from the owner's data choices.
- 2026-12-05: L-5: the hook test runs the real hook; proofs-run overrides addopts and counts passes; the owner's thresholds are checked verbatim in prereg and PRD; LICENSE pinned; data-card rows need https, a known licence and no weights; CI bans GITHUB_ENV/defaults.
- 2026-12-05: L-6: proofs-run checks each cited test by name (JUnit); test command pinned to `-c pyproject.toml -o addopts=`; exact CI steps; exact licences.
- 2026-12-05: L-7: `conftest` gate pins every conftest.py by sha256; CI `runs-on` pinned; stricter licence notes.
- 2026-12-05: L-8: pytest plugin autoload off in every test command; pytest11 entry points banned.
- 2026-12-05: L-9 (pre-run review of GPU nodes; engine features set explicitly).

## [N1.1] Cluster, simulated GPUs, monitoring

- 2026-12-05: `make cluster`: kind cluster `gcs` with 3 workers advertising SIMULATED `nvidia.com/gpu` (4, 4, 8) by node-status patch, labelled with a simulated GPU model (D-2); `cluster/kind.yaml` generated from `gcs.cluster.SIM_NODES`.
- 2026-12-05: `gcs.simgpu`: simulated DCGM-style exporter (stdlib only); per-GPU utilisation and memory follow which pods hold which GPUs; every metric `gcs_simulated_*` with `simulated="true"`.
- 2026-12-05: Prometheus and Grafana as plain manifests with a provisioned "Simulated GPUs" dashboard (D-5).
- 2026-12-05: unit tests in `tests/`; live-cluster tests in `tests_integration/` via `make test-integration`, outside the default suite (D-3); no CI kind job yet (D-4).
- 2026-12-06: verifier fixes: sticky per-pod GPU indices in the exporter; unit tests for the real patch call, the `make cluster` recipe, exact RBAC, service account and config mount paths; one cluster name from `CLUSTER=` to kind, kubectl, patch-gpus and the integration tests; sidecar init containers counted; D-2 KWOK reasoning corrected.
