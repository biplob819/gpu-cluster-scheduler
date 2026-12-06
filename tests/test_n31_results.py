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
    return (f"| {policy} | {r['setup']} | {r['utilisation']:.3f} | {r['useful_utilisation']:.3f} | "
            f"{r['wait_p95_s_train']:,.0f} | {r['partial_gang_gpu_h']:.2f} | {r['lost_gpu_h']:.2f} | {infer} | "
            f"{r['repeat_verdict']} |")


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
