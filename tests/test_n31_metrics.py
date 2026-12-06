"""N3.1: metric extensions for re-run pods, Kueue job events and time-sliced GPUs. Each reduces to the N2.1 formula
for a run with one attempt per pod and no shared GPUs (the committed N2.1 and N4.1 runs re-derive unchanged:
tests/test_n21_results.py::test_report_re_derives_every_committed_number)."""
import pytest

from gcs import collect, metrics
from gcs.traces import TraceJob

CAP = {"n1": 4, "n2": 4, "n3": 8}


def tj(job_id, kind, gpus_per_pod, gang, submit, duration, team="research-a", service_ms=None):
    return TraceJob(job_id=job_id, kind=kind, team=team, queue="q", priority=1, gpus_per_pod=gpus_per_pod,
                    gang_size=gang, submit_s=float(submit), duration_s=float(duration), service_ms=service_ms,
                    source="synthetic", source_ref=None, synthetic=True, simulated=True)


def ev(t, job, pod, event, node=None, gpus=0, detail=None):
    return {"t_s": float(t), "job_id": job, "pod": pod, "event": event, "node": node, "gpus": gpus, "detail": detail}


def pod_life(job, pod, gpus, node, created, bound, started, end, end_event="finished"):
    return [ev(created, job, pod, "created", gpus=gpus), ev(bound, job, pod, "scheduled", node, gpus),
            ev(started, job, pod, "started", node, gpus), ev(end, job, pod, end_event, node, gpus)]


# A 2 x 2 training gang is admitted, runs, is evicted by Kueue at 50 (its pods deleted at 51), is admitted again
# at 60 and re-runs from the start on two new pods.
REQUEUED = [
    ev(0, "t1", None, "submit", gpus=4), ev(0.05, "t1", None, "admitted", detail="cq-research-a"),
    *pod_life("t1", "t1-a", 2, "n1", 0.1, 1, 1.5, 51, "deleted"),
    *pod_life("t1", "t1-b", 2, "n2", 0.1, 2, 2.5, 51, "deleted"),
    ev(50, "t1", None, "evicted", detail="Preempted: InCohortReclamation"),
    ev(60, "t1", None, "admitted", detail="cq-research-a"),
    *pod_life("t1", "t1-c", 2, "n1", 60.1, 61, 61.5, 162.5),
    *pod_life("t1", "t1-d", 2, "n2", 60.1, 62, 62.5, 163),
]


def test_a_re_run_gang_waits_until_its_first_full_placement_and_completes_on_its_replacements():
    d = metrics.derive(REQUEUED, [tj("t1", "train", 2, 2, 0, 100)], CAP)
    [j] = d.jobs
    assert j["bind_s"] == 2 and j["wait_s"] == 2, "wait = the gang_size-th bind, the first full placement"
    assert j["completed"] is True, "two pods finished: the gang completed on its replacements"
    assert j["end_s"] == 163 and j["jct_s"] == 163
    assert j["admit_s"] == 0.05, "admit_s = the first Kueue admission"
    assert j["partial_gang_gpu_s"] == 2.0, "only t1-a's second before t1-b bound; later attempts add nothing"
    s = d.summary
    assert s["evictions"] == 1
    assert s["lost_gpu_h"] == pytest.approx((2 * 50 + 2 * 49) / 3600, abs=1e-6), "GPU time of pods that never finished"
    assert s["utilisation"] == pytest.approx((100 + 98 + 2 * 101.5 + 2 * 101) / (16 * 163), abs=1e-6)
    assert s["useful_utilisation"] == pytest.approx((2 * 101.5 + 2 * 101) / (16 * 163), abs=1e-6), \
        "useful utilisation leaves out the GPU time lost to preemption"
    assert s["n_completed"] == 1 and s["preemptions"] == 0


def test_a_job_with_fewer_finished_pods_than_its_gang_is_not_completed():
    events = [e for e in REQUEUED if e["pod"] != "t1-d"]
    [j] = metrics.derive(events, [tj("t1", "train", 2, 2, 0, 100)], CAP).jobs
    assert j["completed"] is False and j["jct_s"] is None
    assert j["wait_s"] == 2, "the first full placement still happened"


