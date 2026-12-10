"""Static results dashboard (N6.1): one self-contained `site/index.html` built from committed files only.

Every number in the page's visible text sits in an element that names where it comes from:

    <span class="n" data-src="results/..." data-ptr="/policies/gang/utilisation" data-fmt=".3f">0.684</span>

- `data-src`: a file git tracks under `results/`, or `docs/compute-log.md` (the cost record). Nothing else.
- `data-ptr`: a JSON pointer into it. In a `.jsonl` (or JSON-lines `.log`) file the first segment is the line (negative counts from the
  end); in a `.txt` file `/lines/<i>`; in the compute log `/rows/<i>/<column>`. A `*` segment takes every element;
  elements without the rest of the path are skipped.
- `data-agg` (with a `*`): `sum`, `count`, `max` or `min`. `data-scale`: a factor applied before formatting.
- `data-fmt`: a Python format spec; `s` shows a string as it is.

Identifiers (run ids, versions, file names, dates, decision numbers) are in `<code>`. `tests/test_n61_site.py`
resolves every traced element on its own, checks the shown text, and fails on a digit anywhere else in the visible
text. Charts carry `data-src` and the parameters of their scale, so the tests re-derive each series from the file.

    python -m gcs.site build [--out site]      # write site/index.html
    python -m gcs.site check [--out site]      # exit 1 if the committed page differs from a fresh build
"""

from __future__ import annotations

import argparse
import html
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COST_LOG = "docs/compute-log.md"
TRACE = "synthetic-v1-seed42"
POLICY_FILE = f"results/comparisons/policies-{TRACE}.json"
POLICIES = ["default", "gang", "pack", "spread", "timeslice", "quota-preempt"]
SLURM_FILES = {n: f"results/comparisons/slurm-vs-kube-trainexp-{TRACE}-set{n}.json" for n in (1, 2)}
REALVM_RUN = "realvm-gcp-g2-standard-4-20261210T084152Z"
REALVM = f"results/real-vm/{REALVM_RUN}"
REPO = "https://github.com/biplob819/gpu-cluster-scheduler"
NODES = ["gcs-worker", "gcs-worker2", "gcs-worker3"]
AGGS = {"sum": sum, "count": len, "max": max, "min": min}


class SiteError(Exception):
    pass


# ---- sources -----------------------------------------------------------------------------------------------------

def tracked_files(root: Path) -> set[str]:
    out = subprocess.run(["git", "ls-files", "results", COST_LOG], cwd=root, capture_output=True, text=True,
                         check=True).stdout
    return set(out.splitlines())


def parse_cost_log(text: str) -> dict:
    """The compute log's table as rows of {column: cell}."""
    lines = [ln for ln in text.splitlines() if ln.startswith("|")]
    if len(lines) < 2:
        raise SiteError("compute log has no table")
    cells = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in lines]
    header = cells[0]
    return {"rows": [dict(zip(header, row, strict=True)) for row in cells[2:]]}


def load(root: Path, src: str):
    p = root / src
    if src == COST_LOG:
        return parse_cost_log(p.read_text())
    if src.endswith((".jsonl", ".log")):  # train.log is JSON lines
        return [json.loads(ln) for ln in p.read_text().splitlines() if ln.strip()]
    if src.endswith(".json"):
        return json.loads(p.read_text())
    if src.endswith(".txt"):
        return {"lines": p.read_text().splitlines()}
    raise SiteError(f"cannot read {src}")


def _segments(ptr: str) -> list[str]:
    if not ptr.startswith("/"):
        raise SiteError(f"pointer must start with /: {ptr}")
    return [s.replace("~1", "/").replace("~0", "~") for s in ptr[1:].split("/")]


_MISSING = object()


def _walk(node, segs: list[str]):
    if not segs:
        return node
    head, rest = segs[0], segs[1:]
    if head == "*":
        items = node if isinstance(node, list) else list(node.values())
        out = [_walk(x, rest) for x in items]
        return [x for x in out if x is not _MISSING]
    if isinstance(node, list):
        try:
            node = node[int(head)]
        except (ValueError, IndexError):
            return _MISSING
        return _walk(node, rest)
    if isinstance(node, dict) and head in node:
        return _walk(node[head], rest)
    return _MISSING


def resolve(doc, ptr: str):
    v = _walk(doc, _segments(ptr))
    if v is _MISSING:
        raise SiteError(f"no value at {ptr}")
    return v


