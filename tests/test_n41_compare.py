"""N4.1: the train + exp subset trace, the scheduler-aware set summary and the SLURM vs Kubernetes comparison."""
import json
from pathlib import Path

import pytest

from gcs import collect, compare, traces

ROOT = Path(__file__).resolve().parents[1]
PARENT = "synthetic-v1-seed42"
SUBSET = "trainexp-synthetic-v1-seed42"


# ---------- the subset trace ----------


def test_subset_keeps_the_train_and_exp_jobs_unchanged(tmp_path):
    parent = traces.read_trace(ROOT / "traces" / PARENT)
    sub = traces.subset(parent, ("train", "exp"))
    assert sub.meta["trace_id"] == SUBSET
    assert list(sub.jobs) == [j for j in parent.jobs if j.kind in ("train", "exp")]
    assert len(sub.jobs) == 29 and {j.kind for j in sub.jobs} == {"train", "exp"}
    params = json.loads(sub.meta["params"])
    assert params == {"parent": PARENT, "parent_jobs_sha256": parent.meta["jobs_sha256"], "kinds": ["train", "exp"]}
    assert sub.meta["seed"] == 42 and sub.meta["synthetic"] and sub.meta["simulated"]
    assert "SYNTHETIC" in sub.meta["note"] and "subset" in sub.meta["note"]
    assert traces.main(["subset", "--parent", str(ROOT / "traces" / PARENT), "--kinds", "train,exp",
                        "--out", str(tmp_path / SUBSET)]) == 0
    committed = ROOT / "traces" / SUBSET
    for name in ("trace.json", "jobs.jsonl"):
        assert (tmp_path / SUBSET / name).read_bytes() == (committed / name).read_bytes(), name
    with pytest.raises(traces.TraceError, match="kind"):
        traces.subset(parent, ("train", "nope"))


# ---------- the set summary knows its scheduler and what it cannot evaluate ----------


def fake_runs(scheduler, kinds=("train", "exp"), policy="slurm-backfill", trace_id=SUBSET, vals=(1.0, 1.0, 1.0)):
    out = []
    for i, v in enumerate(vals):
        run = {"run_id": f"{policy}-{i}", "set_id": "s", "repeat": i, "policy": policy, "trace_id": trace_id,
               "speedup": 30, "prereg_sha": "p", "simulated": True, "synthetic": True}
        if scheduler != "kubernetes":
            run["scheduler"] = scheduler
        out.append({"run": run, "summary": {**{k: v for k in collect.HEADLINE}},
                    "jobs": [{"job_id": f"j{k}", "kind": k} for k in kinds]})
    return out


def test_set_summary_names_the_scheduler_and_why_inference_is_not_evaluable():
    s = collect.set_summary(fake_runs("slurm"))
    assert s["scheduler"] == "slurm" and "SLURM" in s["note"] and "SIMULATED" in s["note"]
    assert s["verdict"] == ("pass (2 of 3 prereg metrics evaluated; inference p95 not evaluable, no inference jobs in "
                            "this trace)")
    assert set(s["repeatability"]) == {"utilisation", "wait_p95_s", "wait_p95_s_train"}
    assert "no inference jobs" in s["not_evaluable"]["inference_p95_ms"]
    k = collect.set_summary(fake_runs("kubernetes", policy="default"))
    assert k["scheduler"] == "kubernetes" and k["note"].startswith("SIMULATED GPUs on a laptop kind cluster")
    assert k["verdict"].endswith("inference p95 not evaluable, no inference jobs in this trace)")
    full = collect.set_summary(fake_runs("kubernetes", kinds=("train", "infer", "exp"), policy="default"))
    # D-19 approved 2026-12-06: a trace with inference jobs is judged on all 3 prereg metrics. Every repeat of
    # fake_runs has the same values (1.0), so every spread is 0 and the verdict is a pass, pinned literally.
    assert "inference_p95_ms" in full["repeatability"] and full["not_evaluable"] == {}
    assert full["verdict"] == "pass (3 of 3 prereg metrics evaluated)"
    bad = collect.set_summary(fake_runs("slurm", vals=(100.0, 106.0, 102.0)))
    assert bad["verdict_status"] == "fail"


# ---------- the comparison ----------


