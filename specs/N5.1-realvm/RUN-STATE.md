# N5.1 run state

## History
- 2026-12-06: spec, criteria, tasks written from the PRD (goal 6, Evals) and the Tech Spec (section 5, M5);
  `node_start.py N5.1 --mark-building` (baseline e901fa3).
- 2026-12-06: research, no account and no spend. Pins read from public indexes: NVIDIA's CUDA apt repo for Ubuntu
  24.04 (Packages.gz: driver 620.70.10 is the build `cuda-compat-13-5` comes from; `cuda-toolkit-13-5` 13.5.0-1;
  `nvidia-container-toolkit` 1.20.2-1; cuda-keyring 1.1-1 sha256), GitHub releases (dcgm-exporter 4.10.0 of
  2026-11-30, container toolkit v1.20.2, cuda-samples v13.5), nvcr.io anonymous tag list and manifest digest for
  `dcgm-exporter:4.8.0-4.10.0`, Docker Hub digests (ubuntu:24.04, pytorch 2.15.0-cuda13.4 runtime, vllm-openai
  v0.34.0), the uv 0.11.21 release sha256. Prices: AWS public price lists (EC2 us-east-1 Linux on-demand and EBS,
  both published 2026-12-03), gcloud-compute.com, instances.vantage.sh, lambda.com. All in `runbook/versions.env`,
  `runbook/README.md`, D-16.
- 2026-12-06: finding that shaped D-17: DCGM exporter 4.9.0 renamed its default metrics and changed units
  (`DCGM_FI_DEV_GPU_UTIL` % -> `_GPU_UTIL_RATIO` 0-1, `_FB_USED`/`_FB_FREE` MiB -> `_BYTES`). The simulator mirrors
  the old names, so `gcs.realvm.METRIC_MAP` reads both schemes. NVIDIA's own docs pages still show the old names.
- 2026-12-06: failing tests first: tests/test_n51_runbook.py (stub PATH: every tool that could change a machine
  logs instead of running), tests/test_n51_realvm.py (NVIDIA's public sample output, hand-made captures, a local
  HTTP exporter), tests/test_n51_real_run.py (the skip-until-results contract proof and its checks on a hand-made
  committed run). Then `runbook/` and `gcs.realvm`.
- 2026-12-06: shellcheck is not installed on this laptop, so `test_shellcheck_is_clean_when_installed` skips here
  (not a cited proof). `bash -n` and the strict-mode test run on every script. CI's ubuntu-latest image has
  shellcheck, so that test runs there once pushed.
- 2026-12-06: `make runbook-check` on this Mac: exit 2, "runbook-check: no NVIDIA GPU on this machine (nvidia-smi
  not found)."
- 2026-12-06: `node_converge.py N5.1`: PASS on every gate that applies now (claims-work, eligibility, secrets,
  conftest, lint, tests 265 passed / 2 skipped after the mutation fixes, changed-tests, records). `proofs` and `proofs-run` SKIP because
  GC-05 is `building`; the cited contract proof skips at runtime ("waiting for the owner's paid VM run"), so
  `proofs-run` will fail it the moment the row is flipped green without results. That is intended.
- 2026-12-06: mutation checks in a scratch copy (46 breaks: the three cited proofs, the contract proof's checks,
  the comparison, the capture, every script guard and idempotency branch). First pass 39 of 46 killed. Survivors and
  fixes:
  - the no-GPU guards were redundant with each other, so deleting one still refused. The safety proof now has one
    case per guard and asserts each one's reason (L-10), plus a new case (GPU listed, no kernel module).
  - a DCGM blank written as a float (`9.3e18`) was untested; now tested.
  - the contract checks passed a capture hole because the stale comparison failed first; each break now asserts
    its own message, with comparison.json recomputed where the break touches the capture.
  - runbook-check's framebuffer grep was not pinned to a sample line; two more fake-exporter cases.
  Second pass: 46 of 46 killed.

## Open
- **Owner's go** for the paid session (D-16: AWS g6.xlarge, about $2.05 planned, $3.28 worst case per session).
- **Pre-run review (L-9)** before any money is spent. Points a reviewer should check against the vendors' docs on
  the day: `nvidia-driver-pinning-620.70.10` + `nvidia-open` on the AWS kernel; the cuda-samples v13.5 single-sample
  CMake build and where its binary lands (the script searches the build dir); the vLLM image's `hf` CLI for the
  model pre-download; `DCGM_EXPORTER_INTERVAL` honoured by the 4.10.0 image; the uv tarball layout.
- No prereg threshold for the real run (the comparison is descriptive, D-17). If the owner wants one, it goes in
  docs/prereg.md before the run.
- D-16 and D-17 are builder calls for engineering-manager review.

**Now:** GC-05 stays `building` until the paid run's results and compute-log row are committed.
