"""N2.1: the committed default-scheduler baseline. Every number in results/ re-derives from its events, every
file matches the manifest, and the run is traceable to the prereg, the trace and the compute log."""
import json
import subprocess
from pathlib import Path

from gcs import collect, metrics, traces

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
TRACE_ID = "synthetic-v1-seed42"
REPEAT_RULE = ("Across 3 repeats of the same policy on the same trace, utilisation, p95 wait and inference p95 "
               "agree within 5% ((max - min) / median).")


def baseline_runs():
    runs = [json.loads(p.read_text()) for p in sorted((RES / "raw").glob("*/run.json"))]
    return [r for r in runs if r["policy"] == "default" and r["trace_id"] == TRACE_ID]


def test_report_re_derives_every_committed_number():
    """`python -m gcs.collect report --check` passes on the committed tree: jobs, nodes and summaries follow
    from events.jsonl, every sha256 in the manifest matches, and the cross-repeat summaries match the runs."""
    manifest = collect.report(RES, ROOT / "traces", write=False)
    on_disk = json.loads((RES / "manifest.json").read_text())
    assert manifest == on_disk


def test_baseline_is_three_complete_repeats_of_the_default_scheduler():
    runs = baseline_runs()
    sets = {}
    for r in runs:
        sets.setdefault(r["set_id"], []).append(r)
    complete = [s for s in sets.values() if sorted(r["repeat"] for r in s) == [0, 1, 2]]
    assert complete, f"no set with repeats 0, 1, 2 among {sorted(sets)}"
    t = traces.read_trace(ROOT / "traces" / TRACE_ID)
    for s in complete:
        for r in s:
            assert r["trace_sha256"] == traces.sha256_file(ROOT / "traces" / TRACE_ID / "jobs.jsonl")
            assert r["timed_out"] is False and r["speedup"] == s[0]["speedup"]
            summary = json.loads((RES / "raw" / r["run_id"] / "summary.json").read_text())
            assert summary["n_completed"] == summary["n_jobs"] == len(t.jobs)
            assert r["gpus_total"] == 16 and r["image"] and r["k8s_version"].startswith("v")


LABEL = {"utilisation": "utilisation", "wait_p95_s": "p95 wait", "wait_p95_s_train": "training p95 wait",
         "inference_p95_ms": "inference p95"}


def test_cross_repeat_summary_states_the_prereg_verdict():
    paths = sorted((RES / "summaries").glob(f"default-{TRACE_ID}-*.json"))
    assert paths, "no baseline summary committed"
    for path in paths:
        s = json.loads(path.read_text())
        per_run = [json.loads((RES / "raw" / rid / "summary.json").read_text()) for rid in s["runs"]]
        assert s["repeatability"] == metrics.repeatability(per_run, list(s["repeatability"]))
        # D-19 approved 2026-12-06: the inference p95 is the third prereg metric (the verdict changed from
        # "pass (2 of 3 prereg metrics; inference p95 not evaluable, D-9)"; README and N2.1 RUN-STATE say why)
        assert set(s["repeatability"]) == {"utilisation", "wait_p95_s", "wait_p95_s_train", "inference_p95_ms"}
        assert s["repeatability"]["inference_p95_ms"]["values"] == [r["inference_p95_ms"] for r in per_run]
        assert s["prereg_rule"] == REPEAT_RULE
        verdicts = [v["within_5pct"] for v in s["repeatability"].values()]
        status = "incomplete" if len(s["runs"]) < 3 else "pass" if all(verdicts) else "fail"
        assert s["verdict_status"] == status
        outside = [f"{LABEL[k]} outside 5%: {100 * v['spread']:.2f}%" for k, v in s["repeatability"].items()
                   if not v["within_5pct"]]
        assert s["verdict"] == f"{status} (3 of 3 prereg metrics evaluated" + "".join(f"; {o}" for o in outside) + ")"
        assert s["not_evaluable"] == {}


def test_baseline_states_why_repeats_differ_and_that_the_pass_is_fragile():
    """The planned 3 repeats are the prereg verdict; the verifier's extra repeat is quoted, not committed."""
    [s] = [json.loads(p.read_text()) for p in (RES / "summaries").glob(f"default-{TRACE_ID}-*.json")]
    a = s["annotations"]
    assert "random" in a["spread_cause"] and "equally" in a["spread_cause"]
    v = a["verification_repeat"]
    assert v["part_of_prereg_set"] is False and v["wait_p95_s"] == 4077
    assert "2 of 4" in v["effect"]
    assert len(s["runs"]) == 3 and len(baseline_runs()) == 3, "the verifier's run is not a committed result"
    readme = (ROOT / "README.md").read_text()
    assert f"**{s['verdict']}**" in readme, "the README states the committed verdict"
    assert "pass (2 of 3 prereg metrics; inference p95 not evaluable, D-9)" in readme, "and, dated, the old one"
    assert "Note, 2026-12-06: this verdict changed" in readme and "D-19" in readme
    assert "verifier re-run, not part of the prereg set" in readme and "2 of 4" in readme
    run_state = (ROOT / "specs" / "N2.1-replay" / "RUN-STATE.md").read_text()
    for text in (readme, run_state):
        assert "at random among equally" in text, "the cause of the spread is the scheduler's random tie-break"


def test_runs_name_a_prereg_commit_that_holds_the_thresholds():
    runs = baseline_runs()
    assert runs, "no baseline runs committed"
    for r in runs:
        text = subprocess.run(["git", "show", f"{r['prereg_sha']}:docs/prereg.md"], cwd=ROOT, check=True,
                              capture_output=True, text=True).stdout
        assert REPEAT_RULE in text
        anc = subprocess.run(["git", "merge-base", "--is-ancestor", r["git_sha"], "HEAD"], cwd=ROOT, check=False)
        assert anc.returncode == 0, f"{r['run_id']} ran on {r['git_sha']}, which is not in this history"
        assert r["git_dirty"] is False, f"{r['run_id']} ran on uncommitted code"


def test_compute_log_lists_every_baseline_run():
    log = (ROOT / "docs" / "compute-log.md").read_text()
    runs = baseline_runs()
    assert runs
    for r in runs:
        assert r["run_id"] in log, f"{r['run_id']} missing from docs/compute-log.md"
