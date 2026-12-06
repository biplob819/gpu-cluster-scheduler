# N3.1 tasks

1. Spec, criteria, tasks; `node_start.py N3.1 --mark-building`; D-18 (owner) and D-19..D-21 (builder proposals).
2. Failing tests first: policy objects per policy, vendor pins, reset refusals (one per check), metric extensions
   (attempts, job events, lost work, shared GPUs) reducing to N2.1, the latency model on hand-made events, the
   prereg verdicts on hand-made summaries, collector for Workload events and replaced pods.
3. Build `gcs.policies`, `gcs.latency`, `gcs.verdicts`; replayer, collector, kube client, metrics changes; manifests
   and `make policy`.
4. Live smoke on colima-gcs: each policy on a short slice of the trace, labelled smoke, not written to results/.
5. STOP: report the latency model, the prereg wording and the smoke results to the engineering manager.
6. After approval: switch the model on, `make report --rederive`, commit code; 3 repeats per policy on that commit;
   `make report`; commit results, compute log, README, changelog; mutation checks; `node_converge.py N3.1`;
   delete the cluster; hand off to the verifier (row stays `building`).
