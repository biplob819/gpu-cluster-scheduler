"""N2.1: the replayer turns trace jobs into Kubernetes Jobs and submits them at compressed arrival times."""
import json
from pathlib import Path
from typing import ClassVar

import pytest
from n21_fake_cluster import FakeCluster

from gcs import cluster, collect, replay, traces
from gcs.traces import TraceJob

ROOT = Path(__file__).resolve().parents[1]
CAP = {n.name: n.gpus for n in cluster.SIM_NODES}  # 4, 4, 8
REPEAT_RULE = ("Across 3 repeats of the same policy on the same trace, utilisation, p95 wait and inference p95 "
               "agree within 5% ((max - min) / median).")


def tj(job_id, kind, gpus_per_pod, gang, submit, duration, service_ms=None):
    return TraceJob(job_id=job_id, kind=kind, team="research-a", queue="training", priority=100,
                    gpus_per_pod=gpus_per_pod, gang_size=gang, submit_s=float(submit), duration_s=float(duration),
                    service_ms=service_ms, source="synthetic", source_ref=None, synthetic=True, simulated=True)


def small_trace(jobs):
    return traces.make_trace("test-trace", jobs, seed=-1, generator="test", params={})


# 8-GPU job fills gcs-worker3; the 2x4 gang takes both 4-GPU nodes; the 5-GPU experiment then waits until the
# 8-GPU job ends; the inference service waits for the gang.
JOBS = [tj("j001-train", "train", 8, 1, 0, 300), tj("j002-train", "train", 4, 2, 60, 600),
        tj("j003-exp", "exp", 5, 1, 90, 120), tj("j004-infer", "infer", 1, 1, 120, 300, service_ms=200.0)]