def number(v) -> float:
    if isinstance(v, bool) or v is None:
        raise SiteError(f"not a number: {v!r}")
    return float(v)


def shown(value, fmt: str, agg: str | None = None, scale: float | None = None) -> str:
    """The text a traced element shows for a resolved value."""
    if agg:
        value = AGGS[agg]([number(x) for x in value]) if agg != "count" else len(value)
    if fmt == "s":
        return str(value)
    v = number(value)
    if scale is not None:
        v *= scale
    if fmt.endswith("d"):
        if v != int(v):
            raise SiteError(f"{v!r} is not a whole number for format {fmt!r}")
        return format(int(v), fmt)
    return format(v, fmt)


class Sources:
    def __init__(self, root: Path):
        self.root = root
        self.tracked = tracked_files(root)
        self._docs: dict[str, object] = {}

    def doc(self, src: str):
        if src != COST_LOG and not src.startswith("results/"):
            raise SiteError(f"{src}: the dashboard reads results/ and {COST_LOG} only")
        if src not in self.tracked:
            raise SiteError(f"{src} is not committed (git ls-files)")
        if src not in self._docs:
            self._docs[src] = load(self.root, src)
        return self._docs[src]

    def get(self, src: str, ptr: str):
        return resolve(self.doc(src), ptr)


# ---- page pieces -------------------------------------------------------------------------------------------------

def esc(s) -> str:
    return html.escape(str(s), quote=True)


def code(s) -> str:
    return f"<code>{esc(s)}</code>"


class Page:
    def __init__(self, sources: Sources):
        self.s = sources

    def n(self, src: str, ptr: str, fmt: str, agg: str | None = None, scale: float | None = None,
          tag: str = "span", cls: str = "n", extra: str = "") -> str:
        text = shown(self.s.get(src, ptr), fmt, agg, scale)
        attrs = f'data-src="{esc(src)}" data-ptr="{esc(ptr)}" data-fmt="{esc(fmt)}"'
        if agg:
            attrs += f' data-agg="{agg}"'
        if scale is not None:
            attrs += f' data-scale="{scale!r}"'
        return f'<{tag} class="{cls}" {attrs}{extra}>{esc(text)}</{tag}>'

    def value(self, src: str, ptr: str):
        return self.s.get(src, ptr)


def status_chip(page: Page, src: str, ptr: str) -> str:
    status = page.value(src, ptr)
    kind = "pass" if status == "pass" else "fail" if status == "fail" else "info"
    icon = {"pass": "&#10003;", "fail": "&#10007;", "info": "&#8226;"}[kind]
    return f'<span class="chip {kind}"><span aria-hidden="true">{icon}</span> {page.n(src, ptr, "s")}</span>'


def set_run(page: Page, policy: str, repeat: int = 0) -> str:
    set_id = page.value(POLICY_FILE, f"/policies/{policy}/set_id")
    return f"{policy}-{TRACE}-{set_id}-r{repeat}"


# ---- charts ------------------------------------------------------------------------------------------------------

def bar_chart(page: Page, title: str, ptr_tpl: str, fmt: str, label_w: int = 120, w: int = 420) -> str:
    """Horizontal bars on a fixed 0-1 domain (an allocated share), one per policy, labelled with the value."""
    row_h, gap = 22, 8
    h = len(POLICIES) * (row_h + gap) + gap
    out = [(f'<svg class="chart" role="img" aria-label="{esc(title)}" viewBox="0 0 {label_w + w + 70} {h}" '
           f'data-chart="bars" data-src="{POLICY_FILE}" data-x0="{label_w}" data-w="{w}">')]
    out.append(f'<line class="axis" x1="{label_w}" y1="0" x2="{label_w}" y2="{h}"/>')
    for i, p in enumerate(POLICIES):
        y = gap + i * (row_h + gap)
        ptr = ptr_tpl.format(p=p)
        v = number(page.value(POLICY_FILE, ptr))
        bw = round(v * w, 2)
        out.append(f'<text class="lbl" x="{label_w - 8}" y="{y + row_h - 6}" text-anchor="end">{esc(p)}</text>')
        out.append(f'<rect class="bar" x="{label_w}" y="{y}" width="{bw}" height="{row_h}" rx="4" '
                   f'data-ptr="{esc(ptr)}"><title>{esc(p)}</title></rect>')
        out.append(page.n(POLICY_FILE, ptr, fmt, tag="text", cls="n val",
                          extra=f' x="{label_w + bw + 6}" y="{y + row_h - 6}"'))
    out.append("</svg>")
    return "".join(out)


