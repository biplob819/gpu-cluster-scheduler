"""N6.1 follow-up (2026-12-11): the portfolio page reads as intended.

portfolio.yml is read with a YAML loader, as the site's CLI reads it, so a comma inside an unquoted flow mapping
(which splits a label into a stray key) fails here, not on the live page.
"""

from __future__ import annotations

import json
import re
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


# ---- what the page renders reads in plain words ---------------------------------------------------------------------

ID = re.compile(r"\b[DL]-\d+\b")
# Internal commands and repo paths in prose; links stay links (URLs are not prose).
INTERNAL = re.compile(r"\bmake [a-z][\w-]*|\b(?:results|docs|runbook|site|specs|src|tests)/[\w./<>*-]*|\b[\w-]+\.(?:md|json|py)\b")
NOT_RENDERED = {"slug", "case_study", "links", "src", "url"}  # identifiers and link targets


def rendered_strings(node, path=()):
    """Every string of portfolio.yml the page shows, with where it is. priorities[].source is not rendered."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in NOT_RENDERED or (k == "source" and "priorities" in path):
                continue
            yield from rendered_strings(v, (*path, k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from rendered_strings(v, (*path, i))
    elif isinstance(node, str):
        yield path, node


def case_study_prose() -> str:
    cs = (ROOT / "docs" / "case-study.md").read_text()
    cs = re.sub(r"```.*?```", " ", cs, flags=re.DOTALL)  # the reproduce commands are a code block, not prose
    return re.sub(r"\]\([^)]*\)", "]", cs)  # link targets


def test_the_page_carries_no_decision_or_lesson_ids_and_no_internal_paths():
    found = [(p, s) for p, s in rendered_strings(portfolio()) if ID.search(s) or INTERNAL.search(s)]
    assert found == []
    prose = case_study_prose()
    assert ID.findall(prose) == [] and [m.group(0) for m in INTERNAL.finditer(prose)] == []
    # priorities[].source may keep its ids: the site does not render it
    assert any(ID.search(x["source"]) for x in portfolio()["story"]["priorities"])


def test_the_id_and_path_checks_catch_what_they_are_for():
    bad = {"story": {"evals": [{"method": "read as in D-22"}], "learnings": [{"lesson": "see L-16"}],
                     "monitoring": [{"how": "make report into results/comparisons/x.json"}]},
           "images": [{"src": "docs/assets/a.svg", "alt": "fine"}], "links": {"repo": "https://x/docs/y.md"}}
    hits = [p for p, s in rendered_strings(bad) if ID.search(s) or INTERNAL.search(s)]
    assert hits == [("story", "evals", 0, "method"), ("story", "learnings", 0, "lesson"),
                    ("story", "monitoring", 0, "how")]


# ---- simulated and synthetic: said clearly once at the top, then calmly ---------------------------------------------

def test_the_top_of_the_page_says_simulated_gpus_and_synthetic_trace_and_the_rest_is_lowercase():
    p = portfolio()
    assert "simulated GPUs" in p["tagline"] and "synthetic trace" in p["tagline"]
    assert "simulated GPUs" in p["story"]["overview"] and "synthetic trace" in p["story"]["overview"]
    shouting = [(path, s) for path, s in rendered_strings(p) if re.search(r"SIMULATED|SYNTHETIC", s)]
    assert shouting == []
    prose = case_study_prose()
    assert not re.search(r"SIMULATED|SYNTHETIC", prose)
    intro = prose[:prose.index("\n## ")]
    assert "simulated" in intro and "synthetic" in intro


def test_every_simulated_number_stays_identifiable_as_simulated():
    st = portfolio()["story"]
    for e in st["evals"]:  # each eval names its data: simulated GPUs, a synthetic trace, or the real L4
        assert re.search(r"simulated|synthetic", e["data"]), e["name"]
    for i in st["improvements"][:2]:  # the two from the laptop cluster
        assert re.search(r"simulated|synthetic", i["metric"]), i["metric"]
    for ev in st["pain"]["evidence"]:
        assert "simulated" in ev["source"], ev
    for im in portfolio()["images"]:
        if im["kind"] == "result" and "policies" in im["src"]:
            assert "simulated" in im["caption"] and "synthetic" in im["caption"]


# ---- what the results show a platform owner ------------------------------------------------------------------------

RECOMMENDATION_START = "What the results show a platform owner, on this synthetic trace:"


def test_the_recommendation_is_on_the_page_and_in_the_case_study_and_quotes_the_committed_results():
    comp = json.loads((ROOT / "results" / "comparisons" / "policies-synthetic-v1-seed42.json").read_text())
    pol, th = comp["policies"], comp["thresholds"]
    (rec,) = [x for x in portfolio()["story"]["impact"] if x.startswith(RECOMMENDATION_START)]
    want = [f"{pol['quota-preempt']['inference_p95_ms']} ms", f"{pol['default']['inference_p95_ms']:,} ms",
            f"{pol['gang']['inference_p95_ms']} ms",
            f"{pol['default']['partial_gang_gpu_h']} to {pol['gang']['partial_gang_gpu_h']} GPU-hours",
            f"{th['gang']['fall_pct']:.2f}%",
            f"+{th['utilisation']['gain_points']:.2f}"]
    for w in want:
        assert w in rec, w
    assert "on this synthetic trace" in rec and "pre-registered 10 points" in rec
    cs = " ".join((ROOT / "docs" / "case-study.md").read_text().split())
    assert rec in cs


# ---- lessons as plain operational lessons ---------------------------------------------------------------------------

WORKFLOW = re.compile(r"orchestrat|blocked on|open question|question widget|opened? a question|the session that started",
                      re.IGNORECASE)


def test_lessons_are_plain_operational_lessons_not_agent_workflow():
    p = portfolio()
    assert [s for _, s in rendered_strings(p) if WORKFLOW.search(s)] == []
    assert not WORKFLOW.search(case_study_prose())
    lost = [x for x in p["story"]["learnings"] if "lost unused" in x["lesson"]]
    assert len(lost) == 1 and "no one was attending" in lost[0]["lesson"]
    assert "idle guard" in lost[0]["now"] and "20 minutes" in lost[0]["now"]


# ---- docs/how-i-built-it.md ------------------------------------------------------------------------------------------

def test_how_i_built_it_exists_is_linked_and_quotes_only_sourced_numbers():
    import test_n61_docs as docs  # the number lookup the README and case study use

    path = ROOT / "docs" / "how-i-built-it.md"
    text = path.read_text()
    assert portfolio()["links"]["howBuilt"] == (
        "https://github.com/biplob819/gpu-cluster-scheduler/blob/main/docs/how-i-built-it.md")
    for part in ("Tests first", "Thresholds before measurements", "Independent verification", "The real-VM session"):
        assert part in text, part
    assert ID.findall(text) == []
    assert not WORKFLOW.search(text)
    lower = text.lower()
    for word in ("hiring manager", "recruiter", "job application", "interview", "employer"):
        assert word not in lower, word
    found = docs.numbers_in(text)
    assert len(found) > 10 and docs.unsourced(found, docs.source_corpus()) == []


# ---- the system design diagram ---------------------------------------------------------------------------------------

SVG_NS = "{http://www.w3.org/2000/svg}"
SYSTEM = ROOT / "docs" / "assets" / "system-design.svg"
LEGEND = {"built": "built and tested in this repo (simulated cluster)", "real": "run on the one real GPU VM",
          "nb": "not built here"}


def svg_texts(svg: str) -> list[str]:
    import xml.etree.ElementTree as ET

    root = ET.fromstring(svg)
    return [t.text or "" for t in root.iter(f"{SVG_NS}text")] + [root.find(f"{SVG_NS}title").text]


def test_the_system_design_is_generated_like_the_other_diagrams():
    from gcs import diagrams

    assert "system-design.svg" in diagrams.BUILDERS
    svg, boxes = diagrams.BUILDERS["system-design.svg"]()
    assert SYSTEM.read_text() == svg, "stale: run make diagrams"
    assert diagrams.main(["check"]) == 0
    # every layer of the stack and of observability, and what is not built
    text = " ".join(svg_texts(svg))
    for part in ("Teams", "training gangs", "inference services", "experiments", "queues", "Kueue", "quota",
                 "priority", "preemption", "Volcano", "gang", "kube-scheduler", "pack", "spread", "node pools",
                 "time-slicing", "device layer", "DCGM exporter", "Prometheus", "Grafana", "Dashboard",
                 "device plugin", "MIG", "fabric", "Chargeback"):
        assert part in text, part
    kinds = {b.kind for b in boxes}
    assert kinds == {"built", "real", "nb"}
    assert {b.title for b in boxes if b.kind == "real"} >= {"One real GPU VM", "DCGM exporter on the real VM"}
    assert all(b.kind == "nb" for b in boxes if re.search(r"device plugin|MIG|fabric|Chargeback", b.title))


def test_the_system_design_labels_carry_no_numbers_and_claim_no_scale():
    texts = svg_texts(SYSTEM.read_text())
    assert [t for t in texts if re.search(r"\d", t)] == []
    joined = " ".join(texts).lower()
    for word in ("production", "hyperscale", "fleet", "at scale", "thousands", "data centre", "datacenter"):
        assert word not in joined, word
    assert "each policy ran alone" in joined  # the stack shows where each acts, not a tested combination


def test_the_system_design_legend_has_its_three_marks():
    svg = SYSTEM.read_text()
    texts = svg_texts(svg)
    for kind, label in LEGEND.items():
        assert label in texts, label
        assert re.search(rf'<rect class="box {kind}" x="[\d.]+" y="[\d.]+" width="14" height="14"', svg), kind
    style = re.search(r"<style>(.*?)</style>", svg, re.DOTALL).group(1)
    nb = re.search(r"\.nb\{([^}]*)\}", style).group(1)
    built = re.search(r"\.built\{([^}]*)\}", style).group(1)
    real = re.search(r"\.real\{([^}]*)\}", style).group(1)
    assert "stroke-dasharray" in nb and "stroke-dasharray" not in built and "stroke-dasharray" not in real
    assert "#f47230" in real  # orange


def test_the_page_and_readme_show_the_system_design_first():
    p = portfolio()
    url = "https://github.com/biplob819/gpu-cluster-scheduler/blob/main/docs/assets/system-design.svg"
    assert p["links"]["architecture"] == url
    first = p["images"][0]
    assert first["src"] == "docs/assets/system-design.svg" and first["kind"] == "system"  # labelled "System design" on the page
    for words in ("simulated", "real", "not built"):
        assert words in first["alt"] + " " + first["caption"], words
    (exp,) = [im for im in p["images"] if im["src"] == "docs/assets/architecture.svg"]
    assert exp["alt"].startswith("How the experiment is built") and exp["caption"].startswith(
        "How the experiment is built")
    readme = (ROOT / "README.md").read_text()
    arch = readme[readme.index("## Architecture"):readme.index("## Walkthrough")]
    assert arch.index("docs/assets/system-design.svg") < arch.index("docs/assets/architecture.svg")


# ---- review of 2026-12-11: the diagrams' visible text, and the minors ------------------------------------------------

SVG_INTERNAL = re.compile(r"\b[DL]-\d+\b|\bmake |results/|traces/|docs/|runbook/|site/|\bgcs\.")


def test_no_diagram_shows_an_id_a_command_a_module_or_a_repo_path():
    from gcs import diagrams

    assert set(diagrams.BUILDERS) == {"system-design.svg", "architecture.svg", "dataflow.svg"}
    found = {name: [t for t in svg_texts((ROOT / "docs" / "assets" / name).read_text()) if SVG_INTERNAL.search(t)]
             for name in diagrams.BUILDERS}
    assert found == {name: [] for name in diagrams.BUILDERS}


def test_the_svg_scan_catches_what_it_is_for():
    for bad in ("by node-status patch (D-2)", "make report", "results/raw/<run_id>/", "Collector (gcs.collect)",
                "Traces (traces/)", "Dashboard (make site)", "repeatability (docs/prereg.md)", "Runbook (runbook/)"):
        assert SVG_INTERNAL.search(bad), bad
    for ok in ("Report", "nvidia.com/gpu", "Landing check", "gcs_simulated metrics"):
        assert not SVG_INTERNAL.search(ok), ok


def test_the_slurm_box_sits_under_a_column_title_that_names_it():
    texts = svg_texts(SYSTEM.read_text())
    assert "Observability, results and SLURM" in texts and "Observability and results" not in texts


def test_the_inference_improvement_carries_the_gang_caveat():
    (inf,) = [i for i in portfolio()["story"]["improvements"] if i["metric"].startswith("Inference p95")]
    assert "gang, without preemption, got the same p95" in inf["change"].lower()


def test_the_review_minors_read_plainly():
    assert "minors" not in case_study_prose()
    assert [s for _, s in rendered_strings(portfolio()) if "minors" in s] == []
    (lost,) = [x for x in portfolio()["story"]["learnings"] if "lost unused" in x["lesson"]]
    assert "a read-only check runs first" not in lost["now"]
    assert "idle guard is running" in lost["now"]  # says which check
    log = (ROOT / "changelog.md").read_text()
    assert "page's first image" not in log and "first in the Architecture section" in log


def test_the_diagrams_say_simulated_calmly_and_still_say_it():
    from gcs import diagrams

    for name in diagrams.BUILDERS:
        texts = svg_texts((ROOT / "docs" / "assets" / name).read_text())
        assert [t for t in texts if re.search(r"SIMULATED|SYNTHETIC", t)] == [], name
        assert any("simulated" in t for t in texts), name  # the repo rule: anything simulated says simulated
