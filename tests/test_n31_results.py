"""N3.1 contract proof: the measured policy sets (3 repeats per policy on synthetic-v1-seed42, x30, 16 SIMULATED GPUs)
are committed with the prereg thresholds evaluated pass or fail.

The proof skips, visibly, only while no N3.1 verdict file is committed. `proofs-run` fails any skipped proof, so
N3.1 cannot converge until the measured sets land, and they wait for the engineering manager's approval of D-19
and the prereg reading (specs/N3.1-policies/spec.md). Smoke runs never count."""
import json
from pathlib import Path

import pytest

from gcs import verdicts

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
TRACE_ID = "synthetic-v1-seed42"
VERDICT = RES / "comparisons" / f"policies-{TRACE_ID}.json"


def test_policy_sets_are_committed_with_every_prereg_threshold_evaluated():
    summaries = [json.loads(p.read_text()) for p in sorted((RES / "summaries").glob("*.json"))]
    measured = [s for s in summaries if s["policy"] in verdicts.N31_POLICIES and s["trace_id"] == TRACE_ID]
    if not VERDICT.exists() and not measured:
        pytest.skip("waiting for the engineering manager's approval, then the measured N3.1 sets: no "
                    f"results/comparisons/policies-{TRACE_ID}.json committed yet")
    assert VERDICT.exists(), "N3.1 sets are committed without their verdict file (make report)"
    committed = json.loads(VERDICT.read_text())
    assert committed == verdicts.evaluate(summaries, TRACE_ID), "the verdict file re-derives from the summaries"
    assert set(committed["thresholds"]) == set(verdicts.PREREG)
    for name, t in committed["thresholds"].items():
        assert t["status"] in ("pass", "fail"), f"{name}: {t['verdict']}"
    assert committed["simulated"] is True and committed["synthetic"] is True
    assert committed["service_times"] == "synthetic", "D-18: this set uses synthetic service times"
    log = (ROOT / "docs" / "compute-log.md").read_text()
    for policy in verdicts.N31_POLICIES:
        sets = [s for s in measured if s["policy"] == policy]
        assert sets, f"no measured set for {policy}"
        for s in sets:
            assert len(s["runs"]) >= 3 and s["speedup"] == 30
            for run_id in s["runs"]:
                assert not run_id.startswith("smoke-"), "smoke runs never count"
                run = json.loads((RES / "raw" / run_id / "run.json").read_text())
                assert run["simulated"] is True and run["synthetic"] is True and run["policy"] == policy
                summary = json.loads((RES / "raw" / run_id / "summary.json").read_text())
                assert summary["gpus_total"] == 16, "G = 16 physical SIMULATED GPUs under every policy"
                assert run_id in log, f"{run_id} missing from docs/compute-log.md"


def readme_row(policy: str, r: dict) -> str:
    """The README's policy-table row, formatted from the committed verdict file."""
    infer = "n/a" if r["inference_p95_ms"] is None else f"{r['inference_p95_ms']:,.1f}"
    worst = "n/a" if r["inference_worst_job_p95_ms"] is None else f"{r['inference_worst_job_p95_ms']:,.1f}"
    return (f"| {policy} | {r['setup']} | {r['utilisation']:.3f} | {r['useful_utilisation']:.3f} | "
            f"{r['wait_p95_s_train']:,.0f} | {r['partial_gang_gpu_h']:.2f} | {r['lost_gpu_h']:.2f} | {infer} | "
            f"{worst} | {r['repeat_verdict']} |")


def down_split_text(policy: str, r: dict) -> str:
    """The README's down-time split for one policy, formatted from the committed verdict file: the parts come from
    the repeat whose down fraction is the median, so they add up (the per-column medians stay in the file)."""
    m = r["down_split_median_repeat"]
    return (f"{policy} {100 * m['inference_down_frac']:.2f}% = {100 * m['before_bind']:.2f}% before bind + "
            f"{100 * m['bind_to_start']:.2f}% bind to start")


def test_the_readme_quotes_the_committed_policy_results():
    """L-10: every policy row and threshold verdict in the README comes from the committed verdict file."""
    if not VERDICT.exists():
        pytest.skip("no N3.1 verdict file committed yet")
    v = json.loads(VERDICT.read_text())
    readme = (ROOT / "README.md").read_text()
    for policy, r in v["policies"].items():
        assert readme_row(policy, r) in readme, policy
    for name, t in v["thresholds"].items():
        assert f"**{name}: {t['status']}**" in readme, name
    assert "12 dedicated GPUs plus 8 time-shared slots on 4 GPUs" in readme and "SYNTHETIC" in readme