def step_points(rows: list[dict], node: str, x0: float, w: float, tmax: float, ybase: float, h: float) -> str:
    """Allocated share of one node as a step line: each row holds until that node's next row."""
    pts: list[tuple[float, float]] = []
    for r in rows:
        if r["node"] != node:
            continue
        x = round(x0 + r["t_s"] / tmax * w, 2)
        y = round(ybase - r["gpus_allocated"] / r["gpus_total"] * h, 2)
        if pts:
            pts.append((x, pts[-1][1]))
        pts.append((x, y))
    return " ".join(f"{x},{y}" for x, y in pts)


def alloc_chart(page: Page, policy: str) -> str:
    run = set_run(page, policy)
    src = f"results/raw/{run}/nodes.jsonl"
    rows = page.s.doc(src)
    tmax = number(rows[-1]["t_s"])
    x0, w, lane_h, gap = 92, 520, 34, 10
    h = len(NODES) * (lane_h + gap) + gap
    out = [(f'<figure class="alloc"><figcaption><b>{esc(policy)}</b> &middot; run {code(run)} &middot; '
           f'last row at {page.n(src, "/-1/t_s", ",.0f")} trace s</figcaption>'
           f'<svg class="chart" role="img" aria-label="Simulated GPUs allocated per node, {esc(policy)}" '
           f'viewBox="0 0 {x0 + w + 10} {h}" data-chart="alloc" data-src="{src}" data-x0="{x0}" data-w="{w}" '
           f'data-tmax="{tmax!r}">')]
    for i, node in enumerate(NODES):
        top = gap + i * (lane_h + gap)
        base = top + lane_h
        out.append(f'<rect class="lane" x="{x0}" y="{top}" width="{w}" height="{lane_h}"/>')
        out.append(f'<text class="lbl id" x="{x0 - 8}" y="{base - 12}" text-anchor="end">{esc(node)}</text>')
        pts = step_points(rows, node, x0, w, tmax, base, lane_h)
        out.append(f'<polyline class="s{i + 1}" points="{pts}" data-node="{node}" data-ybase="{base}" '
                   f'data-h="{lane_h}"/>')
    out.append("</svg></figure>")
    return "".join(out)


DCGM_CHARTS = [
    # (metric, title, unit, domain source): domain "ratio" = 0-1; "capacity" = the GPU's framebuffer; "peak" = max
    ('DCGM_FI_DEV_GPU_UTIL_RATIO{gpu="0"}', "GPU utilisation (ratio; full height is fully busy)", "ratio"),
    ('DCGM_FI_DEV_FB_USED_BYTES{gpu="0"}', "Framebuffer used (bytes; full height is the capacity)", "capacity"),
    ('DCGM_FI_DEV_BOARD_POWER_WATTS{gpu="0"}', "Board power (W; full height is the run's peak)", "peak"),
    ('DCGM_FI_DEV_GPU_TEMP_CELSIUS{gpu="0"}', "GPU temperature (C; full height is the run's peak)", "peak"),
]
CAPACITY = 'DCGM_FI_DEV_FB_CAPACITY_BYTES{gpu="0"}'


