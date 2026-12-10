# N6.1 tasks

1. Spec, criteria, tasks; `node_start.py N6.1 --mark-building`.
2. ibench pin v0.2.0 -> v0.3.0, `uv lock`, full suite; if it breaks, the newest tag that passes, and why.
3. Runbook minors m1 to m4: failing tests first, then the fix (`runbook/lib.sh`, `runbook/01a-kernel.sh`,
   `runbook/README.md`); nothing runs on a VM.
4. Failing tests first for the site (provenance of every number, drift, sections, simulated labels, no external
   request), the Grafana DCGM dashboard, the diagrams and portfolio.yml.
5. Build `gcs.site`, `gcs.diagrams`, `make site`, `make diagrams`; the Grafana JSON; build and commit `site/` and the
   SVGs.
6. README, docs/walkthrough.md, docs/case-study.md, portfolio.yml; read-only checks with the portfolio CLI against a
   scratch copy of the content folder (never `portfolio add` or `publish`).
7. Walkthrough GIF from the simulated cluster on colima-gcs (real output), or a documented placeholder.
8. Changelog `[N6.1]`, RUN-STATE; `node_converge.py N6.1` until it passes; commit per step; no push. Row stays
   `building` for the verifier.
