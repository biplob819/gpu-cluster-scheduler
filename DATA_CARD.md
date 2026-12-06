# Data card

Licences checked against each source page on 2026-12-05, before any download. Weights are never committed.

## Datasets
| Name | Source URL | Licence | Date pulled | Filtering |
| --- | --- | --- | --- | --- |
| Replay trace v1: ibench request traces, train-to-serve job records, seeded synthetic experiments | https://github.com/biplob819/inference-bench and https://github.com/biplob819/train-to-serve | Apache-2.0 (own repos) | 2026-12-06: `traces/synthetic-v1-seed42` generated (SYNTHETIC, seed 42); the ibench and train-to-serve job records are not published yet, so no rows from them | Synthetic rows carry `synthetic: true` and `simulated: true`, and so does every result made from them |

## Models
| Model | Source | Licence | Weights redistributed? |
| --- | --- | --- | --- |
| none: GPUs are simulated; no model is downloaded | https://github.com/biplob819/gpu-cluster-scheduler | n/a | n/a |
| Qwen/Qwen2.5-0.5B-Instruct (the real-VM inference service, N5.1; downloaded on the rented VM only, not yet run) | https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct | Apache-2.0 | No |

## Reference material
| Name | Source URL | Licence | Use |
| --- | --- | --- | --- |
| DCGM exporter sample output (two short excerpts), `tests/fixtures/dcgm/` | https://docs.nvidia.com/datacenter/cloud-native/gpu-telemetry/latest/dcgm-exporter.html | NVIDIA documentation, quoted with attribution | Parser tests only; labelled "SAMPLE, NOT MEASURED" |
| DCGM exporter 4.10.0 default counters, `runbook/dcgm/default-counters-4.10.0.csv` | https://github.com/NVIDIA/dcgm-exporter/blob/4.10.0/etc/default-counters.csv | Apache-2.0 | Checks that every default metric is classified |
