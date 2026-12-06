"""N3.1: the replayer under each policy (objects per job, namespace objects, the Workload watch, re-run victims) and
run_set's refusals between repeats (D-20). The cluster is a fake on a fake clock."""
import json
from pathlib import Path

import pytest
from n31_fake_cluster import PolicyFakeCluster

from gcs import cluster, collect, metrics, policies, replay, traces
from gcs.traces import TraceJob

ROOT = Path(__file__).resolve().parents[1]
CAP = {n.name: n.gpus for n in cluster.SIM_NODES}
PROV = {"git_sha": "abc", "git_dirty": False, "k8s_version": "v1.37.0", "prereg_sha": "def",
        "started_at": "2026-12-06T00:00:00Z", "host_loadavg": "1.00 1.00 1.00"}
CLEAN = {"podgroups": 0, "workloads": 0, "volcano_queues": [{"name": "default", "status": {}}],
         "cluster_queues": [{"name": f"cq-{t}", "status": {}} for t in policies.KUEUE_QUOTAS]}


def tj(job_id, kind, gpus_per_pod, gang, submit, duration, team="research-a", priority=100, service_ms=None):
    queue = {"train": "training", "infer": "inference", "exp": "experiments"}[kind]
    return TraceJob(job_id=job_id, kind=kind, team=team, queue=queue, priority=priority, gpus_per_pod=gpus_per_pod,
                    gang_size=gang, submit_s=float(submit), duration_s=float(duration), service_ms=service_ms,
                    source="synthetic", source_ref=None, synthetic=True, simulated=True)


JOBS = [tj("j001-train", "train", 4, 2, 0, 300), tj("j002-exp", "exp", 1, 1, 30, 120, "product", 10),
        tj("j003-infer", "infer", 1, 1, 60, 300, "product", 1000, 200.0)]
TRACE = traces.make_trace("test-trace", JOBS, seed=-1, generator="test", params={})


def resources(policy):
    return policies.expected_resources(policy, "gcs")


def test_gang_replay_creates_each_podgroup_before_its_job():
    api = PolicyFakeCluster(CAP)
    out = replay.replay(api, TRACE, run_id="r", namespace="ns", speedup=30, policy="gang")
    assert not out.timed_out
    creates = [c for c in api.calls if c.startswith("create")]
    assert creates == ["create PodGroup j001-train", "create Job j001-train", "create PodGroup j002-exp",
                       "create Job j002-exp", "create PodGroup j003-infer", "create Job j003-infer"]
    assert api.watch_workloads is False


def test_quota_preempt_creates_local_queues_first_watches_workloads_and_waits_for_re_run_victims():
    """Contract: the Job evicted 2 real s after creation re-runs on new pods; the replay ends only when the
    replacements finish, and the run records the admissions, the eviction and the lost GPU time."""
    api = PolicyFakeCluster(CAP, evict_at={"j001-train": 2.0})
    out = replay.replay(api, TRACE, run_id="r", namespace="ns", speedup=30, policy="quota-preempt")
    assert not out.timed_out
    first_job = api.calls.index("create Job j001-train")
    assert api.calls[:4] == ["create LocalQueue lq-product", "create LocalQueue lq-research-a",
                             "create LocalQueue lq-research-b", "start_watch"]
    assert first_job == 4 and api.watch_workloads is True
    kinds = [(e["job_id"], e["event"]) for e in out.events if e["pod"] is None]
    assert ("j001-train", "evicted") in kinds
    assert kinds.count(("j001-train", "admitted")) == 2
    finished = [e for e in out.events if e["event"] == "finished" and e["job_id"] == "j001-train"]
    assert sorted(e["pod"] for e in finished) == ["j001-train-r0", "j001-train-r1"]
    d = metrics.derive(out.events, list(TRACE.jobs), CAP)
    j = {r["job_id"]: r for r in d.jobs}
    assert j["j001-train"]["completed"] and j["j001-train"]["admit_s"] is not None
    assert d.summary["evictions"] == 1 and d.summary["lost_gpu_h"] > 0
    assert d.summary["n_completed"] == 3


