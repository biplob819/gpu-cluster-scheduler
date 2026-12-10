# N6.1: Dashboard and docs

## Problem
The PRD's "Dashboard" section and Tech Spec M6 ask for a static results dashboard, Grafana dashboards as JSON in the
repo, a README with a walkthrough GIF and the dashboard link, and the architecture and data-flow diagrams. CLAUDE.md
adds portfolio.yml (built / cut / later with sources) and the rule that README, dashboard and docs quote only numbers
in committed results files, with the run IDs behind them. Every result is already committed (N2.1 to N5.1); this node
presents them, pass and fail as published, and adds nothing measured.

## Scope
Delivers:
- `gcs.site` and `make site`: a static dashboard in `site/` (one `index.html`, no external scripts, fonts or
  requests), built only from files git tracks under `results/` and from `docs/compute-log.md` (the cost record).
  Sections, after the Tech Spec (section 6): overview and prereg verdicts, policy comparison, placement timeline per
  policy (simulated GPUs allocated per node over trace time, repeat 0 of each set), fairness, SLURM vs Kubernetes
  (both sets), the real-VM run (DCGM time series with the run's phases, and the simulated-vs-real comparison),
  runbook highlights and costs. Simulated and synthetic data say so on the page.
- Number provenance. Every number in the page's visible text sits in an element that names its source:
  `data-src` (a git-tracked file under `results/`, or `docs/compute-log.md`), `data-ptr` (a JSON pointer; for
  `.jsonl` the first segment is the line index, negative counts from the end; for the compute log `/rows/<i>/<column>`
  with `*` for every row), optional `data-agg` (`sum`, `count`, `max`, `min` over a `*`), `data-scale` (a factor) and
  `data-fmt` (a Python format spec). Identifiers (run ids, versions, file names) are in `<code>`. A test parses the
  committed page, resolves every source, checks the shown text equals the formatted source value, and fails on any
  digit outside those two kinds of element. Charts carry `data-src` too, and a test re-derives their series.
  The committed `site/` must equal a fresh build (drift test).
- `runbook/dcgm/grafana-dcgm-real-vm.json`: a Grafana dashboard for the DCGM exporter 4.10.0 metrics the N5.1 run
  captured (GPU and engine utilisation, framebuffer, power and energy, temperature, clocks, PCIe). Every metric an
  expression names is one the run captured (`dcgm-labels.json`); units match the exporter's (ratios, bytes, watts,
  joules, celsius, hertz); a Prometheus data-source variable; no simulated label. Validated by a test.
- README: what it is, how to run it, the results (every prereg verdict, pass and fail, as published), the real-VM run
  and the runbook's status (step 1a, step 1's kernel check and the latest minors have not run on a VM), limits, the
  paid GPU spend from the compute log ($2.90 + $0.26 + $0.75), the dashboard and how it is built, the diagrams and
  the walkthrough. The existing N2.1 to N4.1 sections stay as published (their tests pin them).
- Diagrams: `docs/assets/architecture.svg` and `docs/assets/dataflow.svg` (the repo's convention, CLAUDE.md
  deliverables), written by `gcs.diagrams` so they can be rebuilt and checked; the README embeds both.
- `docs/walkthrough.md` and `docs/assets/walkthrough.gif`, recorded locally from the simulated cluster on the
  colima-gcs Docker context only, from real terminal output; if that cannot be done, a documented placeholder and no
  GIF. `docs/case-study.md` (the portfolio page body, the site's fixed headings).
- `portfolio.yml`: kind open-source, the site's story in order, filled only from committed results, the changelog,
  decisions and lessons; a test checks its shape against the site's schema and that every number in it appears in a
  committed source.
- ibench pin moved from v0.2.0 to v0.3.0 (the newest tag), `uv lock`, full suite.
- Runbook minors from the last review (tests first; nothing runs on a VM): m1 the `GRUB_DISABLE_SUBMENU` parser reads
  a trailing `# comment`, indented lines and `export GRUB_DISABLE_SUBMENU=...`; m2 the README boot-id check is
  guarded by `[ -s ~/boot-id-before ] &&`; m3 step 1a checks the pinned kernel's menu entry sits inside the
  `Advanced options for Ubuntu` submenu, not only that both exist; m4 the stray blank lines in
  `tests/test_n51_runbook.py`.

Does not deliver: enabling GitHub Pages or any repo setting (the owner decides; the report says what it needs), a
push or a tag, `portfolio add` or `portfolio publish`, any new measured run, any cloud or paid resource.

## Placement timeline
From `results/raw/<set>-r0/nodes.jsonl` of each policy set (the N2.1 baseline and the five N3.1 policies): one
step line per node of `gpus_allocated / gpus_total` against `t_s`, a step held until the next row of that node. The
chart's `data-src` names the file; the test checks each node's step count and peak against the file.

## Real-VM charts
From `results/real-vm/<run_id>/dcgm.jsonl` (1 Hz scrapes) and `phases.jsonl`: GPU utilisation, framebuffer used,
board power and GPU temperature over wall time since the first scrape, with the phases shaded. Numbers shown come
from `comparison.json` (per-window statistics against the simulated prediction), `run.json` and `train.log`.