def test_single_attempt_jobs_keep_the_n21_definitions():
    """Members bound at 1 and 30, the first finishing before the second binds (the default scheduler's partial
    gang): wait is still the last bind, as in N2.1, and both finished pods complete the job."""
    events = [ev(0, "g", None, "submit", gpus=2), *pod_life("g", "g-0", 1, "n1", 0.1, 1, 1.2, 20),
              *pod_life("g", "g-1", 1, "n1", 0.1, 30, 30.2, 50)]
    [j] = metrics.derive(events, [tj("g", "train", 1, 2, 0, 19)], CAP).jobs
    assert j["wait_s"] == 30 and j["completed"] is True and j["end_s"] == 50
    assert j["admit_s"] is None
    s = metrics.derive(events, [tj("g", "train", 1, 2, 0, 19)], CAP).summary
    assert s["lost_gpu_h"] == 0 and s["evictions"] == 0
    assert s["useful_utilisation"] == s["utilisation"], "no lost work: the same number"


# Time-slicing: n2 is shared with 2 replicas per GPU. Two 1-slice pods on n2, a dedicated 4-GPU pod on n3 and a
# dedicated 5-GPU pod pending the whole time (n1 free 4, n3 free 4: blocked by fragmentation alone).
SHARED_EVENTS = [
    ev(0, "e1", None, "submit", gpus=1), ev(0, "e2", None, "submit", gpus=1), ev(0, "d1", None, "submit", gpus=4),
    ev(0, "p5", None, "submit", gpus=5),
    *pod_life("e1", "e1-0", 1, "n2", 0, 0, 0, 100), *pod_life("e2", "e2-0", 1, "n2", 0, 0, 0, 100),
    *pod_life("d1", "d1-0", 4, "n3", 0, 0, 0, 100),
    ev(0, "p5", "p5-0", "created", gpus=5), ev(0.5, "p5", "p5-0", "pending", gpus=5, detail="Insufficient"),
]
SHARED_JOBS = [tj("e1", "exp", 1, 1, 0, 60), tj("e2", "exp", 1, 1, 0, 60), tj("d1", "train", 4, 1, 0, 100),
               tj("p5", "exp", 5, 1, 0, 50)]


def test_a_slice_holds_one_replica_share_of_a_physical_gpu():
    d = metrics.derive(SHARED_EVENTS, SHARED_JOBS, CAP, shared={"n2": 2})
    s = d.summary
    assert s["gpus_total"] == 16, "G stays the 16 physical SIMULATED GPUs"
    assert s["utilisation"] == pytest.approx((0.5 * 100 * 2 + 4 * 100) / (16 * 100))
    assert s["idle_gpu_h"] == pytest.approx((1600 - 500) / 3600, abs=1e-6)
    n2 = [r for r in d.nodes if r["node"] == "n2" and r["t_s"] == 0]
    assert n2 == [{"t_s": 0, "node": "n2", "gpus_total": 4, "gpus_allocated": 1.0}], "nodes report physical GPUs"


def test_fragmentation_counts_only_the_dedicated_gpu_nodes():
    s = metrics.derive(SHARED_EVENTS, SHARED_JOBS, CAP, shared={"n2": 2}).summary
    assert s["fragmentation_mean"] == pytest.approx(0.5), "n1 4 free, n3 4 free: 1 - 4/8; the shared node is out"
    assert s["frag_blocked_s"] == pytest.approx(100), "the 5-GPU pod fits in 8 free GPUs, but not on one node"


def test_without_shared_nodes_every_pod_counts_whole_gpus():
    s = metrics.derive(SHARED_EVENTS, SHARED_JOBS, CAP).summary
    assert s["utilisation"] == pytest.approx((1 * 100 * 2 + 4 * 100) / (16 * 100))


def test_unknown_shared_node_is_refused():
    with pytest.raises(metrics.MetricsError, match="shared"):
        metrics.derive(SHARED_EVENTS, SHARED_JOBS, CAP, shared={"nx": 2})