def test_the_readme_publishes_the_down_split_for_every_policy():
    """B1 (verifier): D-19 and the spec promise the split of down time into before bind and bind to start."""
    v = json.loads(VERDICT.read_text())
    readme = (ROOT / "README.md").read_text()
    for policy, r in v["policies"].items():
        assert down_split_text(policy, r) in readme, policy
    assert "parts from the median repeat" in readme


def _summary(policy: str) -> dict:
    [p] = sorted((RES / "summaries").glob(f"{policy}-{TRACE_ID}-*.json"))
    return json.loads(p.read_text())


def test_the_readme_inference_bullet_says_gang_and_spread_also_kept_inference_up():
    """Minor 4 (verifier): the pass shows the services stayed up, not that preemption protected them."""
    readme = (ROOT / "README.md").read_text()
    gang, spread = _summary("gang"), _summary("spread")
    assert gang["per_repeat"]["inference_p95_ms"] == [548.1, 548.1, 548.1]
    lo, hi = min(gang["per_repeat"]["inference_down_frac"]), max(gang["per_repeat"]["inference_down_frac"])
    assert f"gang, with no preemption, also got 548.1 ms in all 3 repeats (down {100 * lo:.1f}-{100 * hi:.1f}%)" in readme
    n = sum(x == 548.1 for x in spread["per_repeat"]["inference_p95_ms"])
    assert f"spread did in {n} of 3" in readme


CAPS = {"gcs-worker": 4, "gcs-worker2": 4, "gcs-worker3": 8}


def placement_counts(run_dir: Path) -> tuple[int, int]:
    """(binds placed on the most-allocated feasible node, binds where the feasible nodes differed in allocated
    share). Feasible = enough free SIMULATED GPUs for the pod at bind time; ties in share are not a choice."""
    events = sorted((json.loads(ln) for ln in (run_dir / "events.jsonl").read_text().splitlines()),
                    key=lambda e: e["t_s"])
    held: dict[str, tuple[str, int]] = {}
    most = choice = 0
    for e in events:
        if e["pod"] is None:
            continue
        if e["event"] == "scheduled":
            alloc = dict.fromkeys(CAPS, 0)
            for n, g in held.values():
                alloc[n] += g
            share = {n: alloc[n] / CAPS[n] for n in CAPS if CAPS[n] - alloc[n] >= e["gpus"]}
            if len(set(share.values())) > 1:
                choice += 1
                most += share.get(e["node"]) == max(share.values())
            held[e["pod"]] = (e["node"], e["gpus"])
        elif e["event"] in ("finished", "failed", "deleted", "preempted"):
            held.pop(e["pod"], None)
    return most, choice


def test_the_readme_placement_caveat_quotes_the_committed_gang_and_baseline_runs():
    """Minor 9 (verifier): part of gang's utilisation gain may come from Volcano's placement, not gang semantics."""
    readme = (ROOT / "README.md").read_text()
    for policy in ("gang", "default"):
        counts = [placement_counts(RES / "raw" / r) for r in _summary(policy)["runs"]]
        text = ", ".join(f"{m}/{c}" for m, c in counts)
        assert f"{policy} {text}" in readme, (policy, text)


def test_committed_gang_runs_bind_each_gang_within_one_schedule_period_and_the_baseline_does_not():
    """Minor 10 (verifier): the property the live check tests (EM item 8), on the committed events."""
    def spreads(run_id):
        binds: dict[str, list[float]] = {}
        for ln in (RES / "raw" / run_id / "events.jsonl").read_text().splitlines():
            e = json.loads(ln)
            if e["event"] == "scheduled":
                binds.setdefault(e["job_id"], []).append(e["t_s"])
        return [max(v) - min(v) for v in binds.values() if len(v) > 1]
    period = 0.1 * 30   # Volcano's 100 ms schedule period at speedup 30, in trace seconds (D-20)
    gang = _summary("gang")
    assert [round(max(spreads(r)), 3) for r in gang["runs"]] == [0.069, 0.172, 0.07]
    assert all(max(spreads(r)) <= period for r in gang["runs"])
    for r in _summary("default")["runs"]:
        assert sum(s > period for s in spreads(r)) == 7, "the baseline breaks it in 7 of 14 gangs per run"