def dcgm_chart(page: Page, metric: str, title: str, domain: str) -> str:
    src = f"{REALVM}/dcgm.jsonl"
    rows = [r for r in page.s.doc(src) if r.get("ok") and metric in r.get("values", {})]
    phases = page.s.doc(f"{REALVM}/phases.jsonl")
    t0 = number(phases[0]["start_wall_s"])
    t1 = number(phases[-1]["end_wall_s"])
    if domain == "ratio":
        vmax, note = 1.0, ""
    elif domain == "capacity":
        vmax = number(rows[0]["values"][CAPACITY])
        note = (f" capacity {page.n(f'{REALVM}/comparison.json', '/gpu/capacity_mib', ',.0f')} MiB;"
                f" peak used {page.n(src, '/*/values/' + metric, ',.0f', agg='max', scale=1 / 2**20)} MiB")
    else:
        vmax = max(number(r["values"][metric]) for r in rows)
        unit = "W" if "POWER" in metric else "C"
        note = f" peak {page.n(src, '/*/values/' + metric, '.1f', agg='max')} {unit}"
    x0, w, ch, top = 10, 600, 90, 18
    base = top + ch
    out = [(f'<figure class="dcgm"><figcaption>{esc(title)}.{note}</figcaption>'
           f'<svg class="chart" role="img" aria-label="{esc(title)}" viewBox="0 0 {x0 + w + 10} {base + 6}" '
           f'data-chart="dcgm" data-src="{src}" data-metric="{esc(metric)}" data-x0="{x0}" data-w="{w}" '
           f'data-t0="{t0!r}" data-t1="{t1!r}" data-ybase="{base}" data-h="{ch}" data-vmax="{vmax!r}">')]
    for i, ph in enumerate(phases):
        a = round(x0 + (number(ph["start_wall_s"]) - t0) / (t1 - t0) * w, 2)
        b = round(x0 + (number(ph["end_wall_s"]) - t0) / (t1 - t0) * w, 2)
        busy = ph["phase"] in ("train", "infer-load", "infer")
        out.append(f'<rect class="phase {"busy" if busy else "idle"}" x="{a}" y="{top}" width="{round(b - a, 2)}" '
                   f'height="{ch}" data-phase="{esc(ph["phase"])}"><title>{esc(ph["phase"])}</title></rect>')
        if ph["phase"] in ("train", "infer"):
            out.append(f'<text class="ph" x="{a + 2}" y="{top - 5}">{esc(ph["phase"])}</text>')
    pts = " ".join(f'{round(x0 + (number(r["wall_s"]) - t0) / (t1 - t0) * w, 2)},'
                   f'{round(base - number(r["values"][metric]) / vmax * ch, 2)}' for r in rows)
    out.append(f'<polyline class="s1" points="{pts}"/>')
    out.append(f'<line class="axis" x1="{x0}" y1="{base}" x2="{x0 + w}" y2="{base}"/>')
    out.append("</svg></figure>")
    return "".join(out)


# ---- sections ----------------------------------------------------------------------------------------------------

def section_verdicts(pg: Page) -> str:
    f = POLICY_FILE
    rows = []
    for key in ("utilisation", "gang", "inference"):
        rows.append(f"<tr><td>{pg.n(f, f'/thresholds/{key}/prereg', 's')}</td>"
                    f"<td>{status_chip(pg, f, f'/thresholds/{key}/status')}</td>"
                    f"<td class='small'>{pg.n(f, f'/thresholds/{key}/verdict', 's')}</td></tr>")
    base = f"results/summaries/default-{TRACE}-{pg.value(f, '/policies/default/set_id')}.json"
    return f"""
<section id="verdicts"><h2>Pre-registered thresholds, as published</h2>
<p>Thresholds were committed in {code('docs/prereg.md')} before any measured run (prereg commit
{pg.n(base, '/prereg_sha', 's')}). Two of the three fail. They are shown as they came out.</p>
<table><thead><tr><th>Threshold (owner, prereg)</th><th>Result</th><th>Verdict text in the results</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<p class="small">Best utilisation gain: {pg.n(f, '/thresholds/utilisation/gain_points', '.2f')} points
({pg.n(f, '/thresholds/utilisation/best_policy', 's')}); gang training <code>p95</code> wait fell
{pg.n(f, '/thresholds/gang/fall_pct', '.2f')}%. Source: {code(f)}.</p>
</section>"""


def section_policies(pg: Page) -> str:
    f = POLICY_FILE
    head = ("<tr><th>Policy</th><th>Setup</th><th>Utilisation</th><th>Useful utilisation</th>"
            "<th>Training <code>p95</code> wait (trace s)</th><th>Partial-gang GPU-h</th><th>Lost GPU-h</th>"
            "<th>Inference <code>p95</code> (ms)</th><th>Worst job's inference <code>p95</code> (ms)</th>"
            "<th>Repeat rule</th></tr>")
    body = []
    for p in POLICIES:
        b = f"/policies/{p}"
        body.append(
            f"<tr><td><b>{esc(p)}</b></td><td class='small'>{pg.n(f, b + '/setup', 's')}</td>"
            f"<td>{pg.n(f, b + '/utilisation', '.3f')}</td><td>{pg.n(f, b + '/useful_utilisation', '.3f')}</td>"
            f"<td>{pg.n(f, b + '/wait_p95_s_train', ',.0f')}</td><td>{pg.n(f, b + '/partial_gang_gpu_h', '.2f')}</td>"
            f"<td>{pg.n(f, b + '/lost_gpu_h', '.2f')}</td><td>{pg.n(f, b + '/inference_p95_ms', ',.1f')}</td>"
            f"<td>{pg.n(f, b + '/inference_worst_job_p95_ms', ',.1f')}</td>"
            f"<td>{status_chip(pg, f, b + '/repeat_verdict')}</td></tr>")
    gang_sum = f"results/summaries/gang-{TRACE}-{pg.value(f, '/policies/gang/set_id')}.json"
    return f"""
<section id="policies"><h2>Policy comparison</h2>
<p>Six policies replay the same <b>SYNTHETIC</b> trace {code(TRACE)} on <b>SIMULATED</b> GPUs, each on a fresh
laptop kind cluster, {pg.n(gang_sum, '/runs', 'd', agg='count')} repeats, at
{pg.n(gang_sum, '/speedup', '.0f')}x time compression. Medians over the repeats. Inference latency is modelled
from SYNTHETIC service times ({code('D-18')}, {code('D-19')}). Utilisation is the allocated share; useful
utilisation leaves out GPU time lost to preemption.</p>
<div class="scroll"><table><thead>{head}</thead><tbody>{''.join(body)}</tbody></table></div>
<h3>Allocated share (utilisation), median of the repeats</h3>
{bar_chart(pg, "Utilisation per policy", "/policies/{p}/utilisation", ".3f")}
<p class="small">Bars on a fixed scale from none of the GPUs to all of them. Source: {code(f)}; set summaries and run ids in
{code('results/summaries/')}.</p>
</section>"""