def test_job_manifest_requests_the_gang_and_its_simulated_gpus():
    m = replay.job_manifest(JOBS[1], run_id="run-1", namespace="ns-1", speedup=30, trace_id="test-trace",
                            synthetic=True)
    assert m["apiVersion"] == "batch/v1" and m["kind"] == "Job"
    assert m["metadata"]["name"] == "j002-train" and m["metadata"]["namespace"] == "ns-1"
    spec = m["spec"]
    assert spec["parallelism"] == spec["completions"] == 2 and spec["backoffLimit"] == 0
    pod = spec["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    [c] = pod["containers"]
    assert c["image"] == replay.IMAGE and c["imagePullPolicy"] == "IfNotPresent"
    assert c["command"] == ["sleep", "20.000"], "600 trace seconds at speedup 30 is 20 real seconds"
    assert c["resources"]["limits"]["nvidia.com/gpu"] == "4"
    labels = spec["template"]["metadata"]["labels"]
    assert labels == m["metadata"]["labels"]
    assert labels["gcs.run-id"] == "run-1" and labels["gcs.job-id"] == "j002-train"
    assert labels["gcs.kind"] == "train" and labels["gcs.team"] == "research-a"
    assert labels["gcs.queue"] == "training" and labels["gcs.priority"] == "100"
    assert labels["gcs.simulated"] == "true" and labels["gcs.synthetic"] == "true"
    # default policy: the default scheduler, no priority class (so no preemption), no other scheduler
    assert "schedulerName" not in pod and "priorityClassName" not in pod and "priority" not in pod


def test_unknown_policy_is_refused():
    with pytest.raises(ValueError, match="policy"):
        replay.job_manifest(JOBS[0], run_id="r", namespace="n", speedup=30, trace_id="t", synthetic=True,
                            policy="volcano")


def test_replay_submits_trace_jobs_at_compressed_times_and_collects_their_events(tmp_path):
    """Contract: every trace job reaches the cluster as a Job at submit_s / speedup after the start, with the
    gang and GPUs it asked for; the collector records each pod's lifecycle and the scheduler's pending reason;
    the run writes ibench-style raw results whose numbers follow from those events."""
    api = FakeCluster(CAP)
    trace = small_trace(JOBS)
    out = replay.replay(api, trace, run_id="run-1", namespace="ns-1", speedup=30)
    assert not out.timed_out
    assert "ns-1" in api.namespaces and api.namespaces["ns-1"]["gcs.simulated"] == "true"
    t0 = out.t0
    sent = [(round(t - t0, 6), ns, b["metadata"]["name"]) for t, ns, b in api.jobs]
    assert sent == [(j.submit_s / 30, "ns-1", j.job_id) for j in JOBS]
    bodies = {b["metadata"]["name"]: b for _, _, b in api.jobs}
    for j in JOBS:
        b = bodies[j.job_id]
        assert b["spec"]["parallelism"] == j.gang_size
        [c] = b["spec"]["template"]["spec"]["containers"]
        assert c["resources"]["limits"]["nvidia.com/gpu"] == str(j.gpus_per_pod)
        assert c["command"] == ["sleep", f"{j.duration_s / 30:.3f}"], "durations are compressed like arrivals"
    assert api.watching is None, "the watch is stopped when the run ends"
    by_pod = {}
    for e in out.events:
        by_pod.setdefault((e["job_id"], e["pod"]), []).append(e)
    submits = [e for e in out.events if e["event"] == "submit"]
    assert [(e["job_id"], e["t_s"]) for e in submits] == [(j.job_id, pytest.approx(j.submit_s)) for j in JOBS]
    pods = {k: v for k, v in by_pod.items() if k[1] is not None}
    assert len(pods) == sum(j.gang_size for j in JOBS)
    duration = {j.job_id: j.duration_s for j in JOBS}
    for (job_id, _), evs in pods.items():
        kinds = [e["event"] for e in evs if e["event"] != "pending"]
        assert kinds == ["created", "scheduled", "started", "finished"], kinds
        assert [e["t_s"] for e in evs] == sorted(e["t_s"] for e in evs)
        assert all(e["t_s"] == pytest.approx(e["t_real_s"] * 30) for e in evs)
        at = {e["event"]: e["t_s"] for e in evs}
        # the pod ran its compressed sleep: the fake ends it 0.2 real s (6 trace s) after the sleep
        assert at["finished"] - at["started"] == pytest.approx(duration[job_id] + 6, abs=0.1)
    exp = by_pod[("j003-exp", "j003-exp-0")]
    pend = [e for e in exp if e["event"] == "pending"]
    assert len(pend) == 1 and "Insufficient nvidia.com/gpu" in pend[0]["detail"]
    sched = next(e for e in exp if e["event"] == "scheduled")
    assert sched["node"] == "gcs-worker3"
    big_end = next(e for e in by_pod[("j001-train", "j001-train-0")] if e["event"] == "finished")
    assert sched["t_s"] >= big_end["t_s"], "the 5-GPU pod binds only after the 8-GPU pod frees gcs-worker3"

    run = replay.run_record(run_id="run-1", set_id="set", repeat=0, policy="default", trace=trace,
                            trace_sha256="0" * 64, speedup=30, cluster="gcs", capacities=CAP,
                            provenance=PROV, outcome=out)
    d = collect.write_run(tmp_path, run, out.events, trace, CAP)
    back = collect.read_run(d)
    jobs = {j["job_id"]: j for j in back["jobs"]}
    assert all(j["completed"] for j in jobs.values())
    assert jobs["j003-exp"]["wait_s"] == pytest.approx(sched["t_s"] - submits[2]["t_s"], abs=1e-3)
    assert back["summary"]["n_completed"] == 4 and back["run"]["speedup"] == 30


PROV = {"git_sha": "abc", "git_dirty": False, "k8s_version": "v1.37.0", "prereg_sha": "def",
        "started_at": "2026-12-06T00:00:00Z"}


def test_replay_times_out_when_a_job_can_never_fit():
    api = FakeCluster({"only": 2})
    out = replay.replay(api, small_trace([tj("j001-exp", "exp", 4, 1, 0, 30)]), run_id="r", namespace="n",
                        speedup=30, timeout_s=5)
    assert out.timed_out
    assert [e["event"] for e in out.events] == ["submit", "created", "pending"]


def test_default_timeout_covers_running_every_job_one_after_another():
    t = small_trace(JOBS)
    assert replay.default_timeout_s(t, 30) == pytest.approx(2 * (120 + 300 + 600 + 120 + 300) / 30 + 60)


def write_prereg(root, text):
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "prereg.md").write_text(text)


def test_prereg_must_be_filled_and_hold_the_repeat_rule(tmp_path):
    assert replay.prereg_problems(ROOT) == []
    write_prereg(tmp_path, "- utilisation up by at least [X] points.\n- " + REPEAT_RULE + "\n")
    assert replay.prereg_problems(tmp_path)
    write_prereg(tmp_path, "- utilisation up by at least 10 points.\n")
    assert any("3 repeats" in p for p in replay.prereg_problems(tmp_path))
    write_prereg(tmp_path, "- utilisation up by at least 10 points.\n- " + REPEAT_RULE + "\n")
    assert replay.prereg_problems(tmp_path) == []


