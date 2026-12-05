# N4.1 tasks

1. Spec, criteria, tasks; `node_start.py N4.1 --mark-building`.
2. Probe SLURM in containers on colima-gcs (image, munge, gres, cgroups, scontrol detail format) before design.
3. Failing tests first: subset trace, conf generation and drift, image pins, converter, hostlist and allocation
   parsing, observations -> events, agent against a fake SLURM, writer and scheduler tags, comparison, committed
   results; live tests in tests_integration/.
4. Build `gcs.slurm`, `gcs.slurm_agent`, `gcs.compare`, collector changes, Make targets.
5. Live: `make slurm-up`, `make test-integration-slurm`, record the output.
6. Commit the code; on that commit run SLURM (3 repeats) and kube default (3 repeats) on the subset; `make report`;
   commit results, compute log.
7. Decisions (D-12..D-14), changelog `[N4.1]`, README, RUN-STATE; mutation checks on each proof;
   `node_converge.py N4.1` until it passes; remove containers, networks and the kind cluster; hand off (row stays
   `building`).
