"""N2.1: the collector turns pod watch events into per-pod events and writes ibench-style raw results."""
import json
from pathlib import Path

import pytest
from ibench.results import check_raw_row
from n21_fake_cluster import FakeCluster

from gcs import cluster, collect, replay, traces

ROOT = Path(__file__).resolve().parents[1]
CAP = {n.name: n.gpus for n in cluster.SIM_NODES}
MSG = "0/4 nodes are available: 1 node(s) had untolerated taint(s), 3 Insufficient nvidia.com/gpu."


def pod(name="j1-abc", job="j1", phase="Pending", node=None, conditions=(), states=(), gpus=2, uid="u1"):
    return {"metadata": {"name": name, "uid": uid, "labels": {"gcs.job-id": job}},
            "spec": {**({"nodeName": node} if node else {}),
                     "containers": [{"name": "job", "resources": {"limits": {"nvidia.com/gpu": str(gpus)}}}]},
            "status": {"phase": phase, "conditions": list(conditions),
                       "containerStatuses": [{"name": "job", "state": {s: {}}} for s in states]}}


UNSCHED = {"type": "PodScheduled", "status": "False", "reason": "Unschedulable", "message": MSG}


def test_tracker_turns_watch_events_into_one_event_per_transition():
    t = collect.PodTracker(speedup=10)
    stream = [
        (0.5, "ADDED", pod()),
        (0.6, "MODIFIED", pod(conditions=[UNSCHED])),
        (0.7, "MODIFIED", pod(conditions=[UNSCHED])),                      # same reason again: no new event
        (0.8, "MODIFIED", pod(conditions=[{**UNSCHED, "message": "0/4 nodes are available: other"}])),
        (1.0, "MODIFIED", pod(node="gcs-worker")),
        (1.1, "MODIFIED", pod(node="gcs-worker", states=["waiting"])),
        (1.2, "MODIFIED", pod(node="gcs-worker", phase="Running", states=["running"])),
        (3.0, "MODIFIED", pod(node="gcs-worker", phase="Running", states=["terminated"])),
        (4.0, "MODIFIED", pod(node="gcs-worker", phase="Succeeded", states=["terminated"])),
        (5.0, "MODIFIED", pod(node="gcs-worker", phase="Succeeded", states=["terminated"])),
        (6.0, "DELETED", pod(node="gcs-worker", phase="Succeeded", states=["terminated"])),
    ]
    for ts, typ, obj in stream:
        t.observe(ts, {"type": typ, "object": obj})
    got = [(r["t_real_s"], r["event"], r["node"], r["detail"]) for r in t.rows]
    assert got == [(0.5, "created", None, None), (0.6, "pending", None, MSG),
                   (0.8, "pending", None, "0/4 nodes are available: other"),
                   (1.0, "scheduled", "gcs-worker", None), (1.2, "started", "gcs-worker", None),
                   (4.0, "finished", "gcs-worker", None)]
    assert all(r["t_s"] == pytest.approx(r["t_real_s"] * 10) for r in t.rows)
    assert all(r["job_id"] == "j1" and r["pod"] == "j1-abc" and r["gpus"] == 2 for r in t.rows)
    assert t.done({"j1": 1}) and not t.done({"j1": 2})


def test_tracker_records_failed_deleted_and_preempted_pods():
    t = collect.PodTracker(speedup=1)
    t.observe(1, {"type": "ADDED", "object": pod(uid="a", name="a")})
    t.observe(2, {"type": "MODIFIED", "object": pod(uid="a", name="a", node="n", phase="Failed",
                                                     states=["terminated"])})
    t.observe(1, {"type": "ADDED", "object": pod(uid="b", name="b", node="n", phase="Running", states=["running"])})
    t.observe(3, {"type": "MODIFIED", "object": pod(uid="b", name="b", node="n", phase="Running", states=["running"],
                                                     conditions=[{"type": "DisruptionTarget", "status": "True",
                                                                  "reason": "PreemptionByScheduler"}])})
    t.observe(4, {"type": "DELETED", "object": pod(uid="b", name="b", node="n", phase="Running", states=["running"])})
    ev = [(r["pod"], r["event"]) for r in t.rows]
    assert ("a", "started") in ev and ("a", "failed") in ev
    assert ev[-2:] == [("b", "preempted"), ("b", "deleted")]
    assert ("b", "scheduled") in ev and ("b", "started") in ev, "a pod first seen running is scheduled and started"
    assert t.done({"j1": 2})


