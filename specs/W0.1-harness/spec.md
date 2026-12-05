# W0.1: Repository, harness and prereg

## Problem
Measured results are only credible if the thresholds were fixed before the runs and every number traces to a committed file. Without a gated repo, a build can measure first and decide what "good" means afterwards.

## Scope
Delivers: Build Harness with passing self-tests, CI (ruff + pytest), the PRD and Tech Spec, licence, data card, compute log, and docs/prereg.md with the owner's thresholds. Does not deliver any product code or measured run.

## Design
A pytest test reads docs/prereg.md and fails while any placeholder like [X] remains, so the first measured-run node cannot converge before the owner fills the thresholds. Rejected alternative: a checklist in the README, which nothing enforces.
