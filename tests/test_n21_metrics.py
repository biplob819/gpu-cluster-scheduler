"""N2.1: metric maths on hand-made event logs (Tech Spec section 7). Every expected value is worked out by hand
from the formulas in specs/N2.1-replay/spec.md."""
import json

import pytest

from gcs import metrics
from gcs.traces import TraceJob

MSG = "0/2 nodes are available: 2 Insufficient nvidia.com/gpu."


def job(job_id, kind, gpus_per_pod, gang, submit, duration, team="research-a", service_ms=None):
    return TraceJob(job_id=job_id, kind=kind, team=team, queue="q", priority=0, gpus_per_pod=gpus_per_pod,
                    gang_size=gang, submit_s=float(submit), duration_s=float(duration), service_ms=service_ms,
                    source="synthetic", source_ref=None, synthetic=True, simulated=True)


def ev(t, job_id, event, pod=None, node=None, gpus=0, detail=None):
    return {"t_s": float(t), "job_id": job_id, "pod": pod, "event": event, "node": node, "gpus": gpus,
            "detail": detail}


def pod_life(job_id, pod, gpus, node, created, bound, started, ended, pending=None):
    out = [ev(created, job_id, "created", pod, None, gpus)]
    if pending is not None:
        out.append(ev(pending, job_id, "pending", pod, None, gpus, MSG))
    out += [ev(bound, job_id, "scheduled", pod, node, gpus), ev(started, job_id, "started", pod, node, gpus),
            ev(ended, job_id, "finished", pod, node, gpus)]
    return out


CAP = {"n1": 4, "n2": 4}

# Scenario 1: a 2x2 gang that places at once, a 2x3 gang that starts half-way (D-0 runs while D-1 waits),
# and one inference service.
JOBS1 = [job("a", "train", 2, 2, 0, 100), job("d", "train", 3, 2, 10, 40),
         job("c", "infer", 1, 1, 20, 30, team="product", service_ms=200.0)]
EVENTS1 = sorted(
    [ev(0, "a", "submit"), ev(10, "d", "submit"), ev(20, "c", "submit")]
    + pod_life("a", "a-0", 2, "n1", 1, 2, 3, 103) + pod_life("a", "a-1", 2, "n1", 1, 2, 3, 104)
    + pod_life("d", "d-0", 3, "n2", 11, 12, 13, 54) + pod_life("d", "d-1", 3, "n2", 11, 55, 56, 96, pending=12)
    + pod_life("c", "c-0", 1, "n2", 21, 22, 23, 53),
    key=lambda e: e["t_s"])

# Scenario 2: fragmentation. X holds 2 of n1, Y holds 3 of n2: 3 GPUs free in total, at most 2 on one node, so the
# 3-GPU pod Z waits 47 s for fragmentation alone.
JOBS2 = [job("x", "exp", 2, 1, 0, 50), job("y", "exp", 3, 1, 0, 60), job("z", "exp", 3, 1, 5, 10)]
EVENTS2 = sorted(
    [ev(0, "x", "submit"), ev(0, "y", "submit"), ev(5, "z", "submit")]
    + pod_life("x", "x-0", 2, "n1", 1, 2, 3, 53) + pod_life("y", "y-0", 3, "n2", 1, 2, 3, 63)
    + pod_life("z", "z-0", 3, "n1", 6, 54, 55, 65, pending=6),
    key=lambda e: e["t_s"])


