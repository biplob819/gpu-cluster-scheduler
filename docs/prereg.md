# Pre-registration

Written and committed before the first measured run. Values are filled by the owner; the build does not start measured runs until every threshold below is a number.

- The best policy raises GPU utilisation by at least 10 points over the baseline on the replayed trace.
- p95 wait time for multi-GPU training jobs falls by at least 30% with gang scheduling.
- Inference p95 latency stays under 1000 ms with preemption on.
- Across 3 repeats of the same policy on the same trace, utilisation, p95 wait and inference p95 agree within 5% ((max - min) / median).
- If a threshold fails, the page says so.

Committed on: 2026-12-05 (repeatability line added 2026-12-05, before any measured run) · git SHA of this commit is the prereg reference.
