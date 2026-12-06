"""N4.1: the caveats in README, D-13/D-14 and results/annotations.json quote numbers that the committed results and
trace give (verification findings, 2026-12-06)."""
import json
import math
import re
from pathlib import Path

import pytest

from gcs import slurm, traces

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "results" / "raw"
TRACE_ID = "trainexp-synthetic-v1-seed42"
SL1, SL2 = (f"slurm-backfill-{TRACE_ID}-{s}" for s in ("20261205T202629Z", "20261206T043006Z"))
KU1, KU2 = (f"default-{TRACE_ID}-{s}" for s in ("20261205T211746Z", "20261206T045113Z"))
README = (ROOT / "README.md").read_text()
DECISIONS = (ROOT / "docs" / "decisions.md").read_text()
ANN = json.loads((ROOT / "results" / "annotations.json").read_text())
TRACE = {j.job_id: j for j in traces.read_trace(ROOT / "traces" / TRACE_ID).jobs}


def flat(text):
    return re.sub(r"\s+", " ", text)


def section(text, start, end):
    return flat(text[text.index(start):text.index(end, text.index(start))])


def jobs(run_id):
    """Per job: submit, latest scheduled (gang bound), latest end, nodes, and whether it ever pended."""
    out = {}
    for ln in (RAW / run_id / "events.jsonl").read_text().splitlines():
        e = json.loads(ln)
        j = out.setdefault(e["job_id"], {"nodes": set(), "pended": False})
        if e["event"] == "submit":
            j["sub"] = e["t_s"]
        elif e["event"] == "pending":
            j["pended"] = True
        elif e["event"] == "scheduled":
            j["b"] = max(j.get("b", -1), e["t_s"])
            j["nodes"].add(e["node"])
        elif e["event"] in ("finished", "failed"):
            j["e"] = max(j.get("e", -1), e["t_s"])
    return out


def jid(prefix):
    return next(k for k in TRACE if k.startswith(prefix))


def limit_s(job):
    return slurm.time_limit_min(job.duration_s, 30.0) * 60


def out_of_order(run_id):
    """Jobs that started while a job of equal or higher priority submitted before them was still pending."""
    J = jobs(run_id)
    return sorted(j for j, x in J.items()
                  if any(k != j and TRACE[k].priority >= TRACE[j].priority and y["sub"] < x["sub"] <= x["b"] < y["b"]
                         for k, y in J.items()))


def lag(run_id):
    return json.loads((RAW / run_id / "summary.json").read_text())["submit_lag_max_s"]


def test_d13_states_the_time_limit_overestimate_the_subset_gives():
    runs = [j.duration_s / 30 for j in TRACE.values()]
    ratios = [limit_s(j) / (j.duration_s / 30) for j in TRACE.values()]
    d13 = section(DECISIONS, "## D-13", "## D-14")
    assert f"{min(runs):.0f}-{max(runs):.0f} s run" in d13
    assert f"{min(ratios):.2f}x to {max(ratios):.1f}x" in d13
    assert "2x to 6x" not in d13


def test_readme_says_backfill_relies_on_the_declared_time_limits_with_the_set2_r0_example():
    J = jobs(f"{SL2}-r0")
    j024, j026, j032, j034 = (J[jid(p)] for p in ("j024", "j026", "j032", "j034"))
    predicted = j024["b"] + limit_s(TRACE[jid("j024")]) * 30
    delay = j026["b"] - j024["e"]
    assert j032["nodes"] == j034["nodes"] == {"c3"} and j024["b"] < j032["b"] < j024["e"] < j032["e"]
    counts = {len(out_of_order(f"{s}-r{r}")) for s in (SL1, SL2) for r in range(3)}
    assert counts == {10}
    caveat = section(README, "**Backfill relies on the declared time limits.**", "\n- ")
    assert f"{predicted:,.0f}" in caveat and f"{j024['e']:,.0f}" in caveat
    assert f"about {round(delay, -1):,.0f} trace s" in caveat
    assert "j032" in caveat and "j034" in caveat and "c3" in caveat
    assert "10 jobs" in caveat and "every SLURM run" in caveat


def test_readme_puts_slurms_higher_p50_under_compression_artefacts_not_priority():
    waits = {s: [x["b"] - x["sub"] for r in range(3) for x in jobs(f"{s}-r{r}").values() if not x["pended"]]
             for s in (SL2,)}
    w = waits[SL2]
    prio = section(README, "**Priority is not the same on both sides.**", "\n- ")
    comp = section(README, "**Compression artefacts differ.**", "\n- ")
    assert "p50" not in prio
    assert "p50" in comp and f"{min(w):.0f} to {max(w):.0f} trace s" in comp
    assert "not priority" in comp


def test_kube_set2_annotation_names_the_r0_placement_and_its_delay():
    J = [jobs(f"{KU2}-r{r}") for r in range(3)]
    assert J[0][jid("j024")]["nodes"] == {"gcs-worker3"}
    assert all(len(J[r][jid("j024")]["nodes"]) == 2 for r in (1, 2))
    extra = {p: J[0][jid(p)]["b"] - J[0][jid(p)]["sub"] - (J[1][jid(p)]["b"] - J[1][jid(p)]["sub"])
             for p in ("j031", "j026")}
    assert all(abs(v - 536) < 1 for v in extra.values()), extra
    text = flat(json.dumps(ANN[KU2]))
    assert "j024" in text and "worker3" in text and "536" in text and "tie-break" in text


def test_kube_set1_annotation_is_current_and_does_not_overclaim():
    text = flat(json.dumps(ANN[KU1]))
    assert "never started" not in text and "That is why the set fails" not in text
    assert "D-15" in text and "published separately" in text
    p95 = [json.loads((RAW / f"{KU1}-r{r}" / "summary.json").read_text())["wait_p95_s"] for r in (1, 2)]
    assert f"{100 * (max(p95) - min(p95)) / min(p95):.1f}%" in text


@pytest.mark.parametrize("run_id", [f"{SL1}-r1", f"{KU1}-r1"])
def test_runs_just_above_the_validity_bound_are_called_out(run_id):
    v = lag(run_id)
    assert 3.0 < v < 3.6
    set1 = section(README, "**Set 1 ran under heavy host load**", "\n- ")
    assert f"{v:.3f}" in set1
    assert f"{v:.3f}" in flat(json.dumps(ANN[run_id.rsplit("-r", 1)[0]]))


def test_docs_name_the_per_pair_comparison_files_not_the_old_single_file():
    old = f"slurm-vs-kube-{TRACE_ID}.json"
    for path in ("specs/N4.1-slurm/spec.md", "docs/decisions.md", "README.md"):
        assert old not in (ROOT / path).read_text(), path
    assert f"slurm-vs-kube-{TRACE_ID}-set<n>.json" in section(DECISIONS, "## D-14", "## D-15")


def test_time_limits_round_up_to_whole_minutes():
    assert all(limit_s(j) == math.ceil((j.duration_s / 30 + 15) / 60) * 60 for j in TRACE.values())