def test_metrics_on_a_hand_made_event_log():
    """Logical: queue wait, completion time, utilisation, idle GPU-hours, fragmentation, makespan and the
    partial-gang waste equal their hand-computed values."""
    d = metrics.derive(EVENTS1, JOBS1, CAP)
    s = d.summary
    jobs = {j["job_id"]: j for j in d.jobs}
    assert (jobs["a"]["wait_s"], jobs["d"]["wait_s"], jobs["c"]["wait_s"]) == (2, 45, 2)
    assert (jobs["a"]["jct_s"], jobs["d"]["jct_s"], jobs["c"]["jct_s"]) == (104, 86, 33)
    assert jobs["d"]["first_bind_s"] == 12 and jobs["d"]["bind_s"] == 55 and jobs["d"]["end_s"] == 96
    assert jobs["d"]["nodes"] == "n2" and jobs["a"]["nodes"] == "n1"
    assert jobs["d"]["pending_reasons"] == MSG and jobs["a"]["pending_reasons"] is None
    assert jobs["d"]["partial_gang_gpu_s"] == 126 and jobs["a"]["partial_gang_gpu_s"] == 0
    assert all(j["completed"] for j in d.jobs)
    assert s["wait_p50_s"] == 2 and s["wait_p95_s"] == pytest.approx(40.7)
    assert s["jct_p50_s"] == 86 and s["jct_p95_s"] == pytest.approx(102.2)
    assert s["wait_p50_s_train"] == pytest.approx(23.5) and s["wait_p95_s_train"] == pytest.approx(42.85)
    assert s["wait_p95_s_infer"] == 2 and s["wait_p95_s_exp"] is None
    assert s["makespan_s"] == 104
    assert s["gpus_total"] == 8
    assert s["utilisation"] == pytest.approx(686 / 832, abs=1e-6)
    assert s["idle_gpu_h"] == pytest.approx(146 / 3600, abs=1e-6)
    assert json.loads(s["gpu_h_by_team"]) == pytest.approx({"research-a": 655 / 3600, "product": 31 / 3600},
                                                          abs=1e-6)
    assert s["partial_gang_gpu_h"] == pytest.approx(126 / 3600, abs=1e-6) and s["partial_gang_jobs"] == 1
    assert s["fragmentation_mean"] == pytest.approx((2 * 0.5 + 1 / 3) / 104, abs=1e-6)
    assert s["frag_blocked_s"] == 0
    assert s["start_overhead_p50_s"] == 1 and s["preemptions"] == 0 and s["submit_lag_max_s"] == 0
    assert (s["n_jobs"], s["n_completed"], s["n_pods"]) == (3, 3, 5)
    # Jain's fairness over teams of x_team = mean(duration / JCT) of the team's completed jobs
    x = [(100 / 104 + 40 / 86) / 2, 30 / 33]
    assert s["fairness_jain_team"] == pytest.approx(sum(x) ** 2 / (len(x) * sum(v * v for v in x)), abs=1e-6)

    # bind jitter alone (no member waited) is partial GPU time but not a partially started gang
    d3 = metrics.derive([ev(0, "g", "submit")] + pod_life("g", "g-0", 2, "n1", 1, 2.0, 3, 50)
                        + pod_life("g", "g-1", 2, "n1", 1, 2.5, 3, 50), [job("g", "train", 2, 2, 0, 40)], CAP)
    assert d3.jobs[0]["partial_gang_gpu_s"] == 1 and d3.summary["partial_gang_jobs"] == 0

    # wait and JCT run from the observed submit, not the trace's arrival; the lag is reported on its own
    d4 = metrics.derive([ev(3, "g", "submit")] + pod_life("g", "g-0", 1, "n1", 4, 5, 6, 20),
                        [job("g", "exp", 1, 1, 0, 10)], CAP)
    assert d4.jobs[0]["wait_s"] == 2 and d4.jobs[0]["jct_s"] == 17 and d4.summary["submit_lag_max_s"] == 3

    d2 = metrics.derive(EVENTS2, JOBS2, CAP)
    assert d2.summary["frag_blocked_s"] == 47
    assert d2.summary["fragmentation_mean"] == pytest.approx(23.1 / 65, abs=1e-6)
    assert [j["wait_s"] for j in d2.jobs] == [2, 2, 49]
    assert d2.summary["partial_gang_jobs"] == 0


def test_allocation_over_time_is_written_per_node_at_every_change():
    d = metrics.derive(EVENTS1, JOBS1, CAP)
    rows = d.nodes
    at = {}
    for r in rows:
        at.setdefault(r["t_s"], {})[r["node"]] = r["gpus_allocated"]
    assert all(set(v) == {"n1", "n2"} for v in at.values()), "every change point lists every node"
    assert all(r["gpus_total"] == CAP[r["node"]] and 0 <= r["gpus_allocated"] <= r["gpus_total"] for r in rows)
    assert at[0] == {"n1": 0, "n2": 0}
    assert at[2] == {"n1": 4, "n2": 0}
    assert at[22] == {"n1": 4, "n2": 4}
    assert at[54] == {"n1": 4, "n2": 0}
    assert at[104] == {"n1": 0, "n2": 0}
    assert sorted(at) == [0, 2, 12, 22, 53, 54, 55, 96, 103, 104]


