"""Architecture and data-flow diagrams (N6.1), written as SVG from the boxes and arrows below.

    python -m gcs.diagrams build      # docs/assets/system-design.svg, architecture.svg, dataflow.svg
    python -m gcs.diagrams check      # exit 1 if a committed SVG differs from a fresh build

Plain SVG, no fonts or scripts loaded from anywhere; the text sizes assume a sans-serif at 13 px (about 7 px per
character), and `tests/test_n61_docs.py` checks every line fits its box at that width.
"""

from __future__ import annotations

import argparse
import html
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "docs" / "assets"
CHAR_W = 7.0  # px per character at 13 px sans-serif, generous
LINE_H = 17
PAD = 10


@dataclass
class Box:
    id: str
    x: float
    y: float
    w: float
    title: str
    lines: list[str] = field(default_factory=list)
    kind: str = "sim"  # sim | real | data | out | group

    @property
    def h(self) -> float:
        return PAD * 2 + LINE_H * (1 + len(self.lines)) if self.kind != "group" else self._h

    _h: float = 0


@dataclass
class Group:
    x: float
    y: float
    w: float
    h: float
    title: str
    kind: str


@dataclass
class Arrow:
    a: str
    b: str
    label: str = ""
    side: str = "down"  # down | up | right | left | up-left


STYLE = """
text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;font-size:13px;fill:#191919}
.t{font-weight:600}.small{font-size:11px;fill:#555555}.gt{font-weight:700;font-size:14px}
.box{stroke-width:1.5;rx:6}.sim{fill:#eef5fd;stroke:#257de0}.real{fill:#fff1e8;stroke:#f47230}
.data{fill:#e8f8f3;stroke:#00a888}.out{fill:#f4f4f4;stroke:#666666}
.grp{fill:none;stroke-width:1.2;stroke-dasharray:6 4}.grp.sim{stroke:#257de0}.grp.real{stroke:#f47230}
.arrow{stroke:#444444;stroke-width:1.5;fill:none;marker-end:url(#head)}
"""


def _esc(s: str) -> str:
    return html.escape(s, quote=True)


def render(title: str, width: int, height: int, groups: list[Group], boxes: list[Box], arrows: list[Arrow],
           legend: list[tuple[str, str]], subtitle: tuple[str, ...] = (), extra_style: str = "") -> str:
    by = {b.id: b for b in boxes}
    out = [(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
           f'height="{height}" role="img" aria-label="{_esc(title)}">'),
           f"<title>{_esc(title)}</title><style>{STYLE}{extra_style}</style>",
           ('<defs><marker id="head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
           'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#444444"/></marker></defs>'),
           f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
           f'<text class="gt" x="16" y="24">{_esc(title)}</text>']
    for i, line in enumerate(subtitle):
        out.append(f'<text class="small" x="16" y="{42 + 15 * i}">{_esc(line)}</text>')
    for g in groups:
        out.append(f'<rect class="grp {g.kind}" x="{g.x}" y="{g.y}" width="{g.w}" height="{g.h}" rx="10"/>')
        out.append(f'<text class="gt" x="{g.x + 12}" y="{g.y + 20}">{_esc(g.title)}</text>')
    for ar in arrows:
        a, b = by[ar.a], by[ar.b]
        if ar.side == "down":
            x1, y1, x2, y2 = a.x + a.w / 2, a.y + a.h, b.x + b.w / 2, b.y
            if abs(x1 - x2) > 1:  # elbow: down, across, down
                mid = (y1 + y2) / 2
                path = f"M{x1},{y1} V{mid} H{x2} V{y2 - 2}"
            else:
                path = f"M{x1},{y1} V{y2 - 2}"
            lx, ly = max(x1, x2) + 6, (y1 + y2) / 2 + 4
        elif ar.side == "up":  # from a's top up into b's bottom
            x1, y1, x2, y2 = a.x + a.w / 2, a.y, b.x + b.w / 2, b.y + b.h
            path = f"M{x1},{y1} V{y2 + 2}" if abs(x1 - x2) <= 1 else f"M{x1},{y1} V{(y1 + y2) / 2} H{x2} V{y2 + 2}"
            lx, ly = max(x1, x2) + 6, (y1 + y2) / 2 + 4
        elif ar.side == "up-left":  # up from a's top, then left into b's right side
            x1, y1, x2, y2 = a.x + a.w / 2, a.y, b.x + b.w, b.y + b.h / 2
            path = f"M{x1},{y1} V{y2} H{x2 + 2}"
            lx, ly = x1 + 6, (y1 + y2) / 2
        elif ar.side == "right":
            x1, y1, x2, y2 = a.x + a.w, a.y + a.h / 2, b.x, b.y + b.h / 2
            mid = (x1 + x2) / 2
            path = f"M{x1},{y1} H{mid} V{y2} H{x2 - 2}"
            lx, ly = x1 + 6, min(y1, y2) - 6
        else:  # left
            x1, y1, x2, y2 = a.x, a.y + a.h / 2, b.x + b.w, b.y + b.h / 2
            mid = (x1 + x2) / 2
            path = f"M{x1},{y1} H{mid} V{y2} H{x2 + 2}"
            lx, ly = x2 + 6, min(y1, y2) - 6
        out.append(f'<path class="arrow" d="{path}"/>')
        if ar.label:
            out.append(f'<text class="small" x="{lx}" y="{ly}">{_esc(ar.label)}</text>')
    for b in boxes:
        out.append(f'<rect class="box {b.kind}" x="{b.x}" y="{b.y}" width="{b.w}" height="{b.h}" rx="6"/>')
        out.append(f'<text class="t" x="{b.x + PAD}" y="{b.y + PAD + 13}">{_esc(b.title)}</text>')
        for i, line in enumerate(b.lines):
            out.append(f'<text x="{b.x + PAD}" y="{b.y + PAD + 13 + LINE_H * (i + 1)}">{_esc(line)}</text>')
    lx = 16
    for kind, label in legend:
        out.append(f'<rect class="box {kind}" x="{lx}" y="{height - 26}" width="14" height="14" rx="3"/>')
        out.append(f'<text class="small" x="{lx + 20}" y="{height - 15}">{_esc(label)}</text>')
        lx += 30 + CHAR_W * len(label)
    out.append("</svg>")
    return "\n".join(out) + "\n"