def section_timeline(pg: Page) -> str:
    charts = "".join(alloc_chart(pg, p) for p in POLICIES)
    return f"""
<section id="timeline"><h2>Placement timeline per policy</h2>
<p>Share of each node's SIMULATED GPUs allocated over trace time, repeat {code('r0')} of each set, from the
collector's {code('nodes.jsonl')}. Each lane runs from no GPU allocated (bottom) to all of them (top);
{code('gcs-worker')} and {code('gcs-worker2')} advertise four simulated {code('L4')} GPUs each, {code('gcs-worker3')}
eight simulated {code('A100')} GPUs. Under timeslice, {code('gcs-worker2')} offers time-shared slots ({code('D-21')}).</p>
<div class="legend"><span class="key s1"></span>{code('gcs-worker')} <span class="key s2"></span>{code('gcs-worker2')}
<span class="key s3"></span>{code('gcs-worker3')}</div>
<div class="grid">{charts}</div>
</section>"""


def section_fairness(pg: Page) -> str:
    rows = []
    for p in POLICIES:
        src = f"results/summaries/{p}-{TRACE}-{pg.value(POLICY_FILE, f'/policies/{p}/set_id')}.json"
        per = "".join(pg.n(src, f"/per_repeat/fairness_jain_team/{i}", ".3f") + ("" if i == 2 else ", ")
                      for i in range(3))
        rows.append(f"<tr><td><b>{esc(p)}</b></td><td>{pg.n(src, '/medians/fairness_jain_team', '.3f')}</td>"
                    f"<td>{per}</td><td class='small'>{code(src)}</td></tr>")
    return f"""
<section id="fairness"><h2>Fairness across teams</h2>
<p>Jain's index across the three teams of each team's mean of duration over job completion time ({code('D-11')}):
one means every team's jobs were slowed alike. It is close to one under every policy on this trace.</p>
<table><thead><tr><th>Policy</th><th>Median</th><th>Per repeat</th><th>Source</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
</section>"""


SLURM_ROWS = [("wait_p50_s", "Queue wait <code>p50</code>, all jobs (trace s)", ",.1f"),
              ("wait_p95_s", "Queue wait <code>p95</code>, all jobs (trace s)", ",.0f"),
              ("wait_p95_s_train", "Queue wait <code>p95</code>, training (trace s)", ",.0f"),
              ("jct_p50_s", "Job completion time <code>p50</code> (trace s)", ",.0f"),
              ("jct_p95_s", "Job completion time <code>p95</code> (trace s)", ",.0f"),
              ("utilisation", "GPU allocation share", ".3f"),
              ("fragmentation_mean", "Fragmentation (mean)", ".3f"),
              ("makespan_s", "Makespan (trace s)", ",.0f"),
              ("partial_gang_gpu_h", "GPU-hours held by partly started gangs", ".2f"),
              ("fairness_jain_team", "Fairness across teams (Jain)", ".3f")]


