# N5.1 tasks

1. Spec, criteria, tasks; `node_start.py N5.1 --mark-building`.
2. Research (no account, no spend): current pins (driver, CUDA, container toolkit, DCGM exporter, images) from the
   vendors' public repos; on-demand prices for one T4, L4 or A10 VM from a few providers, dated.
3. Failing tests first: shell syntax and strict mode, dry-run of every script, runbook-check refusal and its
   pass/fail paths against fake tools, auto-shutdown never extended, no secret printed; Prometheus parsing of
   NVIDIA's public sample; metric map for both exporter schemes; comparison on hand-made captures; capture against a
   local HTTP server; the skip-until-results contract proof.
4. Build `runbook/` scripts and README, `gcs.realvm`, Make targets.
5. Decisions D-16 (provider and cost) and D-17 (runbook design); DATA_CARD row for the inference model; changelog.
6. `node_converge.py N5.1` (proofs-run fails until the real run: expected); mutation checks on the CPU-testable
   proofs; commit locally, no push. Row stays `building`.
7. Owner's go: pre-run review (L-9), rent the VM, follow the runbook, copy results back, commit results and the
   compute-log row, converge, verifier.
