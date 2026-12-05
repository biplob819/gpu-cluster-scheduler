"""N4.1: the committed SLURM and kube runs on the subset trace: complete, traceable, cross-checked, logged."""
import json
import subprocess
from pathlib import Path

from gcs import collect, slurm, traces

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
SUBSET = "trainexp-synthetic-v1-seed42"


def runs(scheduler):
    out = [json.loads(p.read_text()) for p in sorted((RES / "raw").glob("*/run.json"))]
    return [r for r in out if r["trace_id"] == SUBSET and r.get("scheduler", "kubernetes") == scheduler]


def complete_sets(rs):
    sets = {}
    for r in rs:
        sets.setdefault(r["set_id"], []).append(r)
    return [s for s in sets.values() if sorted(r["repeat"] for r in s) == [0, 1, 2]]


def test_three_slurm_and_three_kube_repeats_ran_the_whole_subset():
    t = traces.read_trace(ROOT / "traces" / SUBSET)
    sha = traces.sha256_file(ROOT / "traces" / SUBSET / "jobs.jsonl")
    for scheduler in ("slurm", "kubernetes"):
        sets = complete_sets(runs(scheduler))
        assert sets, f"{scheduler}: want a complete set of 3 repeats"
        for r in [r for s in sets for r in s]:
            s = json.loads((RES / "raw" / r["run_id"] / "summary.json").read_text())
            assert r["trace_sha256"] == sha and r["speedup"] == 30 and r["timed_out"] is False
            assert s["n_completed"] == s["n_jobs"] == len(t.jobs) == 29, r["run_id"]
            assert r["gpus_total"] == 16 and r["gpu_mix"] in ("c1=4,c2=4,c3=8",
                                                              "gcs-worker=4,gcs-worker2=4,gcs-worker3=8")
    for r in runs("slurm"):
        assert r["policy"] == "slurm-backfill" and r["slurm_version"] == f"slurm-wlm {slurm.SLURM_VERSION}"
        assert r["image"].startswith(slurm.IMAGE + "@sha256:") and r["gpu_mix"] == "c1=4,c2=4,c3=8"
        assert r["slurm_conf_sha256"] == slurm.conf_sha256()


def test_polled_times_agree_with_slurms_own_job_records():
    """jobcomp (SLURM's completion log, whole seconds) against the agent's polled start and end times."""
    for r in runs("slurm"):
        d = RES / "raw" / r["run_id"]
        rows = slurm.read_jobcomp(d)
        assert sorted(x["job_id"] for x in rows) == sorted(j.job_id for j in traces.read_trace(
            ROOT / "traces" / SUBSET).jobs)
        assert all(x["state"] == "COMPLETED" for x in rows)
        # SLURM records whole seconds (up to 1 s early against the true time); the agent sees a change up to one
        # poll plus one squeue call late, and a job's end only after COMPLETING: 2 s bounds both. (Chosen after the
        # first set, whose r2 ran under host load and gave 1.93 s; see RUN-STATE.)
        assert 0 <= r["jobcomp_max_dev_s"] <= 2.0, r["run_id"]


def test_runs_trace_to_a_clean_commit_and_the_prereg():
    for r in runs("slurm") + runs("kubernetes"):
        assert r["git_dirty"] is False, r["run_id"]
        anc = subprocess.run(["git", "merge-base", "--is-ancestor", r["git_sha"], "HEAD"], cwd=ROOT, check=False)
        assert anc.returncode == 0, r["run_id"]
        text = subprocess.run(["git", "show", f"{r['prereg_sha']}:docs/prereg.md"], cwd=ROOT, check=True,
                              capture_output=True, text=True).stdout
        assert collect.REPEAT_RULE in text


def test_compute_log_lists_every_subset_run():
    log = (ROOT / "docs" / "compute-log.md").read_text()
    rs = runs("slurm") + runs("kubernetes")
    assert len(rs) >= 6
    for r in rs:
        assert r["run_id"] in log, r["run_id"]
