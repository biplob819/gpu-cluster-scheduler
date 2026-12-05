# Decisions

<!-- One entry per decision, newest last. Read the last entry for the next number; never reuse one. -->

## D-1: Use Build Harness for this repository

**Date:** 2026-12-05 · **Decided by:** owner

**Context:** Agents repeat mistakes and drift without gates and memory.
**Decision:** Build node by node behind `node_start.py` and `node_converge.py`; record decisions here and lessons in `docs/lessons.md`.
**Strongest argument against:** The ceremony slows the first week.
**Why it loses:** Each gate is written once and then runs for free on every node.
**Reopen if:** The gates cost more time than the defects they catch.

## Owner-written decisions

The owner writes these entries himself, in his own words, once the evidence exists. Build sessions leave them alone and never draft them.

- [ ] why gang scheduling matters for multi-GPU training
- [ ] packing vs spreading, and when each wins
- [ ] time-slicing vs MIG: isolation, latency and utilisation trade-offs
- [ ] how quotas and preemption protect inference latency
- [ ] what SLURM does better and worse than Kubernetes for this workload
- [ ] what broke in the real driver/CUDA setup and how you fixed it
- [ ] what changes at 1,000 GPUs across racks.
