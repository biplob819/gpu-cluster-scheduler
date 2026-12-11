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
    kind: str = "sim"  # sim | real | data | out, or a diagram's own class
    fill: int = 0  # at least this many body lines tall, so boxes in a row line up
    hh: float = 0  # a fixed height, for a tall box

    @property
    def h(self) -> float:
        return self.hh or PAD * 2 + LINE_H * (1 + max(len(self.lines), self.fill))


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


@dataclass
class Line:
    """An arrow along explicit points, ending at the last one; its label, if any, sits at `at`."""
    pts: list[tuple[float, float]]
    label: str = ""
    at: tuple[float, float] = (0, 0)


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


def render(title: str, width: int, height: int, groups: list[Group], boxes: list[Box], arrows: list[Arrow | Line],
           legend: list[tuple[str, str]], subtitle: tuple[str, ...] = (), extra_style: str = "",
           notes: tuple[tuple[float, float, str, str], ...] = ()) -> str:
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
        if g.title:
            out.append(f'<text class="gt" x="{g.x + 12}" y="{g.y + 20}">{_esc(g.title)}</text>')
    for x, y, cls, text in notes:  # free text: row labels in a gutter
        out.append(f'<text class="{cls}" x="{x}" y="{y}">{_esc(text)}</text>')
    for ar in arrows:
        if isinstance(ar, Line):
            out.append(f'<path class="arrow" d="M{" L".join(f"{x},{y}" for x, y in ar.pts)}"/>')
            if ar.label:
                out.append(f'<text class="small" x="{ar.at[0]}" y="{ar.at[1]}">{_esc(ar.label)}</text>')
            continue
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


LEGEND = [("sim", "laptop, simulated GPUs"), ("real", "one rented GPU VM (real)"), ("data", "committed data"),
          ("out", "what readers see")]


def architecture() -> tuple[str, list[Box]]:
    boxes = [
        Box("trace", 40, 70, 300, "Trace of jobs", ["one seeded synthetic trace", "a training and experiment subset"],
            "data"),
        Box("replay", 40, 180, 300, "Replayer", ["submits each job at its arrival time", "one Job per trace job, sleeping pods"]),
        Box("kind", 40, 290, 300, "kind cluster (Kubernetes)", ["workers advertise nvidia.com/gpu", "by a node-status patch"]),
        Box("sched", 40, 400, 300, "Scheduler under test", ["default | Volcano gang | pack, spread", "time-slicing | Kueue quotas + preempt"]),
        Box("collect", 40, 510, 300, "Collector", ["pod and workload events", "GPU allocation per node"]),
        Box("slurm", 380, 180, 280, "SLURM in containers", ["slurmctld and slurmd nodes", "gres over placeholder devices"]),
        Box("agent", 380, 290, 280, "Agent in the controller", ["sbatch at compressed times", "polls squeue -> the same events"]),
        Box("simgpu", 380, 400, 280, "Simulated exporter", ["simulated metrics from the pods", "Prometheus + Grafana (local)"]),
        Box("raw", 40, 640, 300, "Raw results, one folder per run", ["events, jobs, nodes, run, summary", "simulated: true, synthetic: true"],
            "data"),
        Box("report", 380, 640, 280, "Report", ["metrics and the latency model,", "verdicts and comparisons"]),
        Box("vm", 720, 70, 300, "Runbook, step by step", ["0 safeguard, 1a kernel, 1 driver", "2 CUDA, 3 toolkit, 4 DCGM, 5 jobs"],
            "real"),
        Box("dcgm", 720, 180, 300, "DCGM exporter 4.10.0", ["scraped once a second", "PyTorch training + vLLM service"],
            "real"),
        Box("land", 720, 290, 300, "Landing check", ["checks the copied-back folder", "against pins and launch record"],
            "real"),
        Box("realres", 720, 400, 300, "Real-VM results", ["DCGM scrapes, phases, run record", "comparison with the simulated exporter"],
            "data"),
        Box("sum", 380, 760, 280, "Summaries and comparisons", ["set medians, prereg verdicts", "SLURM vs kube, policies"],
            "data"),
        Box("site", 720, 760, 300, "Dashboard", ["built from committed results, every", "number traced to its file"],
            "out"),
        Box("grafana", 720, 640, 300, "Grafana JSON", ["simulated GPUs dashboard (laptop)", "real-VM DCGM dashboard"],
            "out"),
    ]
    groups = [Group(24, 48, 652, 560, "Laptop: kind or SLURM, simulated GPUs", "sim"),
              Group(704, 48, 332, 470, "Google Cloud g2-standard-4, one NVIDIA L4", "real")]
    arrows = [Arrow("trace", "replay"), Arrow("replay", "kind", "Kubernetes API"), Arrow("kind", "sched"),
              Arrow("sched", "collect", "bind, start, finish"), Arrow("collect", "raw"),
              Arrow("trace", "slurm", "subset", "right"), Arrow("slurm", "agent"),
              Arrow("agent", "raw", "", "left"), Arrow("raw", "report", "", "right"),
              Arrow("report", "sum"), Arrow("vm", "dcgm"), Arrow("dcgm", "land", "copied back"),
              Arrow("land", "realres"), Arrow("realres", "grafana", "metric names"),
              Arrow("sum", "site", "", "right"), Arrow("realres", "report", "", "left")]
    svg = render("GPU Cluster Scheduler: how the experiment is built", 1060, 880, groups, boxes, arrows, LEGEND)
    return svg, boxes