def test_comparison_is_median_against_median_and_descriptive():
    rows = compare.rows({"wait_p95_s": [10.0, 12.0, 11.0], "utilisation": [0.5, 0.5, 0.6],
                         "partial_gang_gpu_h": [0.0, 0.0, 0.0]},
                        {"wait_p95_s": [20.0, 22.0, 24.0], "utilisation": [0.4, 0.4, 0.4],
                         "partial_gang_gpu_h": [0.5, 0.7, 0.6]})
    assert rows["wait_p95_s"] == {"slurm": {"per_repeat": [10.0, 12.0, 11.0], "median": 11.0},
                                  "kube": {"per_repeat": [20.0, 22.0, 24.0], "median": 22.0},
                                  "diff": -11.0, "diff_pct": -50.0}
    assert rows["utilisation"]["diff"] == pytest.approx(0.1) and rows["utilisation"]["diff_pct"] == pytest.approx(25.0)
    assert rows["partial_gang_gpu_h"]["diff_pct"] == -100.0
    zero = compare.rows({"frag_blocked_s": [1.0, 1.0, 1.0]}, {"frag_blocked_s": [0.0, 0.0, 0.0]})
    assert zero["frag_blocked_s"]["diff_pct"] is None, "no percentage against a zero median"
    assert compare.VERDICT.startswith("descriptive") and "no SLURM threshold" in compare.VERDICT


def test_finish_lag_is_finished_minus_started_minus_duration():
    j = traces.TraceJob(job_id="a-train", kind="train", team="t", queue="training", priority=100, gpus_per_pod=1,
                        gang_size=2, submit_s=0.0, duration_s=100.0, service_ms=None, source="synthetic",
                        source_ref=None, synthetic=True, simulated=True)
    ev = [{"t_s": t, "job_id": "a-train", "pod": p, "event": e}
          for p, t0, t1 in (("a-train-x1", 10.0, 112.0), ("a-train-x2", 20.0, 150.0))
          for t, e in ((t0, "started"), (t1, "finished"), (t1 + 5, "deleted"))]
    assert compare.finish_lag({"events": ev}, {"a-train": j}) == {"p50": 16.0, "p95": 28.6, "max": 30.0}


def test_restricted_baseline_keeps_only_job_level_metrics(tmp_path):
    """The N2.1 baseline restricted to the subset jobs: waits and JCTs of the same jobs (they still queued behind
    the inference jobs), with the cluster-wide metrics left out because the inference load is gone from them."""
    jobs = [traces.TraceJob(job_id=f"{k}{i}", kind=k, team="t", queue="q", priority=0, gpus_per_pod=1,
                            gang_size=1, submit_s=0.0, duration_s=10.0, service_ms=1.0 if k == "infer" else None,
                            source="synthetic", source_ref=None, synthetic=True, simulated=True)
            for i, k in enumerate(("train", "infer", "exp"))]

    def life(j, bound, end):
        return [{"t_s": 0.0, "t_real_s": 0.0, "job_id": j, "pod": None, "event": "submit", "node": None, "gpus": 1,
                 "detail": None}] + [{"t_s": t, "t_real_s": t / 30, "job_id": j, "pod": f"{j}-p", "event": e,
                                      "node": None if e == "created" else "n", "gpus": 1, "detail": None}
                                     for t, e in ((0.1, "created"), (bound, "scheduled"), (bound, "started"),
                                                  (end, "finished"))]
    events = life("train0", 1.0, 11.0) + life("infer1", 11.0, 21.0) + life("exp2", 21.0, 31.0)
    sub = [j for j in jobs if j.kind != "infer"]
    got = compare.restricted_summary(events, sub, {"n": 1})
    assert got["wait_p95_s_train"] == 1.0 and got["wait_p50_s_exp"] == 21.0, "exp waited behind infer"
    assert set(got) == set(compare.JOB_LEVEL)
    assert "utilisation" not in got and "makespan_s" not in got


def test_sets_pair_in_run_order_and_keep_their_own_labels():
    def mk(sched, set_id, vals, valid):
        out = []
        for i, v in enumerate(vals):
            run = {"run_id": f"{sched}-{set_id}-r{i}", "set_id": set_id, "repeat": i, "trace_id": SUBSET,
                   "policy": "slurm-backfill" if sched == "slurm" else "default", "speedup": 30, "prereg_sha": "p",
                   "git_sha": "g", "gpu_mix": "c1=4", "simulated": True, "synthetic": True}
            if sched == "slurm":
                run["scheduler"] = "slurm"
            out.append({"run": run, "events": [], "jobs": [{"job_id": "j", "kind": "train"}],
                        "summary": {**{k: v for k in compare.KEYS + collect.HEADLINE}, "replay_valid": valid[i]}})
        return out
    runs = (mk("slurm", "S2", [2.0] * 3, [True] * 3) + mk("slurm", "S1", [1.0] * 3, [False, True, True])
            + mk("kube", "K1", [10.0] * 3, [True] * 3) + mk("kube", "K2", [20.0] * 3, [True, True, False]))
    got = compare.build_all(runs, ROOT / "traces")
    assert [n for n, _ in got] == [f"slurm-vs-kube-{SUBSET}-set1", f"slurm-vs-kube-{SUBSET}-set2"]
    (_, one), (_, two) = got
    assert (one["sets"]["slurm"]["set_id"], one["sets"]["kube"]["set_id"]) == ("S1", "K1")
    assert (two["sets"]["slurm"]["set_id"], two["sets"]["kube"]["set_id"]) == ("S2", "K2")
    assert one["rows"]["wait_p95_s"]["slurm"]["median"] == 1.0 and two["rows"]["wait_p95_s"]["kube"]["median"] == 20.0
    assert one["sets"]["slurm"]["replay_valid"] == [False, True, True]
    assert two["sets"]["kube"]["replay_valid"] == [True, True, False]