def section_slurm(pg: Page) -> str:
    head = "<tr><th>Metric (median of the repeats)</th>" + "".join(
        f"<th>Set {pg.n(SLURM_FILES[n], '/pair', 'd')} {s}</th>" for n in (1, 2) for s in ("SLURM", "kube")) + "</tr>"
    body = []
    for key, label, fmt in SLURM_ROWS:
        cells = "".join(f"<td>{pg.n(SLURM_FILES[n], f'/rows/{key}/{side}/median', fmt)}</td>"
                        for n in (1, 2) for side in ("slurm", "kube"))
        body.append(f"<tr><td>{label}</td>{cells}</tr>")
    rep = "".join(f"<td class='small'>{pg.n(SLURM_FILES[n], f'/sets/{side}/repeatability', 's')}</td>"
                  for n in (1, 2) for side in ("slurm", "kube"))
    body.append(f"<tr><td>Prereg repeat rule</td>{rep}</tr>")
    f1 = SLURM_FILES[1]
    return f"""
<section id="slurm"><h2>SLURM vs Kubernetes</h2>
<p>SLURM {code('24.11.5')} in containers (backfill) against the default kube-scheduler on the train and experiment subset of
the trace ({pg.n(f1, '/n_jobs', 'd')} jobs, still SYNTHETIC), both on SIMULATED GPUs. Two sets per scheduler,
published side by side and never pooled ({code('D-15')}). The comparison file's verdict:
{pg.n(f1, '/verdict', 's')}.</p>
<div class="scroll"><table><thead>{head}</thead><tbody>{''.join(body)}</tbody></table></div>
<p class="small">The first set ran under heavy host load; priority is a partition factor on SLURM and only a label under
the default kube policy; backfill plans with declared time limits. The README lists every caveat. Sources:
{code(SLURM_FILES[1])}, {code(SLURM_FILES[2])}.</p>
</section>"""


def section_realvm(pg: Page) -> str:
    run = f"{REALVM}/run.json"
    cmp_ = f"{REALVM}/comparison.json"
    train = f"{REALVM}/train.log"
    facts = [("GPU", pg.n(run, "/gpu_name", "s")), ("Machine", pg.n(run, "/instance_type", "s")),
             ("Kernel", pg.n(run, "/kernel", "s")), ("NVIDIA driver", pg.n(run, "/driver_version", "s")),
             ("CUDA", pg.n(run, "/cuda_version", "s")),
             ("Container toolkit", pg.n(run, "/container_toolkit_version", "s")),
             ("DCGM exporter", pg.n(run, "/exporter_image", "s")),
             ("Inference model", pg.n(run, "/model", "s")), ("simulated (run.json)", pg.n(run, "/simulated", "s")),
             ("synthetic workload (run.json)", pg.n(run, "/synthetic_workload", "s"))]
    fact_rows = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in facts)
    wrows = []
    for i in range(len(pg.value(cmp_, "/windows"))):
        b = f"/windows/{i}"
        m = b + "/metrics"
        u = m + "/gcs_simulated_dcgm_fi_dev_gpu_util"
        fb = m + "/gcs_simulated_dcgm_fi_dev_fb_used"
        wrows.append(
            f"<tr><td>{pg.n(cmp_, b + '/window', 's')}</td><td>{pg.n(cmp_, b + '/n_scrapes', 'd')}</td>"
            f"<td>{pg.n(cmp_, u + '/real/p50', '.1f')}</td><td>{pg.n(cmp_, u + '/simulated', '.0f')}</td>"
            f"<td>{pg.n(cmp_, u + '/share_within_tolerance', '.1f', scale=100.0)}%</td>"
            f"<td>{pg.n(cmp_, fb + '/real/p50', ',.0f')}</td><td>{pg.n(cmp_, fb + '/simulated', ',.0f')}</td>"
            f"<td>{pg.n(cmp_, fb + '/share_within_tolerance', '.1f', scale=100.0)}%</td></tr>")
    charts = "".join(dcgm_chart(pg, m, t, d) for m, t, d in DCGM_CHARTS)
    check = f"{REALVM}/runbook-check.txt"
    checks = "".join(f"<li>{pg.n(check, f'/lines/{i}', 's')}</li>" for i in range(len(pg.value(check, '/lines'))))
    return f"""
<section id="realvm"><h2>The real-VM run: DCGM metrics from one rented GPU</h2>
<p>One Google Cloud VM, set up by hand with {code('runbook/')}: driver, CUDA, container toolkit and the DCGM
exporter installed step by step, then one SYNTHETIC training job and one inference service, with the exporter
scraped once a second. This is REAL hardware running SYNTHETIC load. Run {code(REALVM_RUN)}.</p>
<table class="facts"><tbody>{fact_rows}</tbody></table>
<p>Scrapes: {pg.n(cmp_, '/scrapes/ok', 'd')} ok of {pg.n(cmp_, '/scrapes/total', 'd')}. Training job:
{pg.n(train, '/-1/steps', ',d')} steps in {pg.n(train, '/-1/wall_s', '.1f')} s
({pg.n(train, '/-1/steps_per_s', '.2f')} steps/s, peak memory {pg.n(train, '/-1/max_mem_mib', ',d')} MiB).</p>
<h3>Real against the simulator's prediction for the same jobs</h3>
<p>{pg.n(cmp_, '/note', 's')} Tolerance: {pg.n(cmp_, '/windows/0/metrics/gcs_simulated_dcgm_fi_dev_gpu_util/tolerance',
'.0f')} points of utilisation, {pg.n(cmp_, '/windows/0/metrics/gcs_simulated_dcgm_fi_dev_fb_used/tolerance', ',.1f')}
MiB of framebuffer.</p>
<div class="scroll"><table><thead><tr><th>Window</th><th>Scrapes</th><th>GPU util real <code>p50</code> (%)</th>
<th>Simulated (%)</th><th>Within tolerance</th><th>FB used real <code>p50</code> (MiB)</th><th>Simulated (MiB)</th>
<th>Within tolerance</th></tr></thead><tbody>{''.join(wrows)}</tbody></table></div>
<p class="small">The simulator declares a fixed utilisation and half the framebuffer for a job that holds a GPU; the
real training job used far less memory than that and the inference server (vLLM) far more. Utilisation was within
tolerance for most scrapes of the steady windows. Source: {code(cmp_)}.</p>
<h3>DCGM time series, with the run's phases</h3>
<div class="legend"><span class="key busy"></span>job holding the GPU <span class="key idle"></span>idle</div>
{charts}
<h3><code>make runbook-check</code> on the VM</h3><ul class="mono">{checks}</ul>
</section>"""


