"""N6.1: the Grafana dashboard for the real VM's DCGM exporter names only metrics the N5.1 run captured."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASH = ROOT / "runbook" / "dcgm" / "grafana-dcgm-real-vm.json"
RUN = ROOT / "results" / "real-vm" / "realvm-gcp-g2-standard-4-20261210T084152Z"
# The exporter's units (DCGM exporter 4.10.0 names them in the metric) and the Grafana unit each panel must use.
UNIT_BY_SUFFIX = {"_RATIO": "percentunit", "_BYTES": "bytes", "_WATTS": "watt", "_JOULES_TOTAL": "joule",
                  "_CELSIUS": "celsius", "_HERTZ": "hertz", "_BYTES_PER_SECOND": "Bps", "_TOTAL": "short",
                  "_REMAP_FAILED": "short"}
METRIC = re.compile(r"\bDCGM_FI_[A-Z0-9_]+\b")


def captured() -> set[str]:
    labels = json.loads((RUN / "dcgm-labels.json").read_text())
    return {k.split("{")[0] for k in labels}


def dash() -> dict:
    return json.loads(DASH.read_text())


def panels(d: dict) -> list[dict]:
    out = []
    for p in d["panels"]:
        out.append(p)
        out.extend(p.get("panels", []))
    return out


def suffix_unit(metric: str) -> str:
    for suf in sorted(UNIT_BY_SUFFIX, key=len, reverse=True):
        if metric.endswith(suf):
            return UNIT_BY_SUFFIX[suf]
    raise AssertionError(f"no unit rule for {metric}")


def test_dashboard_is_valid_grafana_json_with_unique_ids_and_a_datasource_variable():
    d = dash()
    assert d["uid"] == "gcs-dcgm-real-vm" and d["schemaVersion"] >= 39 and d["title"]
    ids = [p["id"] for p in panels(d)]
    assert len(ids) == len(set(ids)) and all(isinstance(i, int) for i in ids)
    var = {v["name"]: v for v in d["templating"]["list"]}
    assert var["datasource"]["type"] == "datasource" and var["datasource"]["query"] == "prometheus"
    assert var["gpu"]["type"] == "query" and "DCGM_FI_DEV_GPU_UTIL_RATIO" in json.dumps(var["gpu"]["query"])
    for p in panels(d):
        if p["type"] == "row":
            continue
        assert p["datasource"] == {"type": "prometheus", "uid": "${datasource}"}, p["title"]
        g = p["gridPos"]
        assert 0 <= g["x"] and g["x"] + g["w"] <= 24 and g["h"] > 0, p["title"]
        assert p["targets"], p["title"]
        for t in p["targets"]:
            assert t["datasource"] == {"type": "prometheus", "uid": "${datasource}"}
            assert t["expr"].count("(") == t["expr"].count(")") and t["expr"].count("{") == t["expr"].count("}")


def test_every_metric_in_the_dashboard_was_captured_on_the_real_vm():
    got = captured()
    used = set()
    for p in panels(dash()):
        for t in p.get("targets", []):
            names = set(METRIC.findall(t["expr"]))
            assert names, (p["title"], t["expr"])
            assert names <= got, (p["title"], names - got)
            used |= names
    # the three the simulated exporter maps onto, and the ones only the real exporter has, are all on the dashboard
    cmp_ = json.loads((RUN / "comparison.json").read_text())
    mapped = {m["real"][0] for m in cmp_["metric_map"]}
    assert mapped <= used, mapped - used
    for m in ("DCGM_FI_DEV_BOARD_POWER_WATTS", "DCGM_FI_DEV_GPU_TEMP_CELSIUS", "DCGM_FI_DEV_SM_CLOCK_HERTZ",
              "DCGM_FI_PROF_TENSOR_UTIL_RATIO", "DCGM_FI_PROF_DRAM_UTIL_RATIO", "DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL"):
        assert m in used, m


def test_each_panel_unit_matches_the_exporters_unit():
    for p in panels(dash()):
        if p["type"] == "row":
            continue
        names = {n for t in p["targets"] for n in METRIC.findall(t["expr"])}
        unit = p["fieldConfig"]["defaults"]["unit"]
        if "rate(" in json.dumps(p["targets"]) and any(n.endswith("_JOULES_TOTAL") for n in names):
            assert unit == "watt", p["title"]  # joules per second
            continue
        units = {suffix_unit(n) for n in names}
        assert units == {unit}, (p["title"], units, unit)
        if unit == "percentunit":
            assert p["fieldConfig"]["defaults"].get("max") == 1, p["title"]


def test_dashboard_selects_by_the_variables_and_says_it_is_real_not_simulated():
    d = dash()
    text = json.dumps(d)
    exprs = [t["expr"] for p in panels(d) for t in p.get("targets", [])]
    assert not any("gcs_simulated" in e or "simulated" in e for e in exprs)  # descriptions may name the mapping
    assert "real" in d["description"].lower() and "4.10.0" in d["description"]
    for p in panels(d):
        for t in p.get("targets", []):
            for sel in re.findall(r"DCGM_FI_[A-Z0-9_]+\{([^}]*)\}", t["expr"]):
                assert 'gpu=~"$gpu"' in sel, (p["title"], t["expr"])
    # the label names the run's exporter wrote (dcgm-labels.json), lower-case hostname since 4.8.3 (L-11)
    labels = set().union(*(v.keys() for v in json.loads((RUN / "dcgm-labels.json").read_text()).values()))
    for legend in re.findall(r"\{\{(\w+)\}\}", text):
        assert legend in labels, legend
