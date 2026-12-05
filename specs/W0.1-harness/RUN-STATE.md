# W0.1 run state



## History
- 2026-12-05: spec written.
- 2026-12-05: owner set prereg thresholds; node started. Tests taken from inference-bench W0.1 after its verifier fixes (L-2).
- 2026-12-05: verifier FAIL (7 findings: hook test accepted an unrunnable hook; proofs gate blind to runtime skips; narrow placeholder pattern; CI shell/PYTEST_ADDOPTS; PRD slots; no repeatability threshold; cleanup). Fixed as L-4, incl. new `proofs-run` gate; owner added the 5% repeatability line.
- 2026-12-05: verifier re-check PASS. Its 3 minor leftovers closed too (proofs-run checks the passed count; the hook must be the exec line alone; wider placeholder pattern).
- 2026-12-05: HAR-01, GC-00 green; converge PASS (9 gates incl. proofs-run).

**Now:** done. Next node: N1.1 (CPU, kind cluster with fake GPUs).
- 2026-12-05: L-5 hardening carried over from the train-to-serve and voice-rag verifier rounds (behavioural hook test, addopts-proof proofs-run, exact owner thresholds, LICENSE pin); converge PASS.
