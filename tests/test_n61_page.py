"""N6.1 follow-up (2026-12-11): the portfolio page reads as intended.

portfolio.yml is read with a YAML loader, as the site's CLI reads it, so a comma inside an unquoted flow mapping
(which splits a label into a stray key) fails here, not on the live page.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def portfolio() -> dict:
    return yaml.safe_load((ROOT / "portfolio.yml").read_text())


# Each metric's value and the qualifier its label must carry (a failure must read as a failure).
METRIC_QUALIFIERS = {
    "0.59%": "against 30% pre-registered (fail)",
    "548.1 ms": "under 1000 ms (pass)",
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
