"""N4.1 (owner, 2026-12-06): the replay-validity label and the host load recorded with every new run.

A run whose largest submit lag (trace seconds between a job's trace arrival and the replayer's submit) exceeds
`metrics.REPLAY_LAG_BOUND_S` did not replay its trace on time and is labelled `replay_valid: false` (D-15). The
label is derived from the events, so `make report --rederive` adds it to every run, old and new, and it never
removes, replaces or re-weights a run."""
import json
from pathlib import Path

import pytest

from gcs import collect, metrics, replay, slurm, traces
from gcs.traces import TraceJob

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"


def tj(job_id, submit, duration=60.0):
    return TraceJob(job_id=job_id, kind="exp", team="t", queue="experiments", priority=10, gpus_per_pod=1,
                    gang_size=1, submit_s=float(submit), duration_s=float(duration), service_ms=None,
                    source="synthetic", source_ref=None, synthetic=True, simulated=True)


def life(job, submit_at, bound):
    e = [{"t_s": submit_at, "job_id": job, "pod": None, "event": "submit", "node": None, "gpus": 1, "detail": None}]
    return e + [{"t_s": t, "job_id": job, "pod": f"{job}-p", "event": ev, "node": None if ev == "created" else "n",
                 "gpus": 1, "detail": None}
                for t, ev in ((submit_at + 0.1, "created"), (bound, "scheduled"), (bound, "started"),
                              (bound + 60, "finished"))]


def test_bound_comes_from_the_clean_n21_runs():
    """D-15: 10x the largest submit lag of the three N2.1 baseline runs (0.302 trace s), rounded to 3.0."""
    assert metrics.REPLAY_LAG_BOUND_S == 3.0
    lags = [json.loads(p.read_text())["submit_lag_max_s"]
            for p in sorted((RES / "raw").glob("default-synthetic-v1-seed42-*/summary.json"))]
    assert len(lags) == 3 and max(lags) == 0.302
    assert metrics.REPLAY_LAG_BOUND_S == round(10 * max(lags), 0)
    gaps = [b.submit_s - a.submit_s for a, b in zip(traces.read_trace(ROOT / "traces" / "synthetic-v1-seed42").jobs[:-1],
                                                    traces.read_trace(ROOT / "traces" / "synthetic-v1-seed42").jobs[1:],
                                                    strict=True)]
    assert metrics.REPLAY_LAG_BOUND_S < min(gaps), "a lag within the bound can never swap two arrivals (9.4 s apart)"


@pytest.mark.parametrize(("late", "valid"), [(0.0, True), (2.9, True), (3.0, True), (3.001, False), (150.8, False)])
def test_a_run_that_submits_later_than_the_bound_is_labelled_invalid(late, valid):
    jobs = [tj("a", 0), tj("b", 100)]
    events = sorted(life("a", 0.0, 1.0) + life("b", 100.0 + late, 200.0), key=lambda e: e["t_s"])
    s = metrics.derive(events, jobs, {"n": 1}).summary
    assert s["submit_lag_max_s"] == round(late, 3)
    assert s["replay_valid"] is valid


def test_the_label_never_drops_or_changes_a_number():
    jobs = [tj("a", 0), tj("b", 100)]
    on_time = metrics.derive(sorted(life("a", 0.0, 1.0) + life("b", 100.0, 200.0), key=lambda e: e["t_s"]),
                             jobs, {"n": 1})
    late = metrics.derive(sorted(life("a", 0.0, 1.0) + life("b", 104.0, 200.0), key=lambda e: e["t_s"]),
                          jobs, {"n": 1})
    assert late.summary["replay_valid"] is False and late.summary["n_completed"] == 2
    assert {k for k in late.summary if late.summary[k] != on_time.summary[k]} == \
        {"replay_valid", "submit_lag_max_s", "wait_p50_s", "wait_p95_s", "wait_p50_s_exp", "wait_p95_s_exp",
         "jct_p50_s", "jct_p95_s", "jct_p50_s_exp", "jct_p95_s_exp"}


