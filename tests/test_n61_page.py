"""N6.1 follow-up (2026-12-11): the portfolio page reads as intended.

portfolio.yml is read with a YAML loader, as the site's CLI reads it, so a comma inside an unquoted flow mapping
(which splits a label into a stray key) fails here, not on the live page.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def portfolio() -> dict:
    return yaml.safe_load((ROOT / "portfolio.yml").read_text())


# Each metric's value and the qualifier its label must carry (a failure must read as a failure).
METRIC_QUALIFIERS = {
    "+4.54 points": "against +10 pre-registered (fail)",
    "0.59%": "against 30% pre-registered (fail)",
    "1344 of 1344": "DCGM scrapes",
    "$3.91": "of a $10 cap",
}


def test_every_metric_label_keeps_its_qualifier_and_has_no_stray_keys():
    metrics = portfolio()["metrics"]
    assert [m["value"] for m in metrics] == list(METRIC_QUALIFIERS)
    for m in metrics:
        assert set(m) == {"value", "label"}, m
        assert isinstance(m["label"], str) and METRIC_QUALIFIERS[m["value"]] in m["label"], m


def test_no_flow_mapping_in_portfolio_yml_has_a_stray_key():
    p = portfolio()
    allowed = {"images": {"src", "alt", "kind", "caption"}, "proof": {"label", "url"}}
    for field, keys in allowed.items():
        for item in p[field]:
            assert set(item) <= keys, (field, item)
            assert all(isinstance(v, str) and v for v in item.values()), (field, item)
    assert set(p["headline"]) <= {"value", "label", "note"} and all(isinstance(v, str) for v in p["headline"].values())


def test_the_headline_is_the_inference_p95_improvement_from_the_committed_comparison():
    comp = json.loads((ROOT / "results" / "comparisons" / "policies-synthetic-v1-seed42.json").read_text())
    before = comp["policies"]["default"]["inference_p95_ms"]
    after = comp["policies"]["quota-preempt"]["inference_p95_ms"]
    th = comp["thresholds"]["inference"]
    assert (before, after, th["per_repeat"], th["status"]) == (29738.175, 548.1, [548.1, 548.1, 548.1], "pass")
    h = portfolio()["headline"]
    assert h["value"] == f"{after} ms"
    assert f"{before:,} ms" in h["label"] and "under 1000 ms (pass)" in h["label"]
    assert "synthetic service times" in h["note"] and "simulated GPUs" in h["note"]


def test_the_two_failures_stay_prominent():
    p = portfolio()
    labels = [m["label"] for m in p["metrics"]]
    assert sum("(fail)" in x for x in labels) == 2
    assert sorted(e["status"] for e in p["story"]["evals"] if "threshold" in e["name"]) == ["fail", "fail", "pass"]
    assert any(x.startswith("Two of three pre-registered thresholds failed") for x in p["story"]["impact"])