LEGEND = [("sim", "laptop, SIMULATED GPUs"), ("real", "one rented GPU VM (real)"), ("data", "committed data"),
          ("out", "what readers see")]


def architecture() -> tuple[str, list[Box]]:
    boxes = [
        Box("trace", 40, 70, 300, "Traces (traces/)", ["synthetic-v1-seed42 (SYNTHETIC jobs)", "train-exp subset for SLURM"],
            "data"),
        Box("replay", 40, 180, 300, "Replayer (gcs.replay)", ["submit at submit_s / speedup", "Job per trace job, sleep pods"]),
        Box("kind", 40, 290, 300, "kind cluster (Kubernetes)", ["workers advertise nvidia.com/gpu", "by node-status patch (D-2)"]),
        Box("sched", 40, 400, 300, "Scheduler under test", ["default | Volcano gang | pack, spread", "time-slicing | Kueue quotas + preempt"]),
        Box("collect", 40, 510, 300, "Collector (gcs.collect)", ["pod and Workload watch events", "GPU allocation per node"]),
        Box("slurm", 380, 180, 280, "SLURM in containers", ["slurmctld + slurmd nodes (gcs.slurm)", "gres over placeholder devices"]),
        Box("agent", 380, 290, 280, "Agent in the controller", ["sbatch at compressed times", "polls squeue -> the same events"]),
        Box("simgpu", 380, 400, 280, "Simulated exporter (gcs.simgpu)", ["gcs_simulated_* from the pods", "Prometheus + Grafana (local)"]),
        Box("raw", 40, 640, 300, "results/raw/<run_id>/", ["events, jobs, nodes, run, summary", "simulated: true, synthetic: true"],
            "data"),
        Box("report", 380, 640, 280, "make report", ["gcs.metrics, gcs.latency (D-19)", "gcs.verdicts, gcs.compare"]),
        Box("vm", 720, 70, 300, "Runbook (runbook/)", ["0 safeguard, 1a kernel, 1 driver", "2 CUDA, 3 toolkit, 4 DCGM, 5 jobs"],
            "real"),
        Box("dcgm", 720, 180, 300, "DCGM exporter 4.10.0", ["scraped once a second (gcs.realvm)", "PyTorch training + vLLM service"],
            "real"),
        Box("land", 720, 290, 300, "make land-vm (gcs.landvm)", ["checks the copied-back folder", "against pins and launch record"],
            "real"),
        Box("realres", 720, 400, 300, "results/real-vm/<run_id>/", ["dcgm.jsonl, phases, run.json", "comparison vs gcs.simgpu"],
            "data"),
        Box("sum", 380, 760, 280, "results/summaries, comparisons", ["set medians, prereg verdicts", "SLURM vs kube, policies"],
            "data"),
        Box("site", 720, 760, 300, "Dashboard (make site)", ["site/index.html, every number", "traced to a committed file"],
            "out"),
        Box("grafana", 720, 640, 300, "Grafana JSON", ["simulated-gpus.json (laptop)", "grafana-dcgm-real-vm.json (VM)"],
            "out"),
    ]
    groups = [Group(24, 48, 652, 560, "Laptop: kind or SLURM, SIMULATED GPUs", "sim"),
              Group(704, 48, 332, 470, "Google Cloud g2-standard-4, one NVIDIA L4", "real")]
    arrows = [Arrow("trace", "replay"), Arrow("replay", "kind", "Kubernetes API"), Arrow("kind", "sched"),
              Arrow("sched", "collect", "bind, start, finish"), Arrow("collect", "raw"),
              Arrow("trace", "slurm", "subset", "right"), Arrow("slurm", "agent"),
              Arrow("agent", "raw", "", "left"), Arrow("raw", "report", "", "right"),
              Arrow("report", "sum"), Arrow("vm", "dcgm"), Arrow("dcgm", "land", "copied back"),
              Arrow("land", "realres"), Arrow("realres", "grafana", "metric names"),
              Arrow("sum", "site", "", "right"), Arrow("realres", "report", "", "left")]
    svg = render("GPU Cluster Scheduler: architecture", 1060, 880, groups, boxes, arrows, LEGEND)
    return svg, boxes


