# Compute log

Every GPU session, free or paid.

| Date | Provider | GPU | Hours | Cost (USD) | What ran | Run IDs |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-12-06 | Local laptop (colima profile gcs, kind v0.33.0, Kubernetes v1.37.0) | None: 16 SIMULATED GPUs (4+4+8 advertised by node-status patch) | 0.38 (3 x ~7.6 min wall) | 0.00 | N2.1 baseline: default kube-scheduler, SYNTHETIC trace synthetic-v1-seed42, speedup 30, 3 repeats, code 8f34bdd | default-synthetic-v1-seed42-20261205T190829Z-r0, default-synthetic-v1-seed42-20261205T190829Z-r1, default-synthetic-v1-seed42-20261205T190829Z-r2 |
| 2026-12-06 | Local laptop (colima profile gcs, Docker; SLURM 24.11.5 in containers, Debian slurm-wlm) | None: 16 SIMULATED GPUs (gres placeholders on c1/c2/c3: 4+4+8) | 0.29 (3 x ~5.8 min wall) | 0.00 | N4.1 SLURM backfill, SYNTHETIC subset trace trainexp-synthetic-v1-seed42 (29 train + exp jobs), speedup 30, 3 repeats, code f076ac7; host load rose to ~300 during r2 | slurm-backfill-trainexp-synthetic-v1-seed42-20261205T202629Z-r0, slurm-backfill-trainexp-synthetic-v1-seed42-20261205T202629Z-r1, slurm-backfill-trainexp-synthetic-v1-seed42-20261205T202629Z-r2 |
| 2026-12-06 | Local laptop (colima profile gcs, kind v0.33.0, Kubernetes v1.37.0) | None: 16 SIMULATED GPUs (4+4+8 advertised by node-status patch) | 0.42 (11.4 + 7.0 + 6.6 min wall; a first attempt at 21:08 UTC failed on HTTP 500 before any run) | 0.00 | N4.1 default kube-scheduler on the same SYNTHETIC subset trace, speedup 30, 3 repeats, code 236704b (src identical to f076ac7); host load ~215-230 at the start, r0 degraded | default-trainexp-synthetic-v1-seed42-20261205T211746Z-r0, default-trainexp-synthetic-v1-seed42-20261205T211746Z-r1, default-trainexp-synthetic-v1-seed42-20261205T211746Z-r2 |