def test_kueue_workload_events_become_job_events():
    """The collector turns Kueue Workload conditions into job-level admitted / evicted rows (pod null)."""
    tr = collect.PodTracker(30)

    def wl(rv, conds):
        return {"type": "MODIFIED", "object": {
            "kind": "Workload", "metadata": {"name": "job-t1-abc", "uid": "w1", "resourceVersion": rv,
                                             "ownerReferences": [{"kind": "Job", "name": "t1"}]},
            "status": {"conditions": [{"type": t, "status": s, "reason": r} for t, s, r in conds],
                       "admission": {"clusterQueue": "cq-research-a"}}}}

    tr.observe(1.0, wl("1", [("QuotaReserved", "True", "QuotaReserved"), ("Admitted", "True", "Admitted")]))
    tr.observe(1.5, wl("2", [("Admitted", "True", "Admitted"), ("PodsReady", "True", "Started")]))
    tr.observe(2.0, wl("3", [("Admitted", "True", "Admitted"), ("Evicted", "True", "Preempted"),
                             ("Preempted", "True", "InCohortReclamation")]))
    tr.observe(2.5, wl("4", [("Admitted", "False", "NoReservation"), ("Evicted", "True", "Preempted")]))
    tr.observe(3.0, wl("5", [("Admitted", "True", "Admitted"), ("Evicted", "False", "QuotaReserved")]))
    rows = [(r["t_s"], r["job_id"], r["pod"], r["event"], r["detail"]) for r in tr.rows]
    assert rows == [(30.0, "t1", None, "admitted", "cq-research-a"),
                    (60.0, "t1", None, "evicted", "Preempted: InCohortReclamation"),
                    (90.0, "t1", None, "admitted", "cq-research-a")]


def test_time_sliced_pods_count_their_slices():
    tr = collect.PodTracker(30)
    pod = {"type": "ADDED", "object": {
        "metadata": {"name": "e1-0", "uid": "u1", "labels": {"gcs.job-id": "e1"}},
        "spec": {"containers": [{"name": "job", "resources": {"limits": {"nvidia.com/gpu.shared": "1"}}}]},
        "status": {"phase": "Pending"}}}
    tr.observe(0.0, pod)
    assert tr.rows[0]["gpus"] == 1


def test_done_waits_for_finished_pods_when_victims_re_run():
    tr = collect.PodTracker(30)

    def pod(uid, phase, deleted=False):
        return {"type": "DELETED" if deleted else "MODIFIED", "object": {
            "metadata": {"name": uid, "uid": uid, "labels": {"gcs.job-id": "t1"}},
            "spec": {"nodeName": "n1", "containers": [{"name": "job", "resources": {"limits": {"nvidia.com/gpu": "1"}}}]},
            "status": {"phase": phase}}}

    tr.observe(1, pod("a", "Running", deleted=True))
    assert tr.done({"t1": 1}) is True, "N2.1: an ended pod ends the job (backoffLimit 0)"
    assert tr.done({"t1": 1}, finished=True) is False, "a re-run policy waits for a finished replacement"
    tr.observe(2, pod("b", "Succeeded"))
    assert tr.done({"t1": 1}, finished=True) is True


def test_a_completed_job_ends_at_its_last_finished_pod_even_if_a_victim_is_deleted_later():
    """Mutation follow-up (L-2): a victim pod's `deleted` stamp can arrive after the replacements finished (graceful
    termination); the job still ended when its last finished pod did."""
    events = [e if not (e["pod"] == "t1-a" and e["event"] == "deleted") else {**e, "t_s": 170.0} for e in REQUEUED]
    [j] = metrics.derive(events, [tj("t1", "train", 2, 2, 0, 100)], CAP).jobs
    assert j["completed"] is True and j["end_s"] == 163 and j["jct_s"] == 163


