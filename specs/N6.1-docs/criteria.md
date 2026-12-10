# N6.1 acceptance criteria

- GC-06: `make site` builds `site/index.html` from git-tracked files under `results/` and `docs/compute-log.md` only,
  with no external request; the committed page equals a fresh build. Every number in its visible text names its
  source file and pointer, and a test resolves each one and checks the shown value; a digit outside a traced number
  or a `<code>` identifier fails the test. The page shows every prereg verdict as published (pass and fail), the
  placement timeline per policy, fairness, SLURM vs Kubernetes, the real-VM DCGM run beside the simulated
  prediction, and says simulated and synthetic where the data are. `runbook/dcgm/grafana-dcgm-real-vm.json` names
  only DCGM metrics the N5.1 run captured, with matching units, and a test validates it. The README states what the
  project is, how to run it, the results as published, the real-VM runbook status (what has and has not run on a VM),
  the limits and the paid GPU spend that the compute log sums to; architecture and data-flow diagrams are committed
  and rebuildable; the walkthrough GIF is real terminal output from the simulated cluster or a documented
  placeholder; `portfolio.yml` (kind open-source) has the site's story parts and every number in it is in a committed
  source. The ibench pin is the newest tag that passes the suite (2026-12-11: or the newest tag with what gcs uses, when later tags only add code gcs does not use; RUN-STATE says why v0.4.x is not needed). The four runbook minors (m1 to m4) are fixed with
  tests first.