def section_costs(pg: Page) -> str:
    log = pg.value(COST_LOG, "/rows")
    rows = []
    for i, r in enumerate(log):
        if number(r["Cost (USD)"]) == 0:
            continue
        b = f"/rows/{i}"
        rows.append(f"<tr><td>{pg.n(COST_LOG, b + '/Date', 's')}</td><td class='small'>"
                    f"{pg.n(COST_LOG, b + '/Provider', 's')}</td><td>{pg.n(COST_LOG, b + '/Hours', '.2f')}</td>"
                    f"<td>${pg.n(COST_LOG, b + '/Cost (USD)', '.2f')}</td>"
                    f"<td class='small'>{pg.n(COST_LOG, b + '/Run IDs', 's')}</td></tr>")
    return f"""
<section id="runbook"><h2>Runbook status and cost</h2>
<p>Paid GPU time in this repo: <b>${pg.n(COST_LOG, '/rows/*/Cost (USD)', '.2f', agg='sum')}</b> over
{pg.n(COST_LOG, '/rows/*/Cost (USD)', 'd', agg='count')} logged sessions, of which the paid ones are
below; every laptop session cost nothing. The first two paid sessions were lost before anything ran (the VM was
created while the orchestrating session was blocked on a question); the third landed the results above.</p>
<table><thead><tr><th>Date</th><th>Provider</th><th>Hours</th><th>Cost</th><th>Run id</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<p>What has <b>not</b> run on a VM: the runbook as it stands now. In the third session the image booted kernel
{code('7.0.0-1021-gcp')}, the pinned driver did not build for it, and the kernel was changed by hand mid-session.
That fix became {code('runbook/01a-kernel.sh')} ({code('step 1a')}, kernel pinned to {pg.n(f'{REALVM}/run.json', '/kernel', 's')},
{code('D-28')}, {code('L-25')}), plus a kernel check in {code('step 1')} and the reviews' minor fixes. Those changes are
tested on the laptop only; a further paid session needs the owner's go and a fresh runbook review first.</p>
<p class="small">Hours and costs from {code(COST_LOG)}; costs are hours times the hourly price, to be confirmed
against the billing report.</p>
</section>"""


