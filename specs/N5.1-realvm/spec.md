# N5.1: Real-VM runbook

## Problem
The PRD's goal 6: "On a rented GPU VM: install the NVIDIA driver, CUDA, the container toolkit and the DCGM exporter
yourself, run one training and one inference job, and write it all up as a runbook (commands, failures, fixes)."
The Tech Spec (section 5): "Real VM: one 1-GPU machine; hand-install driver/CUDA/toolkit; run one t2s job and one
ibench service; capture DCGM metrics; compare with the simulator's prediction for the same two jobs." M5 accepts
when "DCGM metrics [are] captured; simulator vs real compared", at most $10, logged. The PRD's Evals: "The simulator
is checked against the one real-VM run for the jobs that fit on it."

Every other node ran on the laptop. This one spends money, so it is built in two halves: everything up to the paid
run is built and tested on the Mac, and the run itself waits for the owner's go (workspace CLAUDE.md: paid GPU time
needs the owner's go each time; this repo's cap is $10).

## Scope
Delivers, before the paid run:
- `runbook/`: scripts and `runbook/README.md` for one Ubuntu 24.04 GPU VM: since D-25 (the owner, 2026-12-08) a
  Google Cloud Compute Engine `g2-standard-4` (1x L4) in us-central1, created with a cloud-side cap
  (`--max-run-duration=4h --instance-termination-action=DELETE`); the README gives the console and gcloud steps. Each step installs one thing by hand,
  is idempotent, runs under `set -euo pipefail`, has `--dry-run` (prints every command, runs none, needs no root,
  no GPU, no Ubuntu), and is followed in the README by a verification command and its expected output.
  - `00-safeguard.sh`: schedules the auto-shutdown (default 240 min) once; never extends an existing schedule. On
    Google Cloud a power-off from the guest only stops the VM (the disk is still billed), so it is the backstop under
    the cloud-side cap, and it says so.
  - `01-driver.sh`: NVIDIA CUDA apt repo (cuda-keyring checked by sha256), driver pinned with
    `nvidia-driver-pinning-<version>`, open kernel modules (`nvidia-open`).
  - `02-cuda.sh`: CUDA toolkit pinned by package version; builds `deviceQuery` and `vectorAdd` from
    NVIDIA/cuda-samples at the matching tag, for the GPU's own architecture.
  - `03-container-toolkit.sh`: Docker (Ubuntu's `docker.io`), NVIDIA Container Toolkit pinned, Docker runtime
    configured with `nvidia-ctk`.
  - `04-dcgm-exporter.sh`: the DCGM exporter container pinned by digest, published on 127.0.0.1 only, collect
    interval 1 s.
  - `05-workloads.sh`: the measured session (below).
  - `runbook-check.sh` (`make runbook-check`): runs on the VM only; refuses, with a clear message and exit 2, on a
    machine without an NVIDIA GPU. Checks nvidia-smi (driver at the pin), the CUDA samples, a GPU container, and the
    DCGM exporter's metrics endpoint.
  - `versions.env`: every pin in one place, with where it came from.
- `gcs.realvm`: the Prometheus text parser, the DCGM capture loop (stdlib, 1 Hz scrape of the exporter), the metric
  map between the simulated exporter (`gcs.simgpu`) and the real one, and the comparison.
- The provider choice and cost plan (D-16, AWS; superseded by D-25, Google Cloud), the runbook design calls (D-17).
- Tests that run on the Mac (and CI): bash syntax, `set -euo pipefail` in every script, each `--dry-run`, the
  runbook-check refusal and its pass/fail paths against fakes, parsing of NVIDIA's public sample output, the metric
  map, the comparison on hand-made captures, and the skip-until-results contract proof.

Delivered by the paid run (owner's go): `results/real-vm/<run_id>/` with the captured DCGM metrics, the
runbook-check output, the comparison, and a compute-log row.

Does not deliver: Kubernetes or SLURM on the VM (D-17: the exporter runs standalone, not in Kubernetes mode), the
host DCGM packages (the exporter embeds DCGM), the train-to-serve LoRA job itself (D-17: not published yet; a
synthetic PyTorch training job stands in, labelled), a threshold (the prereg has none for the real run; the
comparison is descriptive).

## The measured session (`05-workloads.sh`)
One run id `realvm-<provider>-<instance>-<UTC stamp>`. `gcs.realvm capture` scrapes `127.0.0.1:9400/metrics` every
1 s from start to end and writes one line per scrape. The script writes a phase line at each boundary:

| phase | what runs | simulator's view |
| --- | --- | --- |
| `idle-start` (120 s) | nothing | GPU free: util 0, fb_used 0 |
| `train` | `pytorch/pytorch` container (digest-pinned) runs `runbook/workloads/train_synthetic.py` for 480 s: a small MLP on random data, AdamW, mixed precision | one pod holding 1 GPU |
| `idle-gap` (60 s) | nothing | GPU free |
| `infer-load` | `vllm/vllm-openai` container (digest-pinned) loads Qwen/Qwen2.5-0.5B-Instruct (FP16, prefix caching off, `--gpu-memory-utilization 0.90` set explicitly) | one pod holding 1 GPU |
| `infer` | ibench (pinned v0.2.0) drives the `short` cell, closed loop, concurrency 16, repeated until 480 s pass | the same pod |
| `idle-end` (60 s) | nothing | GPU free |

Outputs in `results/real-vm/<run_id>/`: `run.json` (versions read on the VM, provider, instance, region, hourly
price, `simulated: false`, `synthetic_workload: true`), `phases.jsonl`, `dcgm.jsonl`, `dcgm-labels.json`,
`dcgm-first-scrape.prom` (the exporter's raw output once), `train.log`, `ibench/` (ibench's raw results),
`runbook-check.txt`.

## Metric map (simulated <-> real)
DCGM exporter 4.9.0 renamed its default metrics and changed units (release notes: "utilization from a percentage
to a 0 to 1 ratio, GPU memory from MiB to bytes"); the pinned 4.10.0 ships the new names. The simulator mirrors the
old names. `gcs.realvm.METRIC_MAP` accepts both and converts to the simulator's units:

| simulated (N1.1) | unit | real, exporter <= 4.8.x | real, exporter >= 4.9.0 |
| --- | --- | --- | --- |
| `gcs_simulated_dcgm_fi_dev_gpu_util` | % | `DCGM_FI_DEV_GPU_UTIL` (%) | `DCGM_FI_DEV_GPU_UTIL_RATIO` (x 100) |
| `gcs_simulated_dcgm_fi_dev_fb_used` | MiB | `DCGM_FI_DEV_FB_USED` (MiB) | `DCGM_FI_DEV_FB_USED_BYTES` (/ 2^20) |
| `gcs_simulated_dcgm_fi_dev_fb_free` | MiB | `DCGM_FI_DEV_FB_FREE` (MiB) | `DCGM_FI_DEV_FB_FREE_BYTES` (/ 2^20) |
| `gcs_simulated_gpu_allocated` | 0/1 | none: allocation is a scheduler fact; DCGM sees the device | none; the run's phase log stands in |
| `gcs_simulated_exporter_scrape_ok` | 0/1 | none: the capture's own HTTP result stands in | same |

Real metrics with no simulated counterpart (clocks, temperatures, power, energy, PCIe, XID, framebuffer
reserved/capacity, NVLink, vGPU licence, row remap, encoder/decoder and memory-copy utilisation, and every
`DCGM_FI_PROF_*` profiling field) are listed by name in the comparison as `real_only`. Labels: both carry `gpu`,
`UUID`, `modelName` and the host name, which the simulator calls `Hostname` and the real exporter, since 4.8.3,
`hostname` (the comparison treats them as one and records the alias); only the simulator has `simulated`,
`namespace`, `pod` (the real exporter adds pod labels only in Kubernetes mode); only the real exporter has `device`,
`pci_bus_id` and the driver-version label.
DCGM reports a blank (unsupported, not found) as a value at or above 9223372036854775792; it is read as missing,
never as a number.

## Comparison (`python -m gcs.realvm compare`)
The simulator's prediction comes from `gcs.simgpu.samples` itself: one simulated node with the real GPU's model
name and framebuffer capacity, and, during each job, one pod claim with no annotations (the defaults: util 90%,
fb_used half the capacity). Per phase and per mapped metric: the real series' n, mean, p50, p95, min, max; the
simulated value; real mean minus simulated; the share of real samples within 10 points (util) or 10% of capacity
(memory) of the simulated value. Two windows per job: the whole job (container start to exit, which is what the
simulator models as a pod holding the GPU) and the steady state (train: after 30 s; infer: the `infer` phase).
Descriptive only: no pass or fail, because the prereg sets no threshold for the real run.

## Landing the session (`python -m gcs.landvm`, `make land-vm`; D-24)
README step 8 as a tool: the folder README step 6 copies back is untrusted data; it is checked, landed and costed, and
nothing is committed. Per-session numbers, and what each does when a session is repeated, failed or not finished (L-16):
- **Hours** are the launch to the termination time the owner gives, rounded to two decimals; with no termination time
  they run to now and the session is provisional (the VM may still be running: a loud warning, no commit commands).
- **Cost** is hours x $0.7255/h (D-25: $0.7068 g2-standard-4 with its L4 + $0.0137 pd-balanced disk + $0.005
  IPv4), held against the plan ($1.81) and one session's cap ($2.90, the 4 h cloud-side cap), each its own warning.
  The cap warning fires past 4 h plus 5 min (`CAP_SLACK_S`): the cloud counts the 4 h from RUNNING, a few seconds
  after `creationTimestamp` (START), its deletion "can take up to 30 seconds longer", and END is read off a clock, so
  a session the cap itself ended is not reported as the cap failing.
  The session checked is the D-25 one (`gcp`, `g2-standard-4`, `us-central1`, 0.7068); a session elsewhere, the
  superseded AWS g6.xlarge plan included, lands as not passing.
- **The region** (D-27): us-central1 first, then us-east4, us-east1, us-west1, each with its own price, zones, plan and
  4 h cap (`gcs.landvm.REGIONS`; the contract test keeps its own copy, kept equal by a test). run.json's `region` must
  be listed and its `hourly_usd` that region's price; `gce_zone` and the launch record's zone must be zones of that
  region and equal. The session is costed at run.json's region, or the launch zone's region if run.json's is not
  listed, else us-central1's price (and it is not passing anyway). Every listed region's worst case is $2.90.
- **The repo cap** ($10, as the contract test) sums every `realvm-` row in `docs/compute-log.md`, failed and partial
  sessions included, plus this session unless the log already has a row naming it (landing the same results again never
  counts a session twice).
- **A paid session with nothing to land** (no run folder came back) is still a row: its run id is
  `realvm-gcp-g2-standard-4-<launch UTC stamp>-nolanding` (README step 7). Choice: a defined run id rather than
  "count every paid GCP or AWS N5.1 row", because the sums are keyed by run id, which is what keeps a landed session
  from being counted twice; a provider-text rule would count a free-tier or local row that happened to name GCP, and
  would need a second dedupe key. The `-nolanding` id starts `realvm-`, so both sums (landvm and the contract test)
  count it unchanged; it can never match `RUN_DIR_RE` (it does not end in the stamp), so it is never taken for a run
  folder, and landvm lists it among the earlier sessions that make a further one need the owner's go.
- **The launch record** (D-26): the README's launch check tees `gcloud compute instances describe` (YAML) into
  `$IN/launch-check.yaml`, and step 6 copies the results beside it. landvm reads it with its own parser for the plain
  YAML gcloud prints (nested mappings, quoted or plain scalars; anchors, aliases, tags, lists, flow collections, block
  scalars, a second document, tabs, over 64 KiB or 4 levels are problems, never interpreted; no YAML library) and
  checks `machineType` (g2-standard-4), `zone` (us-central1-a, -b or -c), `provisioningModel` (STANDARD),
  `instanceTerminationAction` (DELETE), `maxRunDuration` (14400 s), `onHostMaintenance` (TERMINATE),
  `automaticRestart` (false), `enableSecureBoot` (false) and `creationTimestamp` (START within 60 s). run.json's
  `gce_machine_type` and `gce_zone`, which 05-workloads.sh reads from the VM's metadata server, must be the plan's and
  equal the record's. No record, an unreadable one or any difference: the session lands as not passing with each
  reason. What lands is `launch-check.json`: those fields, the status and the termination time, names only, so the
  project id in gcloud's URLs never reaches the public repo. The contract test requires it on a committed run.
- **A failed or partial session** lands in `results/real-vm/not-passing/<run_id>/` with its problems in `LANDING.json`;
  it is published, it costs what it cost, and it never turns the contract test red. A session is landed once: the same
  bytes again change nothing, different bytes (or the other place) under the same run id are refused.
