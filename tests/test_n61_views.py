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


# ---- step 2: the architecture diagram is the build view -------------------------------------------------------------

def env(key: str) -> str:
    (line,) = [ln for ln in (ROOT / "runbook" / "versions.env").read_text().splitlines() if ln.startswith(f"{key}=")]
    return line.split("=", 1)[1]


def pinned_versions() -> dict[str, str]:
    """Each technology the build view names, with its version read from where the repo pins or records it."""
    from gcs import policies, slurm

    vendor = {p.name for p in (ROOT / "cluster" / "policies" / "vendor").iterdir()}
    image = {name: re.search(rf"image: [\w./-]*{name}:(v?[\d.]+)", (ROOT / "cluster" / "monitoring" / f"{name}.yaml")
                             .read_text()).group(1) for name in ("prometheus", "grafana")}
    kind = set(re.findall(r"kind (v\d+\.\d+\.\d+)", (ROOT / "docs" / "compute-log.md").read_text()))
    assert len(kind) == 1  # every laptop session ran the same kind
    (volcano,) = [re.search(r"v[\d.]+(?=\.yaml)", n).group(0) for n in vendor if n.startswith("volcano")]
    (kueue,) = [re.search(r"v[\d.]+(?=\.yaml)", n).group(0) for n in vendor if n.startswith("kueue")]
    dcgm, exporter = env("GCS_DCGM_EXPORTER_IMAGE").rsplit(":", 1)[1].split("-")
    return {
        "kind": f"kind {kind.pop()}", "kubernetes": f"Kubernetes {policies.KUBE_VERSION}",
        "volcano": f"Volcano {volcano}", "kueue": f"Kueue {kueue}",
        "prometheus": f"Prometheus {image['prometheus']}", "grafana": f"Grafana {image['grafana']}",
        "slurm": f"SLURM {slurm.SLURM_VERSION}",
        "driver": f"NVIDIA driver {env('GCS_DRIVER_VERSION')}", "cuda": f"CUDA {env('GCS_CUDA_RELEASE')}",
        "toolkit": f"NVIDIA Container Toolkit {env('GCS_NCT_VERSION').split('-')[0]}",
        "dcgm": f"DCGM exporter {exporter} (DCGM {dcgm})",
        "pytorch": f"PyTorch {env('GCS_PYTORCH_IMAGE').split(':')[1].split('-')[0]}",
        "vllm": f"vLLM {env('GCS_VLLM_VERSION')}", "model": env("GCS_VLLM_MODEL").split("/")[1],
        "kernel": f"kernel {env('GCS_KERNEL_VERSION')}", "os": f"Ubuntu {env('GCS_OS_VERSION_ID')}",
    }


def test_the_architecture_names_its_key_technologies_at_their_pinned_versions():
    _, _, text = built("architecture.svg")
    for key, want in pinned_versions().items():
        assert want in text, (key, want)
    for part in ("kube-scheduler", "nvidia.com/gpu", "node-status patch", "Second kube-scheduler", "pack and spread",
                 "Trace replayer", "Event collector", "Simulated GPU exporter", "SLURM", "NVIDIA L4", "Landing check"):
        assert part in text, part


def test_the_architecture_is_drawn_by_deployment_boundary():
    svg, boxes, _ = built("architecture.svg")
    groups = [t for t in svg_texts(svg) if t.startswith(("Laptop", "kind ", "Google Cloud", "Data stores"))]
    assert any(g.startswith("Laptop") and "no GPU" in g for g in groups), groups
    assert any(g.startswith("Google Cloud g2-standard-4") and "NVIDIA L4" in g for g in groups), groups
    assert any(g.startswith("kind ") for g in groups) and any(g.startswith("Data stores") for g in groups), groups
    laptop = {"Trace replayer", "Event collector", "Kubernetes API", "Worker nodes", "Simulated GPU exporter",
              "SLURM", "Landing check"}
    for b in boxes:
        if any(b.title.startswith(t) for t in laptop):
            assert b.kind == "sim", b.title
    real = [b for b in boxes if b.kind == "real"]
    assert {b.title.split(" ")[0] for b in real} >= {"NVIDIA", "CUDA", "DCGM", "Ubuntu", "Load"}


def test_the_architecture_names_its_interfaces_and_data_stores():
    _, boxes, text = built("architecture.svg")
    for interface in ("Kubernetes API", "Prometheus scrape", "results folder, copied back"):
        assert interface in text, interface
    stores = {b.title for b in boxes if b.kind == "data"}
    assert {"Raw events, a folder per run", "Summaries and comparisons", "Real-VM results"} <= stores, stores
    (dash,) = [b for b in boxes if b.kind == "out"]
    assert dash.title == "Static dashboard" and "GitHub Pages" in " ".join(dash.lines)


