# N4.1 run state

## History
- 2026-12-06: spec, criteria, tasks written from the Tech Spec (section 5 "SLURM comparison on the training +
  experiment subset only", M4) and the PRD; probe on colima-gcs: Debian trixie `slurmctld/slurmd 24.11.5-4+deb13u1`
  and munge 0.5.16 start in containers once cgroups are disabled (`CgroupPlugin=disabled`; slurmd otherwise needs a
  systemd dbus); gres.conf over `mknod` placeholder devices is accepted; `--ntasks=2 --gpus-per-task=4` lands on one
  8-GPU node or as `Nodes=c[1-2] ... GRES=gpu:4(IDX:0-3)` in `scontrol show job -d`.
