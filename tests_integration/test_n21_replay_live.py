"""N2.1 integration: replay a small trace on the live kind cluster from `make cluster images`.

Run with `make test-integration`. Not collected by the normal suite (D-3); without a cluster it fails.
"""
import json
import os

from gcs import collect, replay, traces
from gcs.cluster import DEFAULT_CLUSTER, sim_nodes
from gcs.kube import KubeCluster
from gcs.traces import TraceJob

CLUSTER = os.environ.get("GCS_CLUSTER", DEFAULT_CLUSTER)
CAP = {n.name: n.gpus for n in sim_nodes(CLUSTER)}
BIG = next(n for n, g in CAP.items() if g == 8)
SPEEDUP = 30


def tj(job_id, kind, gpus_per_pod, gang, submit, duration):
    return TraceJob(job_id=job_id, kind=kind, team="it", queue="it", priority=0, gpus_per_pod=gpus_per_pod,
                    gang_size=gang, submit_s=float(submit), duration_s=float(duration),
                    service_ms=200.0 if kind == "infer" else None, source="synthetic", source_ref=None,
                    synthetic=True, simulated=True)


# 8 GPUs fill the big node; the 2x4 gang fills both small nodes; the 5-GPU job must wait for the big node; the
# 2x6 gang can never place both pods at once on this cluster, so the default scheduler starts it partially.
JOBS = [tj("j001-train", "train", 8, 1, 0, 150), tj("j002-train", "train", 4, 2, 15, 180),
        tj("j003-exp", "exp", 5, 1, 30, 60), tj("j004-infer", "infer", 1, 1, 45, 90),
        tj("j005-train", "train", 6, 2, 60, 90)]


def test_replay_runs_a_trace_on_the_live_cluster(tmp_path):
    trace = traces.make_trace("it-live", JOBS, seed=-1, generator="integration", params={})
    with KubeCluster(CLUSTER) as api:
        assert api.allocated_gpus() == 0, "another run is holding simulated GPUs"
        assert api.node_capacities() == CAP
        ns = "gcs-it-replay"
        try:
            out = replay.replay(api, trace, run_id="it-live-r0", namespace=ns, speedup=SPEEDUP, timeout_s=240)
        finally:
            api.delete_namespace(ns)
        prov = replay.provenance(api)
    assert not out.timed_out
    run = replay.run_record(run_id="it-live-r0", set_id="it", repeat=0, policy="default", trace=trace,
                            trace_sha256="0" * 64, speedup=SPEEDUP, cluster=CLUSTER, capacities=CAP,
                            provenance=prov, outcome=out)
    d = collect.write_run(tmp_path, run, out.events, trace, CAP)
    back = collect.read_run(d)
    jobs = {j["job_id"]: j for j in back["jobs"]}
    s = back["summary"]
    print(json.dumps({k: s[k] for k in ("utilisation", "wait_p50_s", "wait_p95_s", "makespan_s",
                                        "fragmentation_mean", "partial_gang_gpu_h", "start_overhead_p50_s",
                                        "submit_lag_max_s")}, indent=1))
    for j in back["jobs"]:
        print(j["job_id"], j["nodes"], "wait", j["wait_s"], "jct", j["jct_s"], "partial", j["partial_gang_gpu_s"])
    assert all(j["completed"] for j in back["jobs"]), back["jobs"]
    assert jobs["j001-train"]["nodes"] == BIG
    assert jobs["j003-exp"]["nodes"] == BIG and jobs["j003-exp"]["bind_s"] >= jobs["j001-train"]["end_s"]
    assert "Insufficient nvidia.com/gpu" in jobs["j003-exp"]["pending_reasons"]
    assert jobs["j005-train"]["partial_gang_gpu_s"] > 0, "default scheduling started the 2x6 gang partially"
    assert s["partial_gang_jobs"] >= 1
    for r in back["nodes"]:
        assert 0 <= r["gpus_allocated"] <= r["gpus_total"] == CAP[r["node"]]
    assert s["submit_lag_max_s"] < 5, "the replayer submits on time (trace seconds)"
    assert 0 < s["utilisation"] <= 1
    assert all(e["simulated"] and e["synthetic"] for e in back["events"])