def test_set_summary_lists_each_repeats_label_and_keeps_its_own_verdict():
    runs = []
    for i, (v, ok) in enumerate(((1.0, True), (1.01, False), (1.02, True))):
        run = {"run_id": f"r{i}", "set_id": "s", "repeat": i, "policy": "default", "trace_id": "t", "speedup": 30,
               "prereg_sha": "p", "simulated": True, "synthetic": True}
        runs.append({"run": run, "summary": {**{k: v for k in collect.HEADLINE}, "replay_valid": ok}})
    s = collect.set_summary(runs)
    assert s["replay_valid"] == [True, False, True] and s["replay_valid_bound_s"] == metrics.REPLAY_LAG_BOUND_S
    assert s["verdict_status"] == "pass", "the label is reported beside the verdict, never folded into it"


def test_new_runs_record_the_host_load_before_their_set():
    prov = {"git_sha": "a", "git_dirty": False, "prereg_sha": "p", "started_at": "2026-12-06T00:00:00Z",
            "host_loadavg": "12.50 20.10 30.00"}
    t = traces.make_trace("t", [tj("a", 0)], seed=-1, generator="t", params={})
    k = replay.run_record(run_id="default-t-s-r0", set_id="s", repeat=0, policy="default", trace=t,
                          trace_sha256="0" * 64, speedup=30, cluster="gcs", capacities={"n": 1},
                          provenance={**prov, "k8s_version": "v1"},
                          outcome=replay.Outcome([], 0.0, "ns", False, 1.0))
    assert k["host_loadavg"] == "12.50 20.10 30.00"
    stamp = {"schema_version": collect.RESULTS_SCHEMA, "ibench_version": "0.2.0"}   # added by the writer
    collect._check({**k, **stamp}, collect.field_sets(k)["run"], "run.json")
    conv = slurm.Conversion([], False, 1.0, 1, 0.01, 0.0)
    s = slurm.run_record(run_id="slurm-backfill-t-s-r0", set_id="s", repeat=0, trace=t, trace_sha256="0" * 64,
                         speedup=30, capacities={"c1": 1}, image_id="sha256:1",
                         provenance={**prov, "slurm_version": "slurm-wlm 24.11.5"}, conv=conv, jobcomp_max_dev_s=0.1)
    assert s["host_loadavg"] == "12.50 20.10 30.00"
    collect._check({**s, **stamp}, collect.field_sets(s)["run"], "run.json")
    old = replay.run_record(run_id="default-t-s-r0", set_id="s", repeat=0, policy="default", trace=t,
                            trace_sha256="0" * 64, speedup=30, cluster="gcs", capacities={"n": 1},
                            provenance={k: v for k, v in prov.items() if k != "host_loadavg"} | {"k8s_version": "v1"},
                            outcome=replay.Outcome([], 0.0, "ns", False, 1.0))
    assert "host_loadavg" not in old, "runs from before the rule keep their run.json fields"
    assert replay.host_loadavg().count(" ") == 2 and all(float(x) >= 0 for x in replay.host_loadavg().split())


def test_every_committed_run_carries_its_label_and_nothing_was_removed():
    rows = [(p.parent.name, json.loads(p.read_text())) for p in sorted((RES / "raw").glob("*/summary.json"))]
    for name, s in rows:
        assert s["replay_valid"] is (s["submit_lag_max_s"] <= metrics.REPLAY_LAG_BOUND_S), name
    by = {n: s["replay_valid"] for n, s in rows}
    assert all(v for n, v in by.items() if n.startswith("default-synthetic-v1-seed42-"))
    first_slurm = "slurm-backfill-trainexp-synthetic-v1-seed42-20261205T202629Z"
    first_kube = "default-trainexp-synthetic-v1-seed42-20261205T211746Z"
    assert [by[f"{first_slurm}-r{i}"] for i in range(3)] == [True, False, False]
    assert [by[f"{first_kube}-r{i}"] for i in range(3)] == [False, False, False]
    manifest = json.loads((RES / "manifest.json").read_text())
    for rid in [f"{first_slurm}-r{i}" for i in range(3)] + [f"{first_kube}-r{i}" for i in range(3)]:
        assert rid in manifest["runs"], "first-set runs stay published"
