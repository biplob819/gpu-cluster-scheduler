"""N3.1: the prereg thresholds evaluated from set summaries (wording proposed in specs/N3.1-policies/spec.md,
"Prereg evaluation"; approved by the engineering manager as D-22). Published pass or fail."""
from pathlib import Path

import pytest

from gcs import verdicts

ROOT = Path(__file__).resolve().parents[1]
BASE_U, BASE_TRAIN = 0.653774, 5542.604


def summary(policy, util, train, infer=(None, None, None), status="pass", set_id="s1", n=3, useful=None,
            lost=0.0, partial=0.0, down=(None, None, None), before=(None, None, None), bind=(None, None, None),
            worst=(None, None, None), model=None):
    useful = util if useful is None else useful
    # as collect writes it: a set the model was applied to carries latency_model
    model = model or ("D-19 v1, synthetic service_ms" if any(v is not None for v in infer) else None)
    return {"policy": policy, "scheduler": "kubernetes", "trace_id": "synthetic-v1-seed42", "set_id": set_id,
            "runs": [f"{policy}-r{i}" for i in range(n)], "verdict_status": status, "verdict": f"{status} (...)",
            "medians": {"utilisation": util, "useful_utilisation": useful, "wait_p95_s_train": train,
                        "lost_gpu_h": lost, "partial_gang_gpu_h": partial, "inference_p95_ms": None},
            "per_repeat": {"utilisation": [util] * n, "useful_utilisation": [useful] * n,
                           "wait_p95_s_train": [train] * n, "inference_p95_ms": list(infer)[:n],
                           "inference_down_frac": list(down)[:n], "lost_gpu_h": [lost] * n,
                           "inference_down_frac_before_bind": list(before)[:n],
                           "inference_down_frac_bind_to_start": list(bind)[:n],
                           "inference_worst_job_p95_ms": list(worst)[:n]},
            **({"latency_model": model} if model else {})}


def all_sets(**over):
    base = {"default": summary("default", BASE_U, BASE_TRAIN, status="pass"),
            "gang": summary("gang", 0.70, 3800.0), "pack": summary("pack", 0.76, 5000.0),
            "spread": summary("spread", 0.66, 5400.0), "timeslice": summary("timeslice", 0.60, 6000.0),
            "quota-preempt": summary("quota-preempt", 0.74, 5200.0, infer=(560.0, 548.1, 990.0))}
    base.update(over)
    return [s for s in base.values() if s is not None]


def test_every_threshold_passes_on_numbers_that_meet_it():
    v = verdicts.evaluate(all_sets(), "synthetic-v1-seed42")
    t = v["thresholds"]
    assert t["utilisation"]["status"] == "pass" and t["utilisation"]["best_policy"] == "pack"
    assert t["utilisation"]["gain_points"] == pytest.approx(10.6226, abs=1e-4)
    assert t["gang"]["status"] == "pass" and t["gang"]["limit_s"] == pytest.approx(0.7 * BASE_TRAIN)
    assert t["inference"]["status"] == "pass" and t["inference"]["per_repeat"] == [560.0, 548.1, 990.0]
    assert v["baseline_set"] == "s1" and v["service_times"] == "synthetic"
    assert v["simulated"] is True and v["synthetic"] is True


def test_each_threshold_fails_just_past_its_limit():
    t = verdicts.evaluate(all_sets(pack=summary("pack", 0.7537, 5000.0)), "synthetic-v1-seed42")["thresholds"]
    assert t["utilisation"]["status"] == "fail", "pack is still best, at 9.99 points"
    assert t["utilisation"]["best_policy"] == "pack" and t["utilisation"]["gain_points"] < 10
    t = verdicts.evaluate(all_sets(gang=summary("gang", 0.7, 3880.0)), "synthetic-v1-seed42")["thresholds"]
    assert t["gang"]["status"] == "fail", "3,880 s is above 70% of 5,542.604 s (3,879.823 s)"
    t = verdicts.evaluate(all_sets(**{"quota-preempt": summary("quota-preempt", 0.7, 5000.0,
                                                               infer=(400.0, 1000.0, 500.0))}),
                          "synthetic-v1-seed42")["thresholds"]
    assert t["inference"]["status"] == "fail", "1000 ms in one repeat is not under 1000 ms"


def test_a_null_inference_repeat_fails_and_an_unapproved_model_is_not_evaluable():
    t = verdicts.evaluate(all_sets(**{"quota-preempt": summary("quota-preempt", 0.7, 5000.0,
                                                               infer=(400.0, None, 500.0))}),
                          "synthetic-v1-seed42")["thresholds"]
    assert t["inference"]["status"] == "fail" and "null" in t["inference"]["verdict"]
    t = verdicts.evaluate(all_sets(**{"quota-preempt": summary("quota-preempt", 0.7, 5000.0)}),
                          "synthetic-v1-seed42")["thresholds"]
    assert t["inference"]["status"] == "not evaluable" and "D-19" in t["inference"]["verdict"]