def dataflow() -> tuple[str, list[Box]]:
    x, w = 40, 440
    rows = [
        ("job", "1. A trace job", ["job_id, team, kind (train | infer | exp), priority", "gang size x GPUs per pod, submit_s, duration"], "data"),
        ("submit", "2. The replayer submits it", ["at its arrival time, compressed, via kubectl proxy", "a batch Job (+ PodGroup or LocalQueue per policy)"], "sim"),
        ("admit", "3. Admission (quota-preempt only)", ["Kueue admits within the team's quota", "or evicts a lower-priority workload"], "sim"),
        ("place", "4. Placement", ["default and spread: least allocated; pack: most", "gang: all pods at once or none (Volcano)"], "sim"),
        ("run", "5. The pods run", ["sleep for duration / speedup on simulated GPUs", "time-sliced experiments run slower"], "sim"),
        ("events", "6. The collector records events", ["submit, created, pending (+ reason), scheduled", "started, finished, preempted; node allocation"], "data"),
        ("metrics", "7. The report step derives the metrics", ["wait p50/p95, completion time, utilisation", "fragmentation, fairness, inference latency"], "sim"),
        ("verdict", "8. Prereg verdicts, published pass or fail", ["utilisation, gang training wait, inference p95,", "repeatability (the pre-registration)"], "out"),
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


# The system design is the decision view, for a PM or AI architect deciding how to run one shared GPU pool: who uses
# it and what each team needs, what goes wrong with no policy, the levers as named policies grouped by the question
# each answers, and each lever's trade-off and measured outcome in words. Each column follows one need from problem
# to lever to outcome. No versions, ports, file or module names, no numbers (tests/test_n61_views.py); the build
# view, with the components and versions, is architecture.svg.
SYSTEM_STYLE = """
.ctx{fill:#f4f4f4;stroke:#8a8a8a}.built{fill:#eef5fd;stroke:#257de0}.nb{fill:#ffffff;stroke:#8a8a8a;stroke-dasharray:6 4}
.grp.lane{stroke:none;fill:#f8fafc}.rl{font-weight:700;font-size:14px}.rs{font-size:12px;fill:#555555}
"""
SYSTEM_LEGEND = [("ctx", "the teams and their problems"), ("built", "built and tested here (simulated GPUs)"),
                 ("real", "the one real GPU VM"), ("nb", "not built here")]
SD_X0, SD_COL, SD_GAP = 176, 300, 24  # a gutter of row labels, then four columns, one per lever


def _col(i: int, span: int = 1) -> tuple[float, float]:
    """x and width of column i, spanning `span` columns."""
    return SD_X0 + i * (SD_COL + SD_GAP), span * SD_COL + (span - 1) * SD_GAP


def system_design() -> tuple[str, list[Box]]:
    rows = [  # (row label lines, fill, [(id, first column, span, title, lines, kind)])
        (("Who uses the pool", "and what each needs"), 3, [
            ("inf", 0, 1, "Inference teams", ["serve models to users all day;", "need: steady, low latency, so a",
                                              "service must stay placed"], "ctx"),
            ("train", 1, 1, "Training teams", ["multi-GPU jobs that run for hours;",
                                               "need: every GPU of a job at once", "(a whole gang), or none"], "ctx"),
            ("exp", 2, 2, "Experiment teams", ["many short, small jobs;",
                                               "need: cheap and quick; a share of one GPU is often enough"], "ctx")]),
        (("What goes wrong", "with no policy"), 3, [
            ("p-lat", 0, 1, "Inference latency spikes", ["a service waits for GPUs behind", "batch work, and its requests",
                                                         "queue until it is placed"], "ctx"),
            ("p-gang", 1, 1, "Half-started gangs hold GPUs", ["part of a training job starts and",
                                                              "holds its GPUs idle while it", "waits for the rest"],
             "ctx"),
            ("p-idle", 2, 2, "Idle GPUs while jobs queue", ["free GPUs left in pieces too small for the next job:",
                                                            "capacity that is paid for but unused"], "ctx")]),
        (("The levers", "by the question", "each answers"), 4, [
            ("l-quota", 0, 1, "Who gets admitted?", ["Policy: team quotas and preemption",
                                                     "each team has a GPU share; urgent", "work may evict lower-priority",
                                                     "work, which runs again later"], "built"),
            ("l-gang", 1, 1, "Do multi-GPU jobs start whole?", ["Policy: gang scheduling",
                                                                "all of a job's GPUs at once, or",
                                                                "the job waits; nothing half-starts"], "built"),
            ("l-place", 2, 1, "Where do jobs land?", ["Policy: pack or spread", "pack fills busy nodes first to",
                                                      "keep whole nodes free; spread", "evens the load across nodes"],
             "built"),
            ("l-share", 3, 1, "Can GPUs be shared?", ["Policy: time-slicing", "small jobs take turns on one",
                                                      "GPU; each runs slower"], "built")]),
        (("What each did", "outcome and trade-off,", "measured, in words"), 4, [
            ("out-quota", 0, 1, "Inference stayed placed", ["latency met the pre-registered bar;",
                                                            "trade-off: it evicts lower-priority",
                                                            "work, which must run again, and",
                                                            "training waited longer"], "built"),
            ("out-gang", 1, 1, "Half-started waste gone", ["almost no GPU time held by",
                                                           "half-started jobs; inference", "latency also under the bar;",
                                                           "but barely moved training wait"], "built"),
            ("out-place", 2, 1, "Small, mixed effect", ["pack: utilisation about the same,",
                                                        "inference latency worse;", "spread: inference latency better,",
                                                        "still well above the bar"], "built"),
            ("out-share", 3, 1, "Worst on this trace", ["lowest utilisation, longest",
                                                        "training waits and highest", "inference latency of every",
                                                        "policy tried"], "built")]),
        (("Overall",), 1, [
            ("overall", 0, 4, "No policy moved utilisation the pre-registered amount",
             [("the largest gain, under quotas and preemption, counted GPU time spent on work that was evicted and "
               "run again")], "built")]),
        (("Not covered", "and the one real", "GPU machine"), 3, [
            ("fabric", 0, 1, "Real GPU fabric between nodes", ["no fast links between GPU nodes;",
                                                               "one simulated pool on a laptop"], "nb"),
            ("mig", 1, 1, "MIG partitions", ["hardware slices of one GPU;", "no meaning on simulated GPUs"], "nb"),
            ("charge", 2, 1, "Chargeback per team", ["cost per team from the usage", "data; not built"], "nb"),
            ("vm", 3, 1, "One real GPU machine", ["set up by hand to check the", "simulated GPU metrics: utilisation",
                                                  "was close, memory use was not"], "real")]),
    ]
    boxes: list[Box] = []
    groups: list[Group] = []
    notes: list[tuple[float, float, str, str]] = []
    width = SD_X0 + 4 * SD_COL + 3 * SD_GAP + 24
    y = 84
    for labels, fill, items in rows:
        row = [Box(bid, *_col(c, span)[:1], y + 14, _col(c, span)[1], title, lines, kind, fill)
               for bid, c, span, title, lines, kind in items]
        h = max(b.h for b in row)
        groups.append(Group(12, y, width - 24, h + 28, "", "lane"))
        for i, text in enumerate(labels):
            notes.append((28, y + 34 + 17 * i, "rl" if i == 0 else "rs", text))
        boxes += row
        y += h + 28 + 16
    by = {b.id: b for b in boxes}

    def down(a: str, b: str, bx: float | None = None) -> Line:
        """From a's bottom centre to b's top, at b's centre (an elbow when they differ)."""
        A, B = by[a], by[b]
        x1, x2, y1, y2 = A.x + A.w / 2, (B.x + B.w / 2) if bx is None else bx, A.y + A.h, B.y - 2
        if abs(x1 - x2) < 1:
            return Line([(x1, y1), (x2, y2)])
        mid = (y1 + B.y) / 2
        return Line([(x1, y1), (x1, mid), (x2, mid), (x2, y2)])

    arrows = [down("inf", "p-lat"), down("train", "p-gang"), down("exp", "p-idle"),
              down("p-lat", "l-quota"), down("p-gang", "l-gang"), down("p-idle", "l-place"), down("p-idle", "l-share"),
              down("l-quota", "out-quota"), down("l-gang", "out-gang"), down("l-place", "out-place"),
              down("l-share", "out-share")]
    for o in ("out-quota", "out-gang", "out-place", "out-share"):
        arrows.append(down(o, "overall", by[o].x + by[o].w / 2))
    subtitle = (("For a PM or AI architect deciding how to run one GPU pool shared by three kinds of team. Each column "
                 "follows a need from the problem to the lever that answers it and what that lever did."),
                ("Measured on simulated GPUs with a synthetic trace. Each policy ran alone on a fresh cluster, so the "
                 "levers were not tested in combination."))
    svg = render("System design: deciding how to run a shared GPU pool", width, int(y + 34), groups, boxes, arrows,
                 SYSTEM_LEGEND, subtitle, SYSTEM_STYLE, tuple(notes))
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