def test_without_re_runs_an_evicted_job_ends_the_replay_early():
    """The N2.1 rule (an ended pod ends the job) is kept for the policies that never re-run a victim."""
    api = PolicyFakeCluster(CAP, evict_at={"j001-train": 2.0})
    out = replay.replay(api, TRACE, run_id="r", namespace="ns", speedup=30, policy="default")
    assert not any(e["event"] == "finished" and e["job_id"] == "j001-train" for e in out.events)


def test_timeslice_jobs_request_the_shared_resource_and_the_run_records_the_shared_node(tmp_path):
    jobs = [tj("j001-exp", "exp", 1, 1, 0, 120, priority=10), tj("j002-exp", "exp", 2, 1, 0, 120, priority=10)]
    trace = traces.make_trace("ts", jobs, seed=-1, generator="test", params={})
    api = PolicyFakeCluster(CAP, resources=resources("timeslice"), state=CLEAN)
    [d] = replay.run_set(api, trace, trace_sha256="0" * 64, policy="timeslice", speedup=30, repeats=1,
                         results_dir=tmp_path / "results", root=ROOT, cluster="gcs", capacities=CAP,
                         provenance=PROV, set_id="s")
    limits = {b["metadata"]["name"]: b["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
              for _, _, b in api.jobs}
    assert limits["j001-exp"]["nvidia.com/gpu.shared"] == "1" and "nvidia.com/gpu" not in limits["j001-exp"]
    assert limits["j002-exp"]["nvidia.com/gpu"] == "2"
    run = json.loads((d / "run.json").read_text())
    assert run["shared"] == "gcs-worker2=2" and run["policy"] == "timeslice"
    assert run["policy_components"] == ("time-sliced gcs-worker2: 12 dedicated GPUs plus 8 time-shared slots on 4 "
                                        "GPUs (2 per GPU, simulated)")
    collect.read_run(d)


def run_set(api, tmp_path, policy, repeats=1, **kw):
    return replay.run_set(api, TRACE, trace_sha256="0" * 64, policy=policy, speedup=30, repeats=repeats,
                          results_dir=tmp_path / "results", root=ROOT, cluster="gcs", capacities=CAP,
                          provenance=PROV, set_id="s", **kw)


def test_run_set_checks_resets_and_restarts_before_every_repeat(tmp_path):
    api = PolicyFakeCluster(CAP, resources=resources("gang"), state=CLEAN)
    dirs = run_set(api, tmp_path, "gang", repeats=2)
    assert len(dirs) == 2
    seq = [c for c in api.calls if c in ("policy_state", "restart", "start_watch")]
    assert seq == ["policy_state", "restart", "start_watch"] * 2, "check, then restart, then replay"
    run = json.loads((dirs[0] / "run.json").read_text())
    assert run["policy_components"] == "volcano v1.16.1" and "shared" not in run


def test_run_set_refuses_a_cluster_whose_resources_are_not_the_policys(tmp_path):
    api = PolicyFakeCluster(CAP, resources=resources("default"), state=CLEAN)
    with pytest.raises(replay.ReplayError, match="advertises"):
        run_set(api, tmp_path, "timeslice")
    assert "restart" not in api.calls and api.jobs == []


@pytest.mark.parametrize(("policy", "state"), [
    ("gang", {**CLEAN, "podgroups": 2}),
    ("quota-preempt", {**CLEAN, "workloads": 1}),
    ("quota-preempt", {**CLEAN, "cluster_queues": [{"name": "cq-product", "status": {"admittedWorkloads": 1}},
                                                   *CLEAN["cluster_queues"][1:]]}),
])
def test_run_set_refuses_leftover_policy_state(tmp_path, policy, state):
    api = PolicyFakeCluster(CAP, resources=resources(policy), state=state)
    with pytest.raises(replay.ReplayError, match="state"):
        run_set(api, tmp_path, policy)
    assert "restart" not in api.calls and api.jobs == []


def test_run_set_refuses_a_busy_cluster_before_the_policy_checks(tmp_path):
    api = PolicyFakeCluster(CAP, resources=resources("gang"), state=CLEAN)
    api.allocated_gpus = lambda: 1
    with pytest.raises(replay.ReplayError, match="allocated"):
        run_set(api, tmp_path, "gang")
    assert "policy_state" not in api.calls


def test_smoke_runs_are_labelled_and_never_written_under_results(tmp_path, monkeypatch):
    # a stand-in root, so that a broken guard writes into tmp_path, never into the repo's results/ (a mutation run
    # of this guard once did)
    monkeypatch.setattr(replay, "prereg_problems", lambda root: [])
    fake_root = tmp_path / "repo"
    api = PolicyFakeCluster(CAP, resources=resources("pack"), state=CLEAN)
    for under in (fake_root / "results", fake_root / "results" / "scratch"):
        with pytest.raises(replay.ReplayError, match="smoke"):
            replay.run_set(api, TRACE, trace_sha256="0" * 64, policy="pack", speedup=30, repeats=1,
                           results_dir=under, root=fake_root, cluster="gcs", capacities=CAP, provenance=PROV,
                           set_id="s", smoke=True)
    assert api.jobs == [] and not (fake_root / "results").exists()
    [d] = run_set(api, tmp_path, "pack", smoke=True)
    run = json.loads((d / "run.json").read_text())
    assert run["run_id"].startswith("smoke-pack-") and "SMOKE" in run["note"]


def test_a_slice_of_the_trace_keeps_jobs_and_shifts_arrivals():
    t = traces.read_trace(ROOT / "traces" / "synthetic-v1-seed42")
    s = traces.slice_jobs(t, 20, 32)
    assert s.meta["trace_id"] == "slice20-32", "short: the run_id is a label value (63 chars at most)"
    assert json.loads(s.meta["params"])["parent"] == "synthetic-v1-seed42"
    assert [j.job_id for j in s.jobs] == [j.job_id for j in t.jobs[20:32]]
    assert s.jobs[0].submit_s == 0
    assert [round(j.submit_s, 1) for j in s.jobs] == [round(j.submit_s - t.jobs[20].submit_s, 1) for j in t.jobs[20:32]]
    assert s.meta["synthetic"] and "slice" in s.meta["note"]


def test_cli_run_checks_the_policys_resources(monkeypatch, capsys):
    from gcs import kube
    calls = []

    class Stub:
        res = resources("default")

        def __init__(self, cluster):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def node_capacities(self):
            return dict(CAP)

        def node_resources(self):
            return Stub.res

    monkeypatch.setattr(kube, "KubeCluster", Stub)
    monkeypatch.setattr(replay, "run_set", lambda *a, **k: calls.append(k))
    monkeypatch.setattr(replay, "provenance", lambda api, root: PROV)
    argv = ["run", "--trace", str(ROOT / "traces" / "synthetic-v1-seed42"), "--policy", "timeslice"]
    assert replay.main(argv) == 2 and "timeslice" in capsys.readouterr().err and calls == []
    Stub.res = resources("timeslice")
    assert replay.main(argv) == 0 and calls[-1]["policy"] == "timeslice" and calls[-1]["capacities"] == CAP


def test_a_run_id_too_long_for_a_label_value_is_refused_before_the_cluster(tmp_path):
    """The run_id is the gcs.run-id label value (Kubernetes: at most 63 characters). A smoke of the longest policy
    name once failed with HTTP 422 after the cluster checks; refuse it up front instead."""
    long = traces.make_trace("x" * 40, list(TRACE.jobs), seed=1, generator="t", params={}, note=TRACE.meta["note"])
    api = PolicyFakeCluster(CAP, resources=resources("quota-preempt"), state=CLEAN)
    with pytest.raises(replay.ReplayError, match="63"):
        replay.run_set(api, long, trace_sha256="0" * 64, policy="quota-preempt", speedup=30, repeats=1,
                       results_dir=tmp_path, root=ROOT, cluster="gcs", capacities=CAP, provenance=PROV,
                       set_id="20261206T122718Z", smoke=True)
    assert api.calls == [] and api.jobs == []
    longest = f"smoke-quota-preempt-{traces.slice_jobs(traces.read_trace(ROOT / 'traces' / 'synthetic-v1-seed42'), 10, 40).meta['trace_id']}-20261206T122718Z-r2"
    assert len(longest) <= 63 and len("quota-preempt-synthetic-v1-seed42-20261206T122718Z-r2") <= 63