def test_tracker_refuses_watch_errors():
    with pytest.raises(collect.CollectError, match="watch"):
        collect.PodTracker(speedup=1).observe(0, {"type": "ERROR", "object": {"message": "too old resource version"}})


def run_once(tmp_path, trace=None, run_id="run-1", **overrides):
    trace = trace or traces.synthetic(3)
    jobs = trace.jobs[:5]
    trace = traces.make_trace(trace.meta["trace_id"], jobs, seed=trace.meta["seed"], generator="t", params={})
    api = FakeCluster(CAP)
    out = replay.replay(api, trace, run_id=run_id, namespace="ns", speedup=60)
    run = replay.run_record(run_id=run_id, set_id="s", repeat=0, policy="default", trace=trace,
                            trace_sha256="0" * 64, speedup=60, cluster="gcs", capacities=CAP,
                            provenance={"git_sha": "a", "git_dirty": False, "k8s_version": "v", "prereg_sha": "p",
                                        "started_at": "2026-12-06T00:00:00Z"}, outcome=out)
    run.update(overrides)
    return collect.write_run(tmp_path, run, out.events, trace, CAP), trace


def test_written_rows_follow_the_ibench_conventions(tmp_path):
    d, _ = run_once(tmp_path)
    assert sorted(p.name for p in d.iterdir()) == ["events.jsonl", "jobs.jsonl", "nodes.jsonl", "run.json",
                                                   "summary.json"]
    run = json.loads((d / "run.json").read_text())
    check_raw_row(run, collect.RUN_FIELDS, "run.json")
    assert run["schema_version"] == collect.RESULTS_SCHEMA and run["ibench_version"] == "0.3.0"  # the ibench pin
    check_raw_row(json.loads((d / "summary.json").read_text()), collect.SUMMARY_FIELDS, "summary.json")
    for name, fields in (("events", collect.EVENT_FIELDS), ("jobs", collect.JOB_FIELDS),
                         ("nodes", collect.NODE_FIELDS)):
        rows = [json.loads(ln) for ln in (d / f"{name}.jsonl").read_text().splitlines()]
        assert rows, name
        for i, r in enumerate(rows):
            check_raw_row(r, fields, f"{name}:{i}")
            assert r["run_id"] == "run-1"
    with pytest.raises(collect.CollectError, match="exists"):
        run_once(tmp_path)


def test_every_synthetic_trace_and_result_says_synthetic_and_simulated(tmp_path):
    """Safety: a synthetic trace, and every row of every result made from one, says synthetic and simulated;
    the writer refuses a run that would drop either flag; the committed results all carry both."""
    t = traces.synthetic(42)
    assert t.meta["synthetic"] and t.meta["simulated"] and all(j.synthetic and j.simulated for j in t.jobs)
    with pytest.raises(traces.TraceError):
        traces.validate_jobs([{**t.jobs[0].to_dict(), "synthetic": False}])
    with pytest.raises(traces.TraceError):
        traces.validate_jobs([{**t.jobs[0].to_dict(), "simulated": False}])
    d, _ = run_once(tmp_path / "ok")
    for f in sorted(d.iterdir()):
        rows = [json.loads(ln) for ln in f.read_text().splitlines()] if f.suffix == ".jsonl" else \
            [json.loads(f.read_text())]
        assert all(r["simulated"] is True and r["synthetic"] is True for r in rows), f.name
    run = json.loads((d / "run.json").read_text())
    assert "SIMULATED" in run["note"] and "SYNTHETIC" in run["note"]
    for bad in ({"synthetic": False}, {"simulated": False}):
        with pytest.raises(collect.CollectError, match="simulated|synthetic"):
            run_once(tmp_path / f"bad-{next(iter(bad))}", **bad)
    # the committed results: every row of every file, and the cross-repeat summaries
    res = ROOT / "results"
    files = sorted((res / "raw").glob("*/*")) + sorted((res / "summaries").glob("*.json"))
    assert len(files) >= 3 * 5 + 1, "the baseline (3 repeats) and its summary are committed"
    for f in files:
        rows = [json.loads(ln) for ln in f.read_text().splitlines()] if f.suffix == ".jsonl" else \
            [json.loads(f.read_text())]
        assert rows and all(r["simulated"] is True and r["synthetic"] is True for r in rows), f
    manifest = json.loads((res / "manifest.json").read_text())
    assert manifest["simulated_runs"] == manifest["runs"] == manifest["synthetic_runs"]


