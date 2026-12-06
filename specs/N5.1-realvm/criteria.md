# N5.1 acceptance criteria

- GC-05: `runbook/` holds idempotent scripts (`set -euo pipefail`, `--dry-run` that prints every command and runs
  none) and `runbook/README.md`, a step-by-step runbook for one Ubuntu 24.04 GPU VM that installs by hand the NVIDIA
  driver, the CUDA toolkit, the NVIDIA Container Toolkit and the DCGM exporter, each step followed by a
  verification command and its expected output, with every version pinned in `runbook/versions.env` (or the reason
  it cannot be). `make runbook-check` refuses, with a clear message, on a machine without an NVIDIA GPU, and on the
  VM checks nvidia-smi, the CUDA samples, a GPU container and the DCGM exporter's metrics endpoint. The provider,
  hourly price (with dated sources), cost plan under $10, stop/teardown checklist and auto-shutdown safeguard are
  recorded (D-16). `gcs.realvm` captures DCGM metrics during one synthetic training job and one inference service,
  maps them onto the simulated exporter's metrics (both DCGM exporter naming schemes), says which simulated metrics
  have real counterparts and which do not, and compares the real series with `gcs.simgpu`'s prediction for the same
  jobs; it is tested on NVIDIA's public sample output, attributed and labelled "sample, not measured". The paid run
  (owner's go, at most $10) commits `results/real-vm/<run_id>/` (DCGM capture, runbook-check output, comparison)
  and a docs/compute-log.md row; the contract proof fails until then.
