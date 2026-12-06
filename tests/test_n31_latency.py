"""N3.1: the inference latency model (D-19, approved by the engineering manager 2026-12-06). Requests arrive
from the job's submit stamp, one per trace second, for duration_s; a request costs service_ms while the service is
up, otherwise the wait until it is next up plus service_ms."""
import json
from pathlib import Path

import pytest

from gcs import latency, metrics, traces
from gcs.traces import TraceJob

ROOT = Path(__file__).resolve().parents[1]
CAP = {"n1": 4, "n2": 4, "n3": 8}


def tj(job_id, kind, submit, duration, service_ms=None, gang=1):
    return TraceJob(job_id=job_id, kind=kind, team="product", queue="inference", priority=1000, gpus_per_pod=1,
                    gang_size=gang, submit_s=float(submit), duration_s=float(duration), service_ms=service_ms,
                    source="synthetic", source_ref=None, synthetic=True, simulated=True)


def ev(t, job, pod, event, node=None, detail=None):
    return {"t_s": float(t), "job_id": job, "pod": pod, "event": event, "node": node, "gpus": 1, "detail": detail}


# i1: submit 0, 10 requests at 0..9, up from 3 -> 3200, 2200, 1200, then 7 x 200.
# i2: submit 5, 10 requests at 5..14, up 5.5-9 (preempted at 9, failed 9.2), replacement up from 12:
#     a=5 1000; 6, 7, 8 500; 9, 10, 11 3500, 2500, 1500; 12, 13, 14 500.
# t1: a training job, never an inference request.
EVENTS = [
    ev(0, "i1", None, "submit"), ev(0.1, "i1", "i1-0", "created"), ev(2.5, "i1", "i1-0", "scheduled", "n1"),
    ev(3, "i1", "i1-0", "started", "n1"), ev(20, "i1", "i1-0", "finished", "n1"),
    ev(5, "i2", None, "submit"), ev(5.1, "i2", "i2-0", "created"), ev(5.2, "i2", "i2-0", "scheduled", "n2"),
    ev(5.5, "i2", "i2-0", "started", "n2"), ev(9, "i2", "i2-0", "preempted", "n2", "PreemptionByScheduler"),
    ev(9.2, "i2", "i2-0", "failed", "n2"), ev(9.3, "i2", "i2-1", "created"),
    ev(11.5, "i2", "i2-1", "scheduled", "n2"), ev(12, "i2", "i2-1", "started", "n2"),
    ev(30, "i2", "i2-1", "finished", "n2"),
    ev(0, "t1", None, "submit"), ev(0.1, "t1", "t1-0", "created"), ev(1, "t1", "t1-0", "scheduled", "n3"),
    ev(1.1, "t1", "t1-0", "started", "n3"), ev(9, "t1", "t1-0", "finished", "n3"),
]
JOBS = [tj("i1", "infer", 0, 10, 200.0), tj("i2", "infer", 5, 10, 500.0), tj("t1", "train", 0, 8)]


def test_request_latencies_follow_the_model():
    lat = latency.request_latencies(EVENTS, JOBS)
    assert lat["i1"] == [3200, 2200, 1200] + [200] * 7
    assert lat["i2"] == [1000, 500, 500, 500, 3500, 2500, 1500, 500, 500, 500]
    assert "t1" not in lat, "only kind == infer jobs carry requests"


def test_pooled_percentiles_and_the_published_extras():
    f = latency.fields(EVENTS, JOBS)
    assert f["inference_p50_ms"] == 500
    assert f["inference_p95_ms"] == pytest.approx(3215), "h = 19 x 0.95 = 18.05: 3200 + 0.05 x 300"
    assert f["inference_p99_ms"] == pytest.approx(3200 + 0.81 * 300)
    assert f["inference_down_frac"] == pytest.approx(7 / 20), "i1 a=0,1,2 and i2 a=5,9,10,11 arrived while down"
    assert f["inference_unserved"] == 0
    assert f["inference_worst_job_p95_ms"] == pytest.approx(3050), "i2: 2500 + 0.55 x 1000"
    assert f["inference_model"] == latency.MODEL == "D-19 v1, synthetic service_ms"


def test_a_request_with_no_later_up_time_is_unserved_and_a_percentile_on_it_is_null():
    events = EVENTS + [ev(0, "i3", None, "submit"), ev(0.1, "i3", "i3-0", "created")]
    jobs = JOBS + [tj("i3", "infer", 0, 5, 300.0)]
    lat = latency.request_latencies(events, jobs)
    assert lat["i3"] == [None] * 5
    f = latency.fields(events, jobs)
    assert f["inference_unserved"] == 5
    assert f["inference_p95_ms"] is None and f["inference_p99_ms"] is None, "the 95th percentile is unserved"
    assert f["inference_p50_ms"] == 500