CSS = """
:root{color-scheme:light;--bg:#ffffff;--fg:#191919;--muted:#666666;--line:#d9d9d9;--lane:#f4f4f4;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--busy:#cce3fd;--idle:#f4f4f4;--pass:#0a7d24;--fail:#c62828;}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#191919;--fg:#efefef;--muted:#9c9c9c;
--line:#383838;--lane:#222222;--s1:#338ced;--s2:#e76624;--s3:#00a888;--busy:#0f4a96;--idle:#262626;
--pass:#3fb950;--fail:#ff6b6b;}}
body{font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);
color:var(--fg);margin:0 auto;max-width:1080px;padding:0 20px 60px}
h1{font-size:26px;margin:28px 0 4px}h2{font-size:20px;margin:36px 0 8px;border-top:1px solid var(--line);
padding-top:20px}h3{font-size:16px;margin:20px 0 6px}
.banner{background:var(--lane);border-left:4px solid var(--s2);padding:10px 14px;margin:14px 0}
nav a{margin-right:12px;color:var(--fg)}a{color:var(--s1)}
table{border-collapse:collapse;margin:8px 0;font-size:14px}th,td{border-bottom:1px solid var(--line);
padding:5px 8px;text-align:left;vertical-align:top}th{color:var(--muted);font-weight:600}
.scroll{overflow-x:auto}.small{font-size:12.5px;color:var(--muted)}code{font-size:12.5px}
.mono{font-family:ui-monospace,Menlo,monospace;font-size:12.5px}
.chip{display:inline-block;padding:1px 8px;border-radius:10px;border:1px solid currentColor;white-space:nowrap}
.chip.pass{color:var(--pass)}.chip.fail{color:var(--fail)}.chip.info{color:var(--muted)}
.chart{width:100%;max-width:680px;height:auto;display:block}.chart text{fill:var(--fg);font-size:12px}
.chart .lbl,.chart .ph{fill:var(--muted)}.chart .ph{font-size:10px}
.bar{fill:var(--s1)}.axis{stroke:var(--line)}.lane{fill:var(--lane)}
polyline{fill:none;stroke-width:2;stroke-linejoin:round}polyline.s1{stroke:var(--s1)}polyline.s2{stroke:var(--s2)}
polyline.s3{stroke:var(--s3)}.phase.busy{fill:var(--busy)}.phase.idle{fill:var(--idle)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(460px,1fr));gap:14px}
figure{margin:8px 0}figcaption{font-size:13px;color:var(--muted)}
.legend{font-size:13px;margin:6px 0}.key{display:inline-block;width:14px;height:4px;margin:0 4px 3px 10px}
.key.s1{background:var(--s1)}.key.s2{background:var(--s2)}.key.s3{background:var(--s3)}
.key.busy{background:var(--busy);height:10px}.key.idle{background:var(--idle);height:10px;border:1px solid var(--line)}
.facts th{width:180px}
"""


def build(root: Path = ROOT) -> str:
    pg = Page(Sources(root))
    sections = [section_verdicts(pg), section_policies(pg), section_timeline(pg), section_fairness(pg),
                section_slurm(pg), section_realvm(pg), section_costs(pg)]
    nav = "".join(f'<a href="#{a}">{t}</a>' for a, t in (
        ("verdicts", "Thresholds"), ("policies", "Policies"), ("timeline", "Timeline"), ("fairness", "Fairness"),
        ("slurm", "SLURM vs Kubernetes"), ("realvm", "Real VM"), ("runbook", "Runbook and cost")))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>GPU Cluster Scheduler: results</title><style>{CSS}</style></head>
<body>
<h1>GPU Cluster Scheduler: results</h1>
<p>Scheduling policies compared on a laptop Kubernetes cluster with <b>SIMULATED</b> GPUs and a
<b>SYNTHETIC</b> trace, a SLURM comparison on the same simulated GPUs, and one hand-built real GPU VM.
Repository: <a href="{REPO}">{code(REPO)}</a>.</p>
<p class="banner">Small-scale by design: one laptop, simulated GPUs, generated jobs, and one rented GPU for one
session. Nothing here describes a production cluster. Every number on this page is read from a committed file, named
beside it or in the page source ({code('data-src')}); the page is rebuilt with {code('make site')}.</p>
<nav>{nav}</nav>
{''.join(sections)}
</body></html>
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m gcs.site", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "check"):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, default=ROOT / "site")
    a = ap.parse_args(argv)
    page = build(ROOT)
    target = a.out / "index.html"
    if a.cmd == "check":
        if not target.is_file() or target.read_text() != page:
            print(f"{target} differs from a fresh build: run make site", file=sys.stderr)
            return 1
        print(f"{target} is up to date")
        return 0
    a.out.mkdir(parents=True, exist_ok=True)
    target.write_text(page)
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