def dataflow() -> tuple[str, list[Box]]:
    x, w = 40, 440
    rows = [
        ("job", "1. A trace job", ["job_id, team, kind (train | infer | exp), priority", "gang size x GPUs per pod, submit_s, duration"], "data"),
        ("submit", "2. The replayer submits it", ["at submit_s / speedup, via kubectl proxy", "a batch Job (+ PodGroup or LocalQueue per policy)"], "sim"),
        ("admit", "3. Admission (quota-preempt only)", ["Kueue admits within the team's quota", "or evicts a lower-priority workload"], "sim"),
        ("place", "4. Placement", ["default and spread: least allocated; pack: most", "gang: all pods at once or none (Volcano)"], "sim"),
        ("run", "5. The pods run", ["sleep for duration / speedup on SIMULATED GPUs", "time-sliced experiments run slower (D-21)"], "sim"),
        ("events", "6. The collector records events", ["submit, created, pending (+ reason), scheduled", "started, finished, preempted; node allocation"], "data"),
        ("metrics", "7. make report derives the metrics", ["wait p50/p95, completion time, utilisation", "fragmentation, fairness, inference latency (D-19)"], "sim"),
        ("verdict", "8. Prereg verdicts, published pass or fail", ["utilisation, gang training wait, inference p95,", "repeatability (docs/prereg.md)"], "out"),
    ]
    boxes = []
    y = 56
    for bid, title, lines, kind in rows:
        b = Box(bid, x, y, w, title, lines, kind)
        boxes.append(b)
        y += b.h + 26
    side = [
        Box("pending", 540, boxes[3].y, 300, "Not placed yet", ["pod stays Pending with the scheduler's", "reason until a later pass places it"], "out"),
        Box("evict", 540, boxes[2].y, 300, "Evicted", ["victim's pods deleted,", "the job is re-run later"], "out"),
    ]
    arrows = [Arrow(rows[i][0], rows[i + 1][0]) for i in range(len(rows) - 1)]
    arrows += [Arrow("place", "pending", "no fit", "right"), Arrow("admit", "evict", "preempt", "right"),
               Arrow("evict", "submit", "re-run", "up-left")]
    svg = render("How one job flows through the scheduler and into the results", 880, int(y + 40), [],
                 boxes + side, arrows, LEGEND)
    return svg, boxes + side


# The system design: where each evaluated policy acts on one shared GPU pool, and what is not built here.
# Solid blue = built and tested in this repo on the simulated cluster; orange = run on the one real GPU VM;
# dashed grey = not built here. Labels carry no numbers (tests/test_n61_page.py).
SYSTEM_STYLE = """
.built{fill:#eef5fd;stroke:#257de0}.nb{fill:#ffffff;stroke:#8a8a8a;stroke-dasharray:6 4}
.grp.lane{stroke:none}
"""
SYSTEM_LEGEND = [("built", "built and tested in this repo (simulated cluster)"), ("real", "run on the one real GPU VM"),
                 ("nb", "not built here")]