def test_committed_comparisons_pair_the_sets_in_order_and_never_pool_them():
    """One file per pair: the n-th SLURM set against the n-th kube set, each with its own verdicts and labels."""
    raw = [json.loads(p.read_text()) for p in (ROOT / "results" / "raw").glob("*/run.json")]
    ids = {side: sorted({r["set_id"] for r in raw if r["trace_id"] == SUBSET and pred(r)})
           for side, pred in (("slurm", lambda r: r.get("scheduler") == "slurm"),
                              ("kube", lambda r: r.get("scheduler", "kubernetes") == "kubernetes"))}
    paths = sorted((ROOT / "results" / "comparisons").glob(f"slurm-vs-kube-{SUBSET}-set*.json"))
    assert [p.name for p in paths] == [f"slurm-vs-kube-{SUBSET}-set{n}.json"
                                       for n in range(1, min(len(ids["slurm"]), len(ids["kube"])) + 1)]
    assert len(paths) >= 1 and not (ROOT / "results" / "comparisons" / f"slurm-vs-kube-{SUBSET}.json").exists()
    prereg = (ROOT / "docs" / "prereg.md").read_text()
    assert "slurm" not in prereg.lower(), "the prereg sets no SLURM threshold; the comparison stays descriptive"
    built = dict(compare.build_all([collect.verify_run(d, ROOT / "traces")
                                    for d in sorted((ROOT / "results" / "raw").iterdir()) if d.is_dir()],
                                   ROOT / "traces"))
    assert sorted(built) == [p.stem for p in paths]
    for n, path in enumerate(paths, start=1):
        c = json.loads(path.read_text())
        assert c == json.loads(json.dumps(built[path.stem])), f"{path.name} does not follow from the runs"
        assert c["pair"] == n and c["verdict"] == compare.VERDICT and c["pairing"] == compare.PAIRING
        assert c["trace_id"] == SUBSET and c["parent_trace_id"] == PARENT and c["subset_kinds"] == ["train", "exp"]
        assert c["simulated"] is True and c["synthetic"] is True
        sl, ku = c["sets"]["slurm"], c["sets"]["kube"]
        assert (sl["set_id"], ku["set_id"]) == (ids["slurm"][n - 1], ids["kube"][n - 1])
        assert sl["scheduler"] == "slurm" and ku["scheduler"] == "kubernetes" and sl["speedup"] == ku["speedup"] == 30
        for name, side in (("slurm", sl), ("kube", ku)):
            assert len(side["runs"]) == 3
            per = [json.loads((ROOT / "results" / "raw" / r / "summary.json").read_text()) for r in side["runs"]]
            assert side["replay_valid"] == [p["replay_valid"] for p in per]
            summ = json.loads((ROOT / "results" / "summaries" / f"{side['policy']}-{SUBSET}-{side['set_id']}.json")
                              .read_text())
            assert c["repeatability"][name] == side["repeatability"] == summ["verdict"], "each set's own verdict"
            for k, row in c["rows"].items():
                assert row[name]["per_repeat"] == [p[k] for p in per], (name, k)
            assert len(side["finish_lag_s"]) == 3 and all(f["p50"] is not None for f in side["finish_lag_s"])
        for k in ("wait_p50_s", "wait_p95_s", "wait_p95_s_train", "jct_p50_s", "jct_p95_s", "utilisation",
                  "fragmentation_mean", "makespan_s", "fairness_jain_team"):
            assert k in c["rows"], k
        ctx = c["context_restricted_baseline"]
        assert len(ctx["runs"]) == 3 and all(PARENT in r and SUBSET not in r for r in ctx["runs"])
        assert "not comparable" in ctx["note"] and "inference" in ctx["note"]
        assert set(ctx["rows"]) == set(compare.JOB_LEVEL)
