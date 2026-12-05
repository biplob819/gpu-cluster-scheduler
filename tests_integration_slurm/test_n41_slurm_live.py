"""N4.1 integration: the SLURM cluster from `make slurm-up` and a short replay on it.

Run with `make test-integration-slurm`. Not collected by the normal suite (D-3, D-12); without the cluster it fails.
"""
import json

from gcs import metrics, slurm, traces
from gcs.traces import TraceJob

SPEEDUP = 30


def tj(job_id, kind, gpus_per_pod, gang, submit, duration):
    queue, prio = {"train": ("training", 100), "exp": ("experiments", 10)}[kind]
    return TraceJob(job_id=job_id, kind=kind, team="it", queue=queue, priority=prio, gpus_per_pod=gpus_per_pod,
                    gang_size=gang, submit_s=float(submit), duration_s=float(duration), service_ms=None,
                    source="synthetic", source_ref=None, synthetic=True, simulated=True)


# 8 GPUs fill c3; the 2x4 gang fills c1 + c2; the 5-GPU job waits for c3; the 2x1 gang waits for any 2 GPUs.
JOBS = [tj("i001-train", "train", 8, 1, 0, 150), tj("i002-train", "train", 4, 2, 15, 180),
        tj("i003-exp", "exp", 5, 1, 30, 60), tj("i004-train", "train", 1, 2, 60, 90)]


def test_cluster_advertises_the_simulated_gpu_mix():
    api = slurm.SlurmCluster()
    assert api.capacities() == {n.name: n.gpus for n in slurm.slurm_nodes()}
    assert api.version() == f"slurm-wlm {slurm.SLURM_VERSION}"  # Debian names the package slurm-wlm
    assert api.busy() == 0


def test_replay_runs_a_trace_on_the_live_slurm_cluster():
    trace = traces.make_trace("it-slurm", JOBS, seed=-1, generator="integration", params={})
    api = slurm.SlurmCluster()
    plan = slurm.make_plan(trace, SPEEDUP)
    obs = api.run_agent(plan)
    conv = slurm.to_events(obs, trace, SPEEDUP)
    caps = api.capacities()
    d = metrics.derive(conv.events, list(trace.jobs), caps)
    print(json.dumps({k: d.summary[k] for k in ("utilisation", "wait_p50_s", "wait_p95_s", "makespan_s",
                                                "fragmentation_mean", "partial_gang_gpu_h",
                                                "start_overhead_p50_s", "submit_lag_max_s")}, indent=1))
    jobs = {r["job_id"]: r for r in d.jobs}
    for r in d.jobs:
        print(r["job_id"], r["nodes"], "wait", r["wait_s"], "jct", r["jct_s"])
    assert not conv.timed_out and all(r["completed"] for r in d.jobs)
    assert jobs["i001-train"]["nodes"] == "c3" and jobs["i002-train"]["nodes"] == "c1,c2"
    assert jobs["i003-exp"]["nodes"] == "c3" and jobs["i003-exp"]["bind_s"] >= jobs["i001-train"]["end_s"] - 1
    assert d.summary["partial_gang_gpu_h"] == 0.0
    assert d.summary["submit_lag_max_s"] < 3.0, "sbatch at submit_s / speedup, within 0.1 s real"
    dev = slurm.jobcomp_deviation(api.jobcomp(set(conv.slurm_ids.values())), conv)
    print("jobcomp max deviation (s):", dev)
    assert dev <= 1.5
