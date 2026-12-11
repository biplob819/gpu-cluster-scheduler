# N6.1 run state

## History
- 2026-12-10: spec, criteria, tasks written from the PRD ("Dashboard"), Tech Spec (sections 6 and 8, M6), CLAUDE.md
  deliverables and catalog row GC-06. Dependencies N3.1, N4.1, N5.1 green; origin main at b7cf161.
- 2026-12-10: ibench pin v0.2.0 -> v0.3.0 (b2f3c7c). The full suite on v0.3.0 failed only on the version stamp
  (`tests/test_n21_collect.py` expected "0.2.0"; `results/manifest.json` carried 0.2.0, rewritten by `make report`,
  no other line moved). No fallback pin was needed. Corrected 2026-12-11 (verifier minor 2): v0.3.0 was the newest tag when the pin moved. inference-bench has since tagged v0.4.0 and v0.4.1 for its SGLang N4.1 work (an N4.1 CLI and start-check, prereg amendment 3, server and sweep-report changes); gcs uses only `ibench.results` (unchanged since v0.3.0) and `ibench.prereg.prereg_unfilled` (unchanged), so the pin stays at v0.3.0 until gcs needs something newer.
- 2026-12-10: minors m1 to m4 (6b0dd38). Tests first: 10 new cases failed on the old scripts (comment, indented,
  `export` and quoted `GRUB_DISABLE_SUBMENU` lines; an entry outside the submenu; a boot-id check with no saved id),
  then passed; 159 runbook tests pass; shellcheck clean. Nothing ran on a VM.
- 2026-12-10: dashboard, Grafana JSON and diagrams (37a48e5). Tests first for each (`tests/test_n61_site.py`,
  `tests/test_n61_grafana.py`, the diagram tests in `tests/test_n61_docs.py`). The site checker resolves every traced
  number with its own reader (over 250 on the page), and its negative cases (a changed digit, an untraced digit, a
  wrong pointer) fail.
- 2026-12-10: walkthrough recorded on the laptop with `DOCKER_CONTEXT=colima-gcs` only: `make cluster` (kind cluster
  `gcs`), `kubectl get nodes`, a SMOKE replay of jobs 20:32 under the default scheduler into the session's scratch
  folder (never under results/), `make report` (tree unchanged) and a headless-browser screenshot of the site. The
  GIF was drawn from the captured output with Pillow (outside the repo's environment); the kind cluster was deleted
  afterwards. The colima profiles were left as found (both running); the default profile was not touched and the
  global Docker context is still `colima`.
- 2026-12-10: README top sections, `docs/case-study.md`, `docs/walkthrough.md`, `portfolio.yml`. Tests first
  (`tests/test_n61_docs.py`: 13 failed before the docs existed). `portfolio story` and `portfolio validate` were run
  read-only against a scratch copy of the entry (`PORTFOLIO_SITE` pointed at a scratch folder; nothing in the
  Portfolio Site repo changed): validate ok, story 22/23, missing "Datasets (real, linked)" because the trace is
  SYNTHETIC. `portfolio add` and `publish` were not run.
- GitHub Pages is not enabled and no repo setting was changed. Enabling it needs the owner's go: Settings > Pages >
  Source "GitHub Actions", plus a workflow on push to main with `permissions: pages: write, id-token: write`, the
  `github-pages` environment, and the steps `actions/checkout`, `actions/configure-pages`,
  `actions/upload-pages-artifact` (path `site/`) and `actions/deploy-pages`. A branch deploy would need the page
  at the root or in `docs/`, not `site/`.
- 2026-12-10: fresh verifier PASS, no blockers; minors 1, 2, 5, 6, 8, 9 and the SMOKE frame raised.
- 2026-12-11: minors fixed, tests first where code changed: the whole-number check failed on the invented values
  before the fix; the PRD job-context check failed on the old goal-6 text before the reword. The GIF was re-rendered
  from the same captured output with the SMOKE measured values hidden (nothing re-run).
- 2026-12-11: readability pass of the project page, from the owner's review of the live page (changelog, N6.1,
  2026-12-11 entries). Tests first in `tests/test_n61_page.py`, each failing before its change: metric labels quoted
  (a comma in an unquoted flow mapping had dropped each qualifier, so "0.59%" read without "(fail)"); the headline is
  the inference p95 under quota-preempt (548.1 ms, from 29,738.175 ms; pass), with both failures kept in metrics and
  evals; no decision or lesson ids, commands or repo paths in rendered fields or the case study; "simulated GPUs" and
  "synthetic trace" said once in the tagline and overview, lowercase after; a reading for a platform owner from the
  published results; plain operational wording for the lost-session lesson; `docs/how-i-built-it.md`; and
  `docs/assets/system-design.svg` from `gcs.diagrams` (the other two SVGs byte-identical). Full suite 1097 passed,
  ruff clean after two implicit string concatenations were fixed, `make site-check` 0, `make diagrams` leaves the tree
  clean. `portfolio add`, `validate` and `story` were run against a scratch copy of the Portfolio Site only
  (`PORTFOLIO_SITE` pointed there): validate ok, story 22/23 (missing only "Datasets (real, linked)": the trace is
  synthetic). Nothing was pushed or published.

- 2026-12-11: page review NOT READY (one blocker): `architecture.svg` and `dataflow.svg` showed decision ids,
  commands, module names and repo paths as visible text. Fixed with plain-word labels, tests first (the new SVG scan
  in `tests/test_n61_page.py` failed on the old diagrams; the diagram-parts test in `tests/test_n61_docs.py` now
  names the plain labels). Minors fixed in the same commit (gang caveat on the inference improvement, "the latest
  fixes", the lost-session learning names its check, the system design's middle column names SLURM, the changelog's
  "first in the Architecture section"). The case study's reproduce commands stay as they are.
- 2026-12-11: diagrams lowercased to "simulated" and "synthetic" (calmer labels), tests first; the new SVG check
  failed on the capitals before the change.

- 2026-12-11: owner's review of the live page: the system design and the architecture diagram looked alike; the
  architecture is for engineers, the system design for a PM or AI architect; the page should be an AI builds card.
  Tests first in `tests/test_n61_views.py` (each failed before its change), one commit per step: system design
  redrawn as the decision view (3c75365), architecture redrawn as the build view "How it is built" (3c7b91b), data
  flow unchanged, kind `case-study` (9bd1b1b; the site's schema and CLI ask nothing more of it than of
  open-source), captions naming the two views (69290cf), the overlap and internals tests (c053382). Overlap of the
  two views' visible content words (Jaccard): 0.124, bound 0.18; the pair before the change scored 0.265. Full suite
  1115 passed, ruff clean, `make site-check` 0, diagrams check 0. Both SVGs rasterised with headless Chrome and
  looked at: no overlap or clipping (one arrow pair crossed the data-store band's title on the first render; the
  title moved). `portfolio add`, `validate` and `story` ran against a scratch copy of the Portfolio Site only:
  add "case-study, shipped", validate ok (14 projects), story 22/23 (missing only "Datasets (real, linked)"), and
  the scratch build lists the page under "AI builds, scored" as an "AI build" card with the Apache-2.0 chip. The
  real site was not edited. Nothing was pushed or published.

## Verification (2026-12-10)
- Fresh verifier, 2026-12-10: PASS, no blockers. Its minors were fixed on 2026-12-11 (56fdd0e, 6388fa6), and the
  owner's go for GitHub Pages through an Actions workflow (2026-12-10) is in cfe7af7.
- GC-06 flipped green. GitHub Pages itself is not enabled from here: the coordinator enables it and checks the page
  loads before the portfolio entry is published.
