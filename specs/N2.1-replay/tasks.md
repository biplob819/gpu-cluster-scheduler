# N2.1 tasks

1. Spec, criteria, tasks; `node_start.py N2.1 --mark-building`.
2. Failing tests first: traces (determinism, schema, flags), metrics (hand-made event logs), replay (manifests,
   compressed submit times, prereg guard), collect (watch events -> rows, writer, manifest), committed results;
   the live replay test in tests_integration/. Fold in the N1.1 fake-clock nit.
3. Build `gcs.traces`, `gcs.kube`, `gcs.replay`, `gcs.collect`, `gcs.metrics`; pin ibench v0.2.0; Make targets
   `trace`, `images`, `replay`, `report`.
4. Live: `make cluster images`, `make test-integration`, record the output.
5. Commit the code; run the baseline (3 repeats) on that commit; `make report`; commit results, compute log.
6. Decisions (D-6..D-10), changelog `[N2.1]`, README, DATA_CARD, RUN-STATE; mutation checks on each proof;
   `node_converge.py N2.1` until it passes; delete the cluster; hand off (row stays `building`).
