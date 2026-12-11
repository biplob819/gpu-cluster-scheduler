"""N6.1 follow-up (owner's review of 2026-12-11): two diagrams for two readers.

The owner found the system design and the architecture diagram too alike. The system design is the decision view, for
a PM or AI architect deciding how to run a shared GPU pool; the architecture diagram is the build view, for engineers.
These tests hold each diagram to its reader and keep the two apart.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from gcs import diagrams

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "docs" / "assets"
SVG_NS = "{http://www.w3.org/2000/svg}"


def svg_texts(svg: str) -> list[str]:
    root = ET.fromstring(svg)
    return [t.text or "" for t in root.iter(f"{SVG_NS}text")] + [root.find(f"{SVG_NS}title").text]


def built(name: str):
    svg, boxes = diagrams.BUILDERS[name]()
    assert (ASSETS / name).read_text() == svg, f"{name} is stale: run make diagrams"
    return svg, boxes, " ".join(svg_texts(svg))


def box(boxes, title: str):
    (b,) = [b for b in boxes if b.title == title]
    return b


# ---- step 1: the system design is the decision view -----------------------------------------------------------------

def test_the_system_design_names_who_uses_the_pool_and_what_each_needs():
    _, boxes, _ = built("system-design.svg")
    needs = {"Training teams": ("whole gang",), "Inference teams": ("latency",), "Experiment teams": ("cheap", "short")}
    for team, words in needs.items():
        b = box(boxes, team)
        assert b.kind == "ctx"
        for w in words:
            assert w in " ".join(b.lines), (team, w)


def test_the_system_design_names_the_three_problems():
    _, boxes, _ = built("system-design.svg")
    for title in ("Idle GPUs while jobs queue", "Half-started gangs hold GPUs", "Inference latency spikes"):
        assert box(boxes, title).kind == "ctx", title


# Each lever is the question it answers, and its first line names the policy.
LEVERS = {"Who gets admitted?": "team quotas and preemption", "Do multi-GPU jobs start whole?": "gang scheduling",
          "Where do jobs land?": "pack or spread", "Can GPUs be shared?": "time-slicing"}


def test_the_levers_are_named_policies_grouped_by_the_question_each_answers():
    _, boxes, text = built("system-design.svg")
    for question, policy in LEVERS.items():
        b = box(boxes, question)
        assert b.kind == "built" and b.lines[0] == f"Policy: {policy}", (question, b.lines)
    assert "The levers by the question each answers" in text  # the row label, over three lines


def test_each_lever_has_its_trade_off_and_measured_outcome_in_words():
    _, boxes, text = built("system-design.svg")
    outcome = {b.title: " ".join(b.lines) for b in boxes if b.id.startswith("out-")}
    assert set(outcome) == {"Inference stayed placed", "Half-started waste gone", "Small, mixed effect",
                            "Worst on this trace"}
    assert "evict" in outcome["Inference stayed placed"] and "trade-off" in outcome["Inference stayed placed"]
    assert "barely moved training wait" in outcome["Half-started waste gone"]
    assert "No policy moved utilisation the pre-registered amount" in text
    # the outcome row sits under the lever row, one outcome per lever
    lever_x = sorted(box(boxes, q).x for q in LEVERS)
    assert sorted(b.x for b in boxes if b.id.startswith("out-")) == lever_x


def test_the_system_design_says_what_is_not_covered_and_keeps_its_legend():
    svg, boxes, text = built("system-design.svg")
    for title in ("Real GPU fabric between nodes", "MIG partitions", "Chargeback per team"):
        assert box(boxes, title).kind == "nb", title
    assert box(boxes, "One real GPU machine").kind == "real"
    for label in ("built and tested here (simulated GPUs)", "the one real GPU VM", "not built here"):
        assert label in svg_texts(svg), label
    assert "each policy ran alone" in text.lower()


def test_the_system_design_is_decision_level_no_versions_ports_or_implementation_names():
    _, _, text = built("system-design.svg")
    assert not re.search(r"\d", text)  # no versions, ports or counts
    for word in ("Kueue", "Volcano", "kube-scheduler", "Prometheus", "Grafana", "kind cluster", "nvidia.com", "DCGM",
                 "kubectl", "Kubernetes API", "PodGroup", "SLURM", ".py", ".json", ".yaml"):
        assert word not in text, word