def test_missing_or_duplicate_sets_leave_a_threshold_incomplete():
    t = verdicts.evaluate(all_sets(spread=None), "synthetic-v1-seed42")["thresholds"]
    assert t["utilisation"]["status"] == "incomplete" and "spread" in t["utilisation"]["verdict"]
    assert t["gang"]["status"] == "pass", "the gang threshold needs only gang and the baseline"
    t = verdicts.evaluate(all_sets(gang=summary("gang", 0.7, 3800.0, n=2, status="incomplete")),
                          "synthetic-v1-seed42")["thresholds"]
    assert t["gang"]["status"] == "incomplete"
    sets = all_sets() + [summary("gang", 0.71, 3700.0, set_id="s2")]
    t = verdicts.evaluate(sets, "synthetic-v1-seed42")["thresholds"]
    assert t["gang"]["status"] == "incomplete" and "D-15" in t["gang"]["verdict"]
    t = verdicts.evaluate(all_sets(default=None), "synthetic-v1-seed42")["thresholds"]
    assert {v["status"] for v in t.values()} == {"incomplete"}


def test_a_set_that_fails_the_repeat_rule_still_counts_and_says_so():
    t = verdicts.evaluate(all_sets(pack=summary("pack", 0.76, 5000.0, status="fail")),
                          "synthetic-v1-seed42")["thresholds"]
    assert t["utilisation"]["status"] == "pass" and "5% rule: fail" in t["utilisation"]["verdict"]


def test_each_threshold_quotes_the_prereg_line_it_evaluates():
    prereg = (ROOT / "docs" / "prereg.md").read_text()
    v = verdicts.evaluate(all_sets(), "synthetic-v1-seed42")
    for t in v["thresholds"].values():
        assert t["prereg"] in prereg
    assert verdicts.PREREG == {
        "utilisation": "The best policy raises GPU utilisation by at least 10 points over the baseline on the "
                       "replayed trace.",
        "gang": "p95 wait time for multi-GPU training jobs falls by at least 30% with gang scheduling.",
        "inference": "Inference p95 latency stays under 1000 ms with preemption on."}
    assert verdicts.N31_POLICIES == ("gang", "pack", "spread", "timeslice", "quota-preempt")


def test_the_utilisation_verdict_says_whether_the_pass_depends_on_lost_work():
    """D-22 / EM 2026-12-06: D-9's utilisation stays the headline; the verdict says when the 10-point pass holds only
    because preempted (lost) GPU time counts as allocated."""
    lossy = summary("pack", 0.76, 5000.0, useful=0.70, lost=3.5)
    u = verdicts.evaluate(all_sets(pack=lossy), "synthetic-v1-seed42")["thresholds"]["utilisation"]
    assert u["status"] == "pass" and u["depends_on_lost_work"] is True
    assert u["useful_gain_points"] == pytest.approx(100 * (0.70 - BASE_U), abs=1e-4)
    assert "the pass depends on lost work" in u["verdict"]
    assert "useful utilisation 0.7 vs baseline 0.653774 (+4.62 points)" in u["verdict"]
    u = verdicts.evaluate(all_sets(), "synthetic-v1-seed42")["thresholds"]["utilisation"]
    assert u["status"] == "pass" and u["depends_on_lost_work"] is False
    assert "the pass holds on useful utilisation too" in u["verdict"]
    u = verdicts.evaluate(all_sets(pack=summary("pack", 0.70, 5000.0, useful=0.60)),
                          "synthetic-v1-seed42")["thresholds"]["utilisation"]
    assert u["status"] == "fail" and u["depends_on_lost_work"] is False and "lost work" not in u["verdict"]


def test_the_verdict_file_tabulates_every_policy_with_its_setup_and_partial_gang_waste():
    sets = all_sets(timeslice=summary("timeslice", 0.60, 6000.0, partial=2.0))
    v = verdicts.evaluate(sets, "synthetic-v1-seed42")
    rows = v["policies"]
    assert list(rows) == ["default", *verdicts.N31_POLICIES]
    assert rows["timeslice"]["partial_gang_gpu_h"] == 2.0
    assert rows["timeslice"]["setup"] == "12 dedicated GPUs plus 8 time-shared slots on 4 GPUs (gcs-worker2, D-21)"
    for p, r in rows.items():
        assert set(r) >= {"set_id", "utilisation", "useful_utilisation", "wait_p95_s_train", "partial_gang_gpu_h",
                          "lost_gpu_h", "inference_p95_ms", "repeat_verdict", "setup"}, p


def test_the_inference_verdict_publishes_the_down_time_it_needs():
    q = summary("quota-preempt", 0.74, 5200.0, infer=(560.0, 548.1, 990.0), down=(0.01, 0.02, 0.049))
    i = verdicts.evaluate(all_sets(**{"quota-preempt": q}), "synthetic-v1-seed42")["thresholds"]["inference"]
    assert i["down_frac_per_repeat"] == [0.01, 0.02, 0.049]
    assert "under about 5%" in i["verdict"] and "[0.01, 0.02, 0.049]" in i["verdict"]


