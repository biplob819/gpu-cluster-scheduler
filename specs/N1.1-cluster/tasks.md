# N1.1 tasks

1. Write the failing unit tests (cluster generation, exporter logic, monitoring manifests) and the
   integration tests (live kind cluster).
2. Build `gcs.cluster`, `gcs.simgpu`, `cluster/` manifests and the Makefile until the unit tests pass.
3. `make cluster` on the colima-gcs Docker context, `make test-integration`, record the output, `make clean-cluster`.
4. Fill the GC-01 proof cell; break the code under each proof, confirm the test fails, restore.
5. Record decisions, changelog `[N1.1]`, RUN-STATE; run `python3 harness/node_converge.py N1.1` until it passes.
6. Hand off to the verifier (the row stays `building`).