def test_report_re_derives_every_number_and_catches_an_edit(tmp_path):
    d, trace = run_once(tmp_path)
    tdir = traces.write_trace(trace, tmp_path / "traces" / trace.meta["trace_id"])
    run = json.loads((d / "run.json").read_text())
    run["trace_sha256"] = traces.sha256_file(tdir / "jobs.jsonl")
    (d / "run.json").write_text(json.dumps(run, indent=2, sort_keys=True) + "\n")
    m = collect.report(tmp_path, tmp_path / "traces")
    assert m["runs"] == ["run-1"] and set(m["files"]) >= {"raw/run-1/events.jsonl", "raw/run-1/summary.json"}
    s = json.loads((d / "summary.json").read_text())
    s["utilisation"] = round(s["utilisation"] + 0.01, 6)
    (d / "summary.json").write_text(json.dumps(s, indent=2, sort_keys=True) + "\n")
    with pytest.raises(collect.CollectError, match="summary.json.*utilisation"):
        collect.report(tmp_path, tmp_path / "traces")


def test_report_refuses_a_run_whose_trace_changed(tmp_path):
    _, trace = run_once(tmp_path)
    traces.write_trace(trace, tmp_path / "traces" / trace.meta["trace_id"])
    with pytest.raises(collect.CollectError, match="trace_sha256"):
        collect.report(tmp_path, tmp_path / "traces")


def fake_set(values, key="wait_p95_s"):
    """Three runs of one set whose summaries are equal except `key`, which takes `values`."""
    base = {k: 1.0 for k in collect.HEADLINE}
    runs = []
    for i, v in enumerate(values):
        run = {"run_id": f"r{i}", "set_id": "s", "repeat": i, "policy": "default", "trace_id": "t", "speedup": 30,
               "prereg_sha": "p", "simulated": True, "synthetic": True}
        runs.append({"run": run, "summary": {**base, key: v}})
    return runs


BASELINE_VERDICT = "({n} of 3 prereg metrics evaluated; inference p95 not evaluable, D-9)"   # model not applied
APPROVED_VERDICT = "(3 of 3 prereg metrics evaluated)"   # D-19 approved 2026-12-06: inference p95 is the third


def test_set_summary_fails_when_a_metric_spreads_more_than_five_percent():
    ok = collect.set_summary(fake_set([100.0, 104.0, 102.0]))
    assert all(v["within_5pct"] for v in ok["repeatability"].values()) and "inference_p95_ms" in ok["repeatability"]
    assert ok["verdict_status"] == "pass" and ok["verdict"] == "pass " + APPROVED_VERDICT
    bad = collect.set_summary(fake_set([100.0, 106.0, 102.0]))      # (106 - 100) / 102 = 5.9%
    assert bad["repeatability"]["wait_p95_s"]["within_5pct"] is False
    assert bad["verdict_status"] == "fail"
    assert bad["verdict"] == "fail (3 of 3 prereg metrics evaluated; p95 wait outside 5%: 5.88%)", \
        "the verdict names the metric that failed, with its spread"
    infer = collect.set_summary(fake_set([1.0, 1.0, 1.06], key="inference_p95_ms"))
    assert infer["repeatability"]["inference_p95_ms"]["within_5pct"] is False and infer["verdict_status"] == "fail"
    assert infer["verdict"] == "fail (3 of 3 prereg metrics evaluated; inference p95 outside 5%: 6.00%)"
    two = collect.set_summary(fake_set([1.0, 1.06, 1.0], key="utilisation"))
    assert two["verdict"] == "fail (3 of 3 prereg metrics evaluated; utilisation outside 5%: 6.00%)"
    train = collect.set_summary(fake_set([1.0, 1.0, 1.06], key="wait_p95_s_train"))
    assert train["verdict_status"] == "fail"
    two = collect.set_summary(fake_set([100.0, 101.0]))
    assert two["verdict_status"] == "incomplete" and two["verdict"].startswith("incomplete (")