def test_a_set_marked_incomplete_never_counts_whatever_its_run_count():
    """Mutation follow-up (L-2): verdicts read committed summary files; one that says `incomplete` is left out even
    if it lists 3 runs (collect marks a set incomplete only below 3 runs, so this guards the files, not the code)."""
    t = verdicts.evaluate(all_sets(gang=summary("gang", 0.70, 3800.0, status="incomplete")),
                          "synthetic-v1-seed42")["thresholds"]
    assert t["gang"]["status"] == "incomplete" and "no complete set of gang" in t["gang"]["verdict"]
    assert "gang" not in verdicts.evaluate(all_sets(gang=summary("gang", 0.7, 3800.0, status="incomplete")),
                                           "synthetic-v1-seed42")["policies"]


def test_make_report_prints_a_policies_verdict_file():
    """Found by the first `make report` after the measured sets: the printer assumed every comparison file was a
    SLURM-vs-kube one and raised KeyError on the policies verdict file."""
    from gcs import collect
    v = verdicts.evaluate(all_sets(), "synthetic-v1-seed42")
    line = collect.describe_comparison("policies-synthetic-v1-seed42.json", v)
    for k in ("utilisation", "gang", "inference"):
        assert f"{k} {v['thresholds'][k]['status']}" in line
    slurm = {"verdict": "descriptive", "rows": {k: {"slurm": {"median": 1}, "kube": {"median": 2}}
                                                for k in ("wait_p95_s", "utilisation", "makespan_s")}}
    assert collect.describe_comparison("slurm-vs-kube-x.json", slurm).startswith("slurm-vs-kube-x.json: descriptive")


def test_all_null_inference_repeats_fail_when_the_model_was_applied():
    """D-19: a null p95 means the 95th percentile request was never served, a fail. Only a set the model was not
    applied to (no `latency_model`) is not evaluable."""
    applied = summary("quota-preempt", 0.7, 5000.0, infer=(None, None, None), model="D-19 v1, synthetic service_ms")
    i = verdicts.evaluate(all_sets(**{"quota-preempt": applied}), "synthetic-v1-seed42")["thresholds"]["inference"]
    assert i["status"] == "fail" and "never served" in i["verdict"]
    unapplied = summary("quota-preempt", 0.7, 5000.0, infer=(None, None, None))
    i = verdicts.evaluate(all_sets(**{"quota-preempt": unapplied}), "synthetic-v1-seed42")["thresholds"]["inference"]
    assert i["status"] == "not evaluable"


def test_the_inference_verdict_publishes_the_down_split_and_the_worst_job():
    q = summary("quota-preempt", 0.74, 5200.0, infer=(560.0, 548.1, 990.0), down=(0.01, 0.02, 0.049),
                before=(0.004, 0.02, 0.04), bind=(0.006, 0.0, 0.009), worst=(600.0, 700.0, 990.0))
    i = verdicts.evaluate(all_sets(**{"quota-preempt": q}), "synthetic-v1-seed42")["thresholds"]["inference"]
    assert i["down_before_bind_per_repeat"] == [0.004, 0.02, 0.04]
    assert i["down_bind_to_start_per_repeat"] == [0.006, 0.0, 0.009]
    assert i["worst_job_p95_per_repeat"] == [600.0, 700.0, 990.0]
    assert "before bind [0.004, 0.02, 0.04]" in i["verdict"] and "bind to start [0.006, 0.0, 0.009]" in i["verdict"]
    assert "worst job p95 [600.0, 700.0, 990.0]" in i["verdict"]


def test_the_verdict_file_says_d22_approved_the_reading_and_tabulates_the_worst_job():
    v = verdicts.evaluate(all_sets(), "synthetic-v1-seed42")
    assert "D-22" in v["note"] and "approved" in v["note"] and "proposed" not in v["note"]
    assert all("inference_worst_job_p95_ms" in r for r in v["policies"].values())


def test_the_median_repeat_down_split_adds_up_and_the_column_medians_stay():
    q = summary("quota-preempt", 0.74, 5200.0, infer=(560.0, 548.1, 990.0), down=(0.03, 0.01, 0.02),
                before=(0.025, 0.004, 0.019), bind=(0.005, 0.006, 0.001))
    r = verdicts.evaluate(all_sets(**{"quota-preempt": q}), "synthetic-v1-seed42")["policies"]["quota-preempt"]
    assert r["down_split_median_repeat"] == {"repeat": 2, "inference_down_frac": 0.02, "before_bind": 0.019,
                                             "bind_to_start": 0.001}
    assert "inference_down_frac_before_bind" in r and "inference_down_frac_bind_to_start" in r
    assert verdicts.down_split_median_repeat(summary("gang", 0.7, 5000.0)) is None