def test_the_architecture_is_titled_as_the_build_view():
    svg, _, _ = built("architecture.svg")
    title = svg_texts(svg)[-1]
    assert title.startswith("How it is built") and "engineers" in " ".join(svg_texts(svg)).lower()


# ---- step 6: the two views stay apart, and no diagram shows internals -----------------------------------------------

STOP = {"the", "and", "for", "with", "from", "its", "one", "per", "are", "not", "all", "any", "but", "each", "into",
        "here", "this", "that", "what", "who", "how", "was", "can", "may", "too", "out", "own", "set", "has"}


def words(texts: list[str]) -> set[str]:
    """The content words of a diagram's visible text: lowercase, three letters or more, common words dropped."""
    return {w for w in re.findall(r"[a-z][a-z.-]*[a-z]", " ".join(texts).lower()) if len(w) > 2 and w not in STOP}


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b)


# The bound. The pair the owner found alike (system design and architecture at 689f0bb) scored 0.265 on this
# measure: they shared 60 content words, most of them component names (Kueue, Volcano, Prometheus, Grafana,
# collector, exporter, dashboard). The redrawn pair scores 0.124. Two pictures of one system must share its domain
# words (GPU, training, inference, simulated, trace and the policy names), so zero is not the aim; 0.18 leaves room
# for a reworded label and still fails well before the pair drifts back towards the old overlap.
MAX_OVERLAP = 0.18


def test_the_two_views_share_little_visible_text():
    sd = words(svg_texts((ASSETS / "system-design.svg").read_text()))
    arch = words(svg_texts((ASSETS / "architecture.svg").read_text()))
    score = jaccard(sd, arch)
    assert score < MAX_OVERLAP, (round(score, 3), sorted(sd & arch))
    # the measure catches what it is for: a system design that took over the build view's labels fails it
    assert jaccard(sd | arch, arch) > MAX_OVERLAP and jaccard(arch, arch) == 1


def internals(snake_case: bool = True) -> re.Pattern:
    """Ids, commands, repo paths, file and module names, and the Makefile's hyphenated targets. snake_case also
    catches identifiers such as trace field names; the data-flow diagram names the trace's fields (job_id, submit_s)
    and stays as it was, so it is checked without that part."""
    mk = (ROOT / "Makefile").read_text()
    targets = sorted({t for t in re.findall(r"^([a-z][\w-]*):", mk, re.MULTILINE) if "-" in t}, key=len, reverse=True)
    modules = [p.stem for p in (ROOT / "src" / "gcs").glob("*.py") if not p.stem.startswith("_")]
    not_words = [m for m in modules if "_" in m or m in ("simgpu", "landvm", "realvm", "kube")]
    names = "|".join(map(re.escape, targets + not_words))
    return re.compile(r"\b[DL]-\d+\b|\bmake |\b(?:results|traces|docs|runbook|site|specs|src|tests|cluster|slurm)/"
                      r"|\bgcs\b|\b\w+\.(?:py|sh|ya?ml|json|jsonl|env|md|tsv)\b"
                      + (r"|\b[a-z]+_[a-z_]+\b" if snake_case else "")
                      + rf"|(?<![\w-])(?:{names})(?![\w-])")  # whole names: kube is not kube-scheduler


def test_no_diagram_shows_an_id_a_command_a_path_a_file_or_a_module_name():
    found = {name: [t for t in svg_texts((ASSETS / name).read_text())
                    if internals(snake_case=name != "dataflow.svg").search(t)] for name in diagrams.BUILDERS}
    assert found == {name: [] for name in diagrams.BUILDERS}
    pat = internals()
    for bad in ("D-21", "make site", "results/raw", "gcs.collect", "simgpu", "slurm_agent", "versions.env",
                "site-check", "land-vm", "kind-config", "replay.py", "realvm", "kube", "submit_s"):
        assert pat.search(bad), bad
    for ok in ("nvidia.com/gpu", "nvidia.com/gpu.shared", "kube-scheduler", "node-status patch", "Landing check",
               "Qwen2.5-0.5B-Instruct", "g2-standard-4", "real-VM results", "time-slicing", "Raw events"):
        assert not pat.search(ok), ok


def test_both_views_regenerate_byte_identically():
    for name in ("system-design.svg", "architecture.svg"):
        first, _ = diagrams.BUILDERS[name]()
        second, _ = diagrams.BUILDERS[name]()
        assert first == second == (ASSETS / name).read_text(), name
    assert diagrams.main(["check"]) == 0