def test_once_d19_is_approved_inference_p95_joins_the_repeat_rule(monkeypatch):
    """Mutation follow-up (L-2): with the model approved, a set whose inference p95 spreads more than 5% fails."""
    from gcs import latency

    def fake_set(values):
        base = {k: 1.0 for k in collect.HEADLINE}
        return [{"run": {"run_id": f"r{i}", "set_id": "s", "repeat": i, "policy": "quota-preempt", "trace_id": "t",
                         "speedup": 30, "prereg_sha": "p", "simulated": True, "synthetic": True},
                 "summary": {**base, "inference_p95_ms": v}} for i, v in enumerate(values)]

    monkeypatch.setattr(latency, "APPROVED", True)
    bad = collect.set_summary(fake_set([100.0, 120.0, 100.0]))
    assert bad["repeatability"]["inference_p95_ms"]["within_5pct"] is False and bad["verdict_status"] == "fail"
    assert bad["not_evaluable"] == {} and bad["latency_model"] == latency.MODEL
    ok = collect.set_summary(fake_set([100.0, 101.0, 100.0]))
    assert ok["verdict_status"] == "pass" and "inference_p95_ms" in ok["repeatability"]


def test_a_timeslice_set_summary_states_its_gpu_setup():
    """EM 2026-12-06 (D-21 approved): the summary says plainly that timeslice runs with 12 dedicated GPUs plus 8
    time-shared slots on 4 GPUs; other policies say nothing of it."""
    def one_set(policy):
        base = {k: 1.0 for k in collect.HEADLINE}
        return [{"run": {"run_id": f"r{i}", "set_id": "s", "repeat": i, "policy": policy, "trace_id": "t",
                         "speedup": 30, "prereg_sha": "p", "simulated": True, "synthetic": True},
                 "summary": dict(base)} for i in range(3)]
    assert "12 dedicated GPUs plus 8 time-shared slots on 4 GPUs" in collect.set_summary(one_set("timeslice"))["note"]
    assert "time-shared" not in collect.set_summary(one_set("pack"))["note"]


def test_bind_s_is_the_first_moment_the_whole_gang_is_bound_at_once():
    """Spec: wait ends at the first full placement, all gang_size members bound at the same time. g-a ended before
    g-b bound, so the gang was first whole when g-c bound at 20 (the gang_size-th earliest bind would say 10)."""
    events = [ev(0, "g", None, "submit", gpus=2), *pod_life("g", "g-a", 1, "n1", 0, 1, 1.2, 5, "failed"),
              *pod_life("g", "g-b", 1, "n2", 0, 10, 10.2, 50), *pod_life("g", "g-c", 1, "n1", 5.1, 20, 20.2, 60)]
    [j] = metrics.derive(events, [tj("g", "train", 1, 2, 0, 40)], CAP).jobs
    assert j["bind_s"] == 20 and j["wait_s"] == 20


def test_on_the_committed_events_the_strict_bind_moves_one_job_only():
    """The stricter first-full-placement rule (2026-12-06, verifier minor 3) against the old gang_size-th earliest
    bind, on every committed run (jobs.jsonl is re-derived by the current code, tests/test_n21_results.py). Exactly
    one job differs: quota-preempt r1 j013-train, whose first pod bound at 1981.619 and was deleted at 2424.945
    before its partner bound, so the old rule counted it (3338.976); the gang was first whole at 3339.122."""
    import json
    from pathlib import Path
    raw = Path(__file__).resolve().parents[1] / "results" / "raw"
    checked, differ = 0, {}
    for d in sorted(raw.iterdir()):
        binds: dict[str, list[float]] = {}
        for ln in (d / "events.jsonl").read_text().splitlines():
            e = json.loads(ln)
            if e["event"] == "scheduled":
                binds.setdefault(e["job_id"], []).append(e["t_s"])
        for ln in (d / "jobs.jsonl").read_text().splitlines():
            row = json.loads(ln)
            b = sorted(binds.get(row["job_id"], []))
            old = round(b[row["gang_size"] - 1], 3) if len(b) >= row["gang_size"] else None
            if row["bind_s"] != old:
                differ[(d.name, row["job_id"])] = (old, row["bind_s"], row["wait_s"], row["partial_gang_gpu_s"])
            checked += 1
    assert checked >= 30 * 29
    assert differ == {("quota-preempt-synthetic-v1-seed42-20261206T152705Z-r1", "j013-train"):
                      (3338.976, 3339.122, round(3339.122 - 1980.25, 3), 1773.888)}
    s = json.loads((raw / "quota-preempt-synthetic-v1-seed42-20261206T152705Z-r1" / "summary.json").read_text())
    assert s["partial_gang_gpu_h"] == 0.895757, "was 0.895594 under the old rule"