def system_design() -> tuple[str, list[Box]]:
    main = [
        ("teams", "Teams and their workloads", ["research-a, research-b and product teams",
                                                "training gangs, inference services, experiments"]),
        ("queues", "Submission into queues", ["one Job per workload, at its arrival time",
                                              "queues: training, inference, experiments"]),
        ("kueue", "Admission: Kueue", ["team quotas, priority and preemption",
                                       "admits a workload or evicts a lower one"]),
        ("volcano", "Gang scheduling: Volcano", ["all of a job's pods placed at once, or none"]),
        ("kube", "Placement: kube-scheduler scoring", ["pack (most allocated) or spread (least)",
                                                       "scored on GPUs only"]),
        ("pools", "GPU node pools", ["kind workers advertising simulated GPUs",
                                     "time-slicing: shared GPUs on one node"]),
        ("device", "GPU device layer (simulated)", ["GPUs advertised by a node-status patch",
                                                    "no device plugin, no GPU hardware"]),
    ]
    boxes: list[Box] = []
    y = 104
    for bid, title, lines in main:
        b = Box(bid, 40, y, 380, title, lines, "built")
        boxes.append(b)
        y += b.h + 26
    row = {b.id: b.y for b in boxes}
    mid, right = 460, 820
    boxes += [
        Box("slurm", mid, row["teams"], 320, "SLURM in containers", ["the training and experiment jobs,",
                                                                    "compared beside this stack"], "built"),
        Box("site", mid, row["kueue"], 320, "Dashboard (GitHub Pages)", ["static page from committed results",
                                                                        "every number traced to its file"], "built"),
        Box("collect", mid, row["volcano"], 320, "Event collector", ["pod and queue events from the API,",
                                                                    "every metric re-derived from them"], "built"),
        Box("grafana", mid, row["kube"], 320, "Grafana", ["simulated GPUs dashboard",
                                                          "real-VM DCGM dashboard (JSON)"], "built"),
        Box("prom", mid, row["pools"], 320, "Prometheus", ["scrapes the simulated exporter"], "built"),
        Box("simexp", mid, row["device"], 320, "Simulated DCGM-style exporter", ["per-GPU utilisation and memory,",
                                                                                "labelled simulated in every metric"],
            "built"),
        Box("fabric", right, row["teams"], 340, "Multi-node GPU fabric", ["NVLink or InfiniBand between nodes"], "nb"),
        Box("charge", right, row["queues"], 340, "Chargeback per team", ["cost per team from the usage data"], "nb"),
        Box("topo", right, row["kueue"], 340, "Topology-aware placement", ["needs racks and links modelled"], "nb"),
        Box("plugin", right, row["volcano"], 340, "Real GPU device plugin", ["the NVIDIA plugin on real nodes"], "nb"),
        Box("mig", right, row["kube"], 340, "MIG partitions", ["cut: no meaning on simulated GPUs"], "nb"),
        Box("dcgm", right, row["pools"], 340, "DCGM exporter on the real VM", ["read once a second, compared with",
                                                                             "the simulated exporter"], "real"),
        Box("vm", right, row["device"], 340, "One real GPU VM", ["driver, CUDA, container toolkit by hand",
                                                                 "synthetic training and inference load"], "real"),
    ]
    bottom = max(b.y + b.h for b in boxes)
    height = int(bottom + 60)
    groups = [Group(24, 66, 412, bottom - 52, "Built here: the scheduling stack", "lane"),
              Group(mid - 16, 66, 352, bottom - 52, "Observability and results", "lane"),
              Group(right - 16, 66, 372, bottom - 52, "Not built here, and the one real VM", "lane")]
    arrows = [Arrow("teams", "queues", "submit"), Arrow("queues", "kueue", "admit"), Arrow("kueue", "volcano"),
              Arrow("volcano", "kube", "place"), Arrow("kube", "pools", "bind"), Arrow("pools", "device"),
              Arrow("device", "simexp", "", "right"), Arrow("simexp", "prom", "", "up"),
              Arrow("prom", "grafana", "", "up"), Arrow("kube", "collect", "", "right"),
              Arrow("collect", "site", "", "up"), Arrow("vm", "dcgm", "", "up"), Arrow("dcgm", "grafana", "", "left")]
    subtitle = (("Where each evaluated policy acts on one shared pool of simulated GPUs on a laptop. Each policy ran "
                 "alone on a fresh cluster:"),
                "the stack shows where each one acts, not a tested combination.")
    svg = render("GPU Cluster Scheduler: system design on a shared GPU pool", 1180, height, groups, boxes, arrows,
                 SYSTEM_LEGEND, subtitle, SYSTEM_STYLE)
    return svg, boxes


BUILDERS = {"system-design.svg": system_design, "architecture.svg": architecture, "dataflow.svg": dataflow}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m gcs.diagrams")
    ap.add_argument("cmd", choices=("build", "check"))
    a = ap.parse_args(argv)
    bad = 0
    for name, fn in BUILDERS.items():
        svg, _ = fn()
        path = ASSETS / name
        if a.cmd == "build":
            ASSETS.mkdir(parents=True, exist_ok=True)
            path.write_text(svg)
            print(f"wrote {path}")
        elif not path.is_file() or path.read_text() != svg:
            print(f"{path} differs from a fresh build: run make diagrams", file=sys.stderr)
            bad = 1
    return bad


if __name__ == "__main__":
    sys.exit(main())