@pytest.mark.parametrize("gap", [None, float("nan")])
def test_set_summary_fails_when_a_repeat_lacks_a_prereg_metric(gap):
    s = collect.set_summary(fake_set([1.0, gap, 1.0], key="utilisation"))
    assert s["verdict_status"] == "fail"
    assert "utilisation missing in a repeat" in s["verdict"]
    assert s["medians"]["utilisation"] is None
    json.dumps(s, allow_nan=False)  # NaN never reaches the committed JSON


def test_the_verdict_names_every_metric_it_could_not_evaluate(monkeypatch):
    from gcs import latency
    approved = collect.set_summary(fake_set([1.0, 1.0, 1.0]))
    assert approved["not_evaluable"] == {} and approved["verdict"] == "pass " + APPROVED_VERDICT
    monkeypatch.setattr(latency, "APPROVED", False)   # the path the committed baseline took before D-19
    s = collect.set_summary(fake_set([1.0, 1.0, 1.0]))
    assert set(s["not_evaluable"]) == {"inference_p95_ms"}
    assert s["verdict"] == "pass " + BASELINE_VERDICT.format(n=2)
    for name in s["not_evaluable"]:
        assert collect.PREREG_LABELS[name] + " not evaluable" in s["verdict"]
    assert s["verdict"] != s["verdict_status"], "a bare pass/fail overstates a partial check"


def test_hand_written_annotations_are_embedded_and_labelled(tmp_path):
    runs = fake_set([1.0, 1.0, 1.0])
    (tmp_path / "raw").mkdir()
    (tmp_path / "annotations.json").write_text(json.dumps({"default-t-s": {"spread_cause": "random ties"}}))
    collect.summarise(tmp_path, runs)
    s = json.loads((tmp_path / "summaries" / "default-t-s.json").read_text())
    assert s["annotations"]["spread_cause"] == "random ties"
    assert "hand-written" in s["annotations"]["_about"]
    m = json.loads((tmp_path / "manifest.json").read_text())
    assert "annotations.json" in m["files"]


def test_rederive_rewrites_only_the_derived_files_from_the_events(tmp_path):
    d, trace = run_once(tmp_path)
    tdir = traces.write_trace(trace, tmp_path / "traces" / trace.meta["trace_id"])
    run = json.loads((d / "run.json").read_text())
    run["trace_sha256"] = traces.sha256_file(tdir / "jobs.jsonl")
    (d / "run.json").write_text(json.dumps(run, indent=2, sort_keys=True) + "\n")
    good = (d / "summary.json").read_text()
    events = (d / "events.jsonl").read_text()
    s = json.loads(good)
    del s["fairness_jain_team"]
    (d / "summary.json").write_text(json.dumps(s))
    with pytest.raises(collect.CollectError, match="fairness_jain_team"):
        collect.report(tmp_path, tmp_path / "traces")
    collect.report(tmp_path, tmp_path / "traces", rederive=True)
    assert (d / "summary.json").read_text() == good and (d / "events.jsonl").read_text() == events
    lines = events.splitlines()
    lines[0] = lines[0].replace('"simulated": true', '"simulated": false')
    (d / "events.jsonl").write_text("\n".join(lines) + "\n")
    with pytest.raises(collect.CollectError, match="events.jsonl"):
        collect.report(tmp_path, tmp_path / "traces", rederive=True)