def test_a_gang_service_is_up_only_while_all_its_members_run():
    events = [ev(0, "g", None, "submit"), ev(0, "g", "g-0", "created"), ev(0, "g", "g-0", "scheduled", "n1"),
              ev(1, "g", "g-0", "started", "n1"), ev(0, "g", "g-1", "created"), ev(3, "g", "g-1", "scheduled", "n2"),
              ev(4, "g", "g-1", "started", "n2"), ev(20, "g", "g-0", "finished", "n1"),
              ev(20, "g", "g-1", "finished", "n2")]
    assert latency.request_latencies(events, [tj("g", "infer", 0, 6, 100.0, gang=2)])["g"] == \
        [4100, 3100, 2100, 1100, 100, 100]


def test_no_inference_jobs_gives_nulls():
    f = latency.fields([e for e in EVENTS if e["job_id"] == "t1"], [JOBS[2]])
    assert all(v is None for v in f.values())
    s = metrics.derive([e for e in EVENTS if e["job_id"] == "t1"], [JOBS[2]], CAP).summary
    assert s["inference_p95_ms"] is None and s["inference_p95_note"] == latency.NO_INFER_NOTE, \
        "a trace without inference jobs says so, not that it was modelled"


def test_the_model_is_approved_and_its_switch_still_gates_it(monkeypatch):
    """D-19 was approved by the engineering manager on 2026-12-06: summaries carry the modelled inference latency.
    The switch still works, so a model withdrawn later leaves the field null, not invented."""
    assert latency.APPROVED is True
    s = metrics.derive(EVENTS, JOBS, CAP).summary
    assert s["inference_p95_ms"] == pytest.approx(3215) and s["inference_model"] == latency.MODEL
    assert "D-19" in s["inference_p95_note"] and "approved" in s["inference_p95_note"]
    monkeypatch.setattr(latency, "APPROVED", False)
    s = metrics.derive(EVENTS, JOBS, CAP).summary
    assert s["inference_p95_ms"] is None and s["inference_model"] is None and "D-9" in s["inference_p95_note"]


def baseline_runs():
    runs = sorted((ROOT / "results" / "raw").glob("default-synthetic-v1-seed42-*"))
    return [json.loads((d / "run.json").read_text()) | {"dir": d} for d in runs]


def test_the_numbers_quoted_in_d19_and_the_spec_are_what_the_model_gives_on_the_baseline():
    """L-10: the preview quoted in D-19 and spec.md is recomputed from the committed baseline events."""
    trace = traces.read_trace(ROOT / "traces" / "synthetic-v1-seed42")
    got = []
    for r in baseline_runs():
        events = [json.loads(ln) for ln in (r["dir"] / "events.jsonl").read_text().splitlines()]
        f = latency.fields(events, list(trace.jobs))
        down = latency.down_seconds(events, list(trace.jobs))
        got.append((round(f["inference_p95_ms"]), round(down, 1), round(100 * down / 20050, 1)))
    assert got == [(29738, 1141.5, 5.7), (57990, 1202.4, 6.0), (11932, 1063.0, 5.3)]
    assert sum(j.duration_s for j in trace.jobs if j.kind == "infer") == 20050
    assert min(j.service_ms for j in trace.jobs if j.kind == "infer") == 171.2
    assert max(j.service_ms for j in trace.jobs if j.kind == "infer") == 548.1
    for text in ((ROOT / "docs" / "decisions.md").read_text(), (ROOT / "specs" / "N3.1-policies" / "spec.md").read_text()):
        for quoted in ("29,738", "57,990", "11,932", "5.7%", "6.0%", "5.3%", "20,050", "171-548 ms"):
            assert quoted in text, quoted


def test_down_time_splits_into_before_bind_and_from_bind_to_start():
    """D-19 / spec "What makes it fail": a request that arrives while its service is down is counted as down before
    bind (fewer than gang_size pods bound) or down from bind to start (bound, not all started). The parts add up."""
    events = [ev(0, "x", None, "submit"), ev(0, "x", "x-0", "created"), ev(0.5, "x", "x-0", "scheduled", "n1"),
              ev(2.5, "x", "x-0", "started", "n1"), ev(20, "x", "x-0", "finished", "n1")]
    f = latency.fields(events, [tj("x", "infer", 0, 5, 100.0)])
    assert f["inference_down_frac"] == 0.6, "requests at 0, 1, 2 arrive while down"
    assert f["inference_down_frac_before_bind"] == 0.2 and f["inference_down_frac_bind_to_start"] == 0.4
    f = latency.fields(EVENTS, JOBS)
    assert f["inference_down_frac_before_bind"] == pytest.approx(7 / 20), "i2 was preempted: down until re-bound"
    assert f["inference_down_frac_bind_to_start"] == 0


def test_the_published_down_split_adds_up_on_every_committed_run():
    for d in sorted((ROOT / "results" / "raw").iterdir()):
        s = json.loads((d / "summary.json").read_text())
        parts = (s["inference_down_frac_before_bind"], s["inference_down_frac_bind_to_start"])
        if s["inference_down_frac"] is None:
            assert parts == (None, None), d.name
        else:
            assert sum(parts) == pytest.approx(s["inference_down_frac"], abs=2e-6), d.name
