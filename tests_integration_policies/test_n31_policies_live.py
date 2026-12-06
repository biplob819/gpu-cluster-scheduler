"""N3.1 live: one SMOKE replay of a slice of synthetic-v1-seed42 under the policy installed on the kind cluster
(`make cluster policy P=<p>`, then `make test-integration-policy P=<p>`). The run goes to a temporary folder, never
to results/, and is labelled SMOKE; it is not a measured result. The checks are the policy's own invariants."""
import json
import os
from pathlib import Path

from gcs import replay

ROOT = Path(__file__).resolve().parents[1]
CLUSTER = os.environ.get("GCS_CLUSTER", "gcs")
POLICY = os.environ.get("GCS_POLICY", "default")
SLICE = os.environ.get("GCS_SLICE", "20:32")


def test_smoke_replay_under_the_installed_policy(tmp_path):
    rc = replay.main(["smoke", "--trace", str(ROOT / "traces" / "synthetic-v1-seed42"), "--policy", POLICY,
                      "--slice", SLICE, "--cluster", CLUSTER, "--results", str(tmp_path / "smoke")])
    assert rc == 0
    [d] = sorted((tmp_path / "smoke" / "raw").iterdir())
    run = json.loads((d / "run.json").read_text())
    s = json.loads((d / "summary.json").read_text())
    jobs = [json.loads(ln) for ln in (d / "jobs.jsonl").read_text().splitlines()]
    events = [json.loads(ln) for ln in (d / "events.jsonl").read_text().splitlines()]
    keys = ("n_jobs", "n_completed", "utilisation", "wait_p95_s", "wait_p95_s_train", "makespan_s",
            "partial_gang_gpu_h", "partial_gang_jobs", "evictions", "preemptions", "lost_gpu_h",
            "fragmentation_mean", "start_overhead_p50_s", "submit_lag_max_s")
    print(json.dumps({"run_id": run["run_id"], "SMOKE": True, **{k: s[k] for k in keys}}, indent=1))
    for j in jobs:
        print(j["job_id"], j["nodes"], "wait", j["wait_s"], "jct", j["jct_s"], "admit", j["admit_s"],
              "partial", j["partial_gang_gpu_s"])
    assert run["run_id"].startswith("smoke-") and "SMOKE" in run["note"] and run["simulated"] is True
    assert not run["timed_out"] and s["n_completed"] == s["n_jobs"]
    if POLICY == "gang":
        # All members of a PodGroup bind in one Volcano session; the binds are separate API calls, so the watch
        # stamps them a few ms apart. Invariant: every gang's binds lie within one schedule period (100 ms wall =
        # 3 trace s at x30). The N2.1 baseline breaks it in 7 of 14 gangs per run (up to 3,458 trace s).
        period_trace_s = 0.1 * run["speedup"]
        binds: dict = {}
        for e in events:
            if e["event"] == "scheduled":
                binds.setdefault(e["job_id"], []).append(e["t_s"])
        spreads = {j: max(v) - min(v) for j, v in binds.items() if len(v) > 1}
        assert spreads, "the slice must hold at least one multi-pod gang"
        assert max(spreads.values()) <= period_trace_s, spreads
        assert s["partial_gang_gpu_h"] <= len(spreads) * 8 * period_trace_s / 3600, s["partial_gang_gpu_h"]
    if POLICY == "timeslice":
        shared = [e for e in events if e["event"] == "scheduled" and e["job_id"] in
                  {j["job_id"] for j in jobs if j["kind"] == "exp" and j["gpus_per_pod"] == 1}]
        assert shared and all(e["node"] == f"{CLUSTER}-worker2" for e in shared)
        assert run["shared"] == f"{CLUSTER}-worker2=2"
    if POLICY == "quota-preempt":
        assert all(j["admit_s"] is not None for j in jobs), "every job went through a Kueue admission"
    if POLICY in ("pack", "spread"):
        assert run["policy_components"].endswith(f"gcs-{POLICY}")