def test_run_set_refuses_before_touching_the_cluster_without_prereg(tmp_path):
    write_prereg(tmp_path, "- p95 wait falls by ___ with gang scheduling.\n")

    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"the cluster was touched ({name}) before the prereg check")

    with pytest.raises(replay.ReplayError, match="prereg"):
        replay.run_set(Untouchable(), small_trace(JOBS), trace_sha256="0" * 64, policy="default", speedup=30,
                       repeats=3, results_dir=tmp_path / "results", root=tmp_path, cluster="gcs",
                       capacities=CAP, provenance=PROV)


def test_run_set_refuses_a_busy_cluster(tmp_path):
    api = FakeCluster(CAP)
    api.allocated_gpus = lambda: 2
    with pytest.raises(replay.ReplayError, match="allocated"):
        replay.run_set(api, small_trace(JOBS), trace_sha256="0" * 64, policy="default", speedup=30, repeats=1,
                       results_dir=tmp_path / "results", root=ROOT, cluster="gcs", capacities=CAP,
                       provenance=PROV)


def test_run_set_runs_each_repeat_in_a_fresh_namespace_and_summarises(tmp_path):
    api = FakeCluster(CAP)
    dirs = replay.run_set(api, small_trace(JOBS), trace_sha256="0" * 64, policy="default", speedup=30, repeats=3,
                          results_dir=tmp_path / "results", root=ROOT, cluster="gcs", capacities=CAP,
                          provenance=PROV, set_id="20261206T000000Z")
    runs = [json.loads((d / "run.json").read_text()) for d in dirs]
    assert [r["repeat"] for r in runs] == [0, 1, 2]
    assert {r["set_id"] for r in runs} == {"20261206T000000Z"}
    assert [r["run_id"] for r in runs] == [f"default-test-trace-20261206T000000Z-r{i}" for i in range(3)]
    namespaces = [r["namespace"] for r in runs]
    assert len(set(namespaces)) == 3 and api.deleted == namespaces
    s = json.loads((tmp_path / "results" / "summaries" / "default-test-trace-20261206T000000Z.json").read_text())
    assert s["runs"] == [r["run_id"] for r in runs]
    has_infer = any(j.kind == "infer" for j in small_trace(JOBS).jobs)
    assert set(s["repeatability"]) == {"utilisation", "wait_p95_s", "wait_p95_s_train"} | (
        {"inference_p95_ms"} if has_infer else set()), "D-19 approved: inference p95 counts where there is inference"
    assert s["simulated"] is True and s["synthetic"] is True
    assert ("inference_p95_ms" in s["not_evaluable"]) is not has_infer
    manifest = json.loads((tmp_path / "results" / "manifest.json").read_text())
    assert manifest["runs"] == sorted(r["run_id"] for r in runs)


def test_cli_parses_the_make_replay_arguments(monkeypatch):
    seen = {}
    monkeypatch.setattr(replay, "cli_run", lambda args: seen.update(vars(args)) or 0)
    assert replay.main(["run", "--trace", "traces/synthetic-v1-seed42", "--policy", "default", "--speedup", "30",
                        "--repeats", "3", "--cluster", "foo"]) == 0
    assert seen["trace"] == "traces/synthetic-v1-seed42" and seen["speedup"] == 30.0 and seen["repeats"] == 3
    assert seen["cluster"] == "foo" and seen["results"] == "results"


class StubKube:
    """Stands in for gcs.kube.KubeCluster in cli_run: advertises `caps`."""
    caps: ClassVar[dict[str, int]] = dict(CAP)

    def __init__(self, cluster):
        self.cluster = cluster

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def node_capacities(self):
        return dict(StubKube.caps)


def test_cli_run_refuses_a_dirty_tree_and_a_cluster_with_the_wrong_gpus(monkeypatch, capsys):
    from gcs import kube
    calls = []
    dirty = {"value": True}
    monkeypatch.setattr(kube, "KubeCluster", StubKube)
    monkeypatch.setattr(replay, "run_set", lambda *a, **k: calls.append(k))
    monkeypatch.setattr(replay, "provenance", lambda api, root: {**PROV, "git_dirty": dirty["value"]})
    argv = ["run", "--trace", str(ROOT / "traces" / "synthetic-v1-seed42"), "--cluster", "gcs"]
    assert replay.main(argv) == 2 and calls == []
    assert "uncommitted" in capsys.readouterr().err
    assert replay.main(argv + ["--allow-dirty"]) == 0 and len(calls) == 1
    dirty["value"] = False
    StubKube.caps = {**CAP, "gcs-worker3": 4}
    try:
        assert replay.main(argv) == 2 and len(calls) == 1
        assert "expected" in capsys.readouterr().err
    finally:
        StubKube.caps = dict(CAP)
    assert replay.main(argv) == 0 and len(calls) == 2
    assert calls[-1]["capacities"] == CAP and calls[-1]["provenance"]["git_dirty"] is False
