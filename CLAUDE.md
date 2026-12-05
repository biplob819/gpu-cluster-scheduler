# CLAUDE.md: project constitution

<!-- Build Harness template. Keep it short: rules the agent must follow on every task, each one testable. -->

**Project:** GPU Cluster Scheduler
**Owner:** Biplob Chakraborty

## Non-negotiable rules

1. Every capability is built node by node: `python3 harness/node_start.py <node>` must say GO before work starts, and `python3 harness/node_converge.py <node>` must PASS before a row flips green.
2. Write the failing test first. A row is green only when every proof dimension cites a real, unskipped test (or `n/a:<reason>` where allowed).
3. Never bypass a gate: no `--no-verify`, no skipped tests to get green, no weakened assertions.
4. Before deciding anything, search `docs/decisions.md` for the topic. A recorded decision binds you; cite its number.
5. Every mistake that reaches review becomes a lesson in `docs/lessons.md`, and, when it can be checked mechanically, a new gate.
6. Never push, merge or touch production, money, credentials or anyone's data without the owner's explicit go.

## Roles

- **builder** builds one node at a time and hands off; never audits its own work.
- **verifier** tries to refute every claim and finding, from a fresh start.
- **engineering-manager** decides the engineering calls the builder or verifier escalate, and records them.
- **The owner** decides scope, anything irreversible, and anything external.

## Where things live

| What | Where |
| --- | --- |
| Build graph (nodes, dependencies) | `docs/graph/graph.md` |
| Capability ledger (status, proofs) | `docs/graph/catalog.tsv` |
| Node specs | `specs/<node>-<slug>/` (spec, criteria, tasks, RUN-STATE) |
| Decisions | `docs/decisions.md` |
| Lessons | `docs/lessons.md` |
| Standing principles (re-read every turn) | `docs/standing-principles.md` |
| Command gates | `harness/gates.tsv` |

## Project rules (gpu-cluster-scheduler)

- Source of truth for what to build: `GPU Cluster Scheduler PRD.md` and `GPU Cluster Scheduler Tech Spec.md`. The build graph mirrors the Tech Spec milestones.
- **Prereg first.** No measured run before `docs/prereg.md` has the owner's thresholds committed. Publish results whether they pass or fail.
- **Every number traces to `results/`.** README, dashboard and docs quote only numbers in committed results files, with the run IDs behind them.
- **Honest scale.** Single node, 1-2 small GPUs, synthetic load. Never imply production or hyperscaler scale. Anything simulated says "simulated" in the data (`simulated: true`), the dashboard and the README.
- **Compute.** Free tiers first (Kaggle, Colab, build.nvidia.com free credits). Paid GPU time only within the cap in the PRD and only after the owner's go; log every session in `docs/compute-log.md`.
- **Licences on day one.** Check every model's and dataset's licence before downloading; record it in DATA_CARD.md. Never commit weights.
- **Secrets.** API keys come from the environment (`.env`, gitignored). Never print or commit them.
- **Public repo.** No employer, job application or interview context anywhere in this repo.
- **Deliverables** (same as the owner's other projects): README with walkthrough GIF and dashboard link, PRD, Tech Spec, changelog.md, DATA_CARD.md, SECURITY.md, CONTRIBUTING.md, CODE_OF_CONDUCT.md, portfolio.yml (built / cut / later with sources), docs/prereg.md, docs/decisions.md, docs/lessons.md, docs/compute-log.md, docs/case-study.md, docs/how-i-built-it.md, docs/walkthrough.md + docs/assets/walkthrough.gif, docs/assets/architecture.svg and dataflow.svg, a Pages dashboard at https://biplob819.github.io/gpu-cluster-scheduler/.
- **Owner-written decisions.** The items under "Owner-written decisions" in `docs/decisions.md` are written by the owner himself. Never draft them; provide the evidence (results, links) he needs.
- Shared code (load generator, result schemas, dashboard components) comes from `ibench` in biplob819/inference-bench, pinned to a git tag. Never copy it in; bump the pin.