@pytest.mark.parametrize("values, q, want", [
    ([], 0.5, None), ([5], 0.95, 5), ([1, 2], 0.5, 1.5), ([2, 2, 45], 0.95, 40.7),
    ([3, 1, 2, 4], 0.5, 2.5), ([0, 10], 0.95, 9.5),
])
def test_percentile_is_linear_interpolation(values, q, want):
    got = metrics.percentile(values, q)
    assert got == (None if want is None else pytest.approx(want))


def test_unfinished_pods_close_at_the_last_event_and_their_job_is_not_completed():
    events = [ev(0, "a", "submit"), ev(1, "a", "created", "a-0", None, 2), ev(2, "a", "scheduled", "a-0", "n1", 2),
              ev(3, "a", "started", "a-0", "n1", 2), ev(10, "b", "submit"),
              ev(11, "b", "created", "b-0", None, 1), ev(11, "b", "pending", "b-0", None, 1, MSG),
              ev(20, "a", "finished", "a-0", "n1", 2)]
    jobs = [job("a", "exp", 2, 1, 0, 10), job("b", "exp", 1, 1, 10, 10)]
    d = metrics.derive(events, jobs, CAP)
    by = {j["job_id"]: j for j in d.jobs}
    assert by["a"]["completed"] and not by["b"]["completed"]
    assert by["b"]["wait_s"] is None and by["b"]["jct_s"] is None and by["b"]["bind_s"] is None
    assert d.summary["n_completed"] == 1 and d.summary["wait_p95_s"] == 2
    assert d.summary["makespan_s"] == 20


def test_failed_and_preempted_pods_are_counted():
    events = [ev(0, "a", "submit"), ev(1, "a", "created", "a-0", None, 1), ev(2, "a", "scheduled", "a-0", "n1", 1),
              ev(3, "a", "started", "a-0", "n1", 1), ev(5, "a", "preempted", "a-0", "n1", 1, "PreemptionByScheduler"),
              ev(6, "a", "failed", "a-0", "n1", 1, "DeadlineExceeded")]
    d = metrics.derive(events, [job("a", "exp", 1, 1, 0, 10)], CAP)
    assert d.summary["preemptions"] == 1 and not d.jobs[0]["completed"]
    assert d.jobs[0]["preempted"] == 1 and d.summary["utilisation"] == pytest.approx(4 / (8 * 6), abs=1e-6)


def test_events_for_jobs_outside_the_trace_are_refused():
    with pytest.raises(metrics.MetricsError, match="not in the trace"):
        metrics.derive([ev(0, "ghost", "submit")], JOBS1, CAP)


def test_repeatability_uses_max_minus_min_over_median():
    out = metrics.repeatability([{"utilisation": 0.80, "wait_p95_s": 100.0},
                                 {"utilisation": 0.82, "wait_p95_s": 104.0},
                                 {"utilisation": 0.81, "wait_p95_s": 120.0}], ["utilisation", "wait_p95_s"])
    assert out["utilisation"]["median"] == 0.81
    assert out["utilisation"]["spread"] == pytest.approx(0.02 / 0.81)
    assert out["utilisation"]["within_5pct"] is True
    assert out["wait_p95_s"]["spread"] == pytest.approx(20 / 104) and out["wait_p95_s"]["within_5pct"] is False
    none = metrics.repeatability([{"k": None}, {"k": 1.0}, {"k": 1.0}], ["k"])
    assert none["k"]["within_5pct"] is None and "missing" in none["k"]["note"]
    nan = metrics.repeatability([{"k": float("nan")}, {"k": 1.0}, {"k": 1.0}], ["k"])
    assert nan["k"]["within_5pct"] is None and nan["k"]["median"] is None and "missing" in nan["k"]["note"]


def test_jain_index_is_one_for_equal_shares_and_falls_with_inequality():
    assert metrics.jain([0.5, 0.5, 0.5]) == pytest.approx(1.0)
    assert metrics.jain([1.0, 0.0]) == pytest.approx(0.5)
    assert metrics.jain([]) is None
