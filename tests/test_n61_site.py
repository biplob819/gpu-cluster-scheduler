"""N6.1: the static dashboard (site/index.html) shows only numbers read from committed files.

The checker here resolves every traced element on its own (its own JSON pointer, its own compute-log parser), so a
bug in gcs.site's resolver cannot agree with itself. Any digit in the visible text outside a traced element or an
identifier (<code>, or an SVG label with class "id") fails.
"""

from __future__ import annotations

import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from gcs import site

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "site" / "index.html"
VOID = {"meta", "br", "hr", "img", "input", "link"}


def git_tracked(root: Path) -> set[str]:
    return set(subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True,
                              check=True).stdout.splitlines())


def cost_table(text: str) -> dict:
    rows = [r for r in text.splitlines() if r.startswith("| ")]
    head = [c.strip() for c in rows[0].strip("| \n").split(" | ")]
    out = []
    for r in rows[1:]:
        cells = [c.strip() for c in r.strip().strip("|").split("|")]
        if set("".join(cells)) <= set("- "):
            continue  # the separator row
        out.append(dict(zip(head, cells, strict=True)))
    return {"rows": out}


def read_source(root: Path, src: str):
    p = root / src
    if src == "docs/compute-log.md":
        return cost_table(p.read_text())
    if src.endswith(".json"):
        return json.loads(p.read_text())
    if src.endswith((".jsonl", ".log")):
        return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    if src.endswith(".txt"):
        return {"lines": p.read_text().splitlines()}
    raise AssertionError(f"unknown source kind {src}")


NONE = object()


def walk(node, parts):
    if not parts:
        return node
    k, rest = parts[0], parts[1:]
    if k == "*":
        vals = node if isinstance(node, list) else list(node.values())
        return [v for v in (walk(x, rest) for x in vals) if v is not NONE]
    if isinstance(node, list):
        i = int(k)
        return walk(node[i], rest) if -len(node) <= i < len(node) else NONE
    return walk(node[k], rest) if isinstance(node, dict) and k in node else NONE


def expected_text(doc, attrs: dict) -> str:
    v = walk(doc, [p.replace("~1", "/").replace("~0", "~") for p in attrs["data-ptr"][1:].split("/")])
    if v is NONE:
        return None
    agg = attrs.get("data-agg")
    if agg == "count":
        v = len(v)
    elif agg:
        v = {"sum": sum, "max": max, "min": min}[agg](float(x) for x in v)
    fmt = attrs["data-fmt"]
    if fmt == "s":
        return str(v)
    assert not isinstance(v, bool) and v is not None, attrs
    x = float(v) * float(attrs.get("data-scale", 1))
    if fmt.endswith("d"):
        assert x == int(x), attrs
        return format(int(x), fmt)
    return format(x, fmt)


class Reader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict]] = []
        self.traced: list[tuple[dict, list[str]]] = []
        self.loose: list[str] = []
        self.elements: list[tuple[str, dict]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.elements.append((tag, a))
        if tag in VOID:
            return
        self.stack.append((tag, a))
        if "data-src" in a and "data-fmt" in a:
            self.traced.append((a, []))

    def handle_startendtag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        while self.stack:
            t, _ = self.stack.pop()
            if t == tag:
                break

    def handle_data(self, data):
        tags = [t for t, _ in self.stack]
        if "style" in tags:
            return
        for t, a in reversed(self.stack):
            if "data-src" in a and "data-fmt" in a:
                for ta, texts in reversed(self.traced):
                    if ta is a:
                        texts.append(data)
                        return
            if t == "code" or "id" in a.get("class", "").split():
                return
        if re.search(r"\d", data):
            self.loose.append(data.strip())


def page_problems(text: str, root: Path, tracked: set[str]) -> list[str]:
    r = Reader()
    r.feed(text)
    problems = [f"untraced number in text: {t[:80]!r}" for t in r.loose]
    docs: dict[str, object] = {}
    for attrs, texts in r.traced:
        src = attrs["data-src"]
        if not (src.startswith("results/") or src == "docs/compute-log.md"):
            problems.append(f"source outside results/: {src}")
            continue
        if src not in tracked:
            problems.append(f"source not committed: {src}")
            continue
        if src not in docs:
            docs[src] = read_source(root, src)
        want = expected_text(docs[src], attrs)
        got = "".join(texts)
        if want is None:
            problems.append(f"{src} has nothing at {attrs['data-ptr']}")
        elif got != want:
            problems.append(f"{src} {attrs['data-ptr']}: page shows {got!r}, the file gives {want!r}")
    return problems


def parse(text: str) -> Reader:
    r = Reader()
    r.feed(text)
    return r


# ---- the committed page --------------------------------------------------------------------------------------------

def test_every_number_on_the_page_is_traced_to_a_committed_result():
    text = PAGE.read_text()
    assert page_problems(text, ROOT, git_tracked(ROOT)) == []
    r = parse(text)
    assert len(r.traced) >= 250, len(r.traced)  # the page is mostly numbers; a near-empty page is not a pass
    srcs = {a["data-src"] for a, _ in r.traced}
    assert site.POLICY_FILE in srcs and "docs/compute-log.md" in srcs and all(
        f in srcs for f in site.SLURM_FILES.values())
    assert any(s.startswith(site.REALVM) for s in srcs)


def test_the_checker_fails_an_untraced_digit_a_wrong_value_and_an_uncommitted_source():
    tracked = git_tracked(ROOT)
    good = (f'<p>Gain <span class="n" data-src="{site.POLICY_FILE}" data-ptr="/thresholds/utilisation/gain_points" '
            f'data-fmt=".2f">4.54</span> points, <code>N3.1</code>.</p>')
    assert page_problems(good, ROOT, tracked) == []
    assert page_problems(good.replace("> points,", "> points of 16,"), ROOT, tracked) != []
    assert page_problems(good.replace("gain_points", "gain_pts"), ROOT, tracked) != []
    assert page_problems(good.replace(">4.54<", ">4.55<"), ROOT, tracked) != []
    assert page_problems(good.replace(site.POLICY_FILE, "results/nope.json"), ROOT, tracked) != []
    assert page_problems(good.replace(site.POLICY_FILE, "README.md"), ROOT, tracked) != []
    svg = '<svg><text class="lbl">gcs-worker2</text></svg>'
    assert page_problems(svg, ROOT, tracked) != []
    assert page_problems(svg.replace('"lbl"', '"lbl id"'), ROOT, tracked) == []


def test_the_committed_page_is_a_fresh_build():
    assert site.build(ROOT) == PAGE.read_text(), "site/index.html is stale: run make site"


def test_the_page_makes_no_external_request():
    text = PAGE.read_text()
    r = parse(text)
    assert not any(t in ("script", "link", "img", "iframe", "object", "embed") for t, _ in r.elements)
    for tag, a in r.elements:
        for k, v in a.items():
            if k in ("src", "srcset", "data", "action", "poster") or (k == "href" and tag != "a"):
                raise AssertionError(f"{tag} {k}={v}")
    assert "url(" not in text and "@import" not in text
    links = [a["href"] for t, a in r.elements if t == "a"]
    assert all(h.startswith("#") or h == site.REPO for h in links), links


def test_the_page_says_simulated_synthetic_and_real_where_the_data_are():
    text = PAGE.read_text()
    for word in ("SIMULATED", "SYNTHETIC", "REAL hardware running SYNTHETIC load"):
        assert word in text, word
    for sec in ("verdicts", "policies", "timeline", "fairness", "slurm", "realvm", "runbook"):
        assert f'<section id="{sec}">' in text, sec


def test_every_prereg_threshold_is_shown_with_its_published_status():
    r = parse(PAGE.read_text())
    verdicts = json.loads((ROOT / site.POLICY_FILE).read_text())["thresholds"]
    shown = {a["data-ptr"]: "".join(t) for a, t in r.traced if a["data-src"] == site.POLICY_FILE}
    for key, th in verdicts.items():
        assert shown[f"/thresholds/{key}/status"] == th["status"]
        assert shown[f"/thresholds/{key}/verdict"] == th["verdict"]
        assert shown[f"/thresholds/{key}/prereg"] == th["prereg"]
    assert sorted(th["status"] for th in verdicts.values()) == ["fail", "fail", "pass"]


def test_the_paid_total_is_the_compute_log_sum():
    r = parse(PAGE.read_text())
    total = [t for a, t in r.traced if a["data-src"] == "docs/compute-log.md" and a.get("data-agg") == "sum"]
    log = cost_table((ROOT / "docs" / "compute-log.md").read_text())["rows"]
    assert ["".join(total[0])] == [f"{sum(float(x['Cost (USD)']) for x in log):.2f}"] == ["3.91"]


# ---- charts --------------------------------------------------------------------------------------------------------

def charts(kind: str) -> list[tuple[dict, list[tuple[str, dict]]]]:
    """Each <svg data-chart=kind> with the elements inside it."""
    r = parse(PAGE.read_text())
    out, cur = [], None
    for tag, a in r.elements:
        if tag == "svg":
            cur = (a, []) if a.get("data-chart") == kind else None
            if cur:
                out.append(cur)
        elif cur is not None:
            cur[1].append((tag, a))
    return out


def points(s: str) -> list[tuple[float, float]]:
    return [(float(x), float(y)) for x, y in (p.split(",") for p in s.split())]


def test_utilisation_bars_are_the_committed_medians_on_a_zero_to_one_scale():
    (svg, inner), = charts("bars")
    doc = json.loads((ROOT / svg["data-src"]).read_text())
    bars = [a for t, a in inner if t == "rect" and "data-ptr" in a]
    assert len(bars) == len(site.POLICIES)
    for b in bars:
        v = walk(doc, b["data-ptr"][1:].split("/"))
        assert float(b["width"]) == pytest.approx(v * float(svg["data-w"]), abs=0.01), b
        assert float(b["x"]) == float(svg["data-x0"])


def test_each_placement_timeline_is_its_runs_nodes_table():
    found = charts("alloc")
    assert len(found) == len(site.POLICIES)
    tracked = git_tracked(ROOT)
    policies = json.loads((ROOT / site.POLICY_FILE).read_text())["policies"]
    want_srcs = {f"results/raw/{p}-{site.TRACE}-{policies[p]['set_id']}-r0/nodes.jsonl" for p in site.POLICIES}
    assert {s["data-src"] for s, _ in found} == want_srcs
    for svg, inner in found:
        assert svg["data-src"] in tracked
        rows = read_source(ROOT, svg["data-src"])
        tmax = rows[-1]["t_s"]
        assert float(svg["data-tmax"]) == tmax
        x0, w = float(svg["data-x0"]), float(svg["data-w"])
        lines = [a for t, a in inner if t == "polyline"]
        assert sorted(a["data-node"] for a in lines) == sorted({r["node"] for r in rows})
        for a in lines:
            mine = [r for r in rows if r["node"] == a["data-node"]]
            pts = points(a["points"])
            assert len(pts) == 2 * len(mine) - 1, a["data-node"]
            ybase, h = float(a["data-ybase"]), float(a["data-h"])
            for r, (x, y) in zip(mine, pts[::2], strict=True):  # every other point is a row; the rest hold the step
                assert x == pytest.approx(x0 + r["t_s"] / tmax * w, abs=0.01)
                assert y == pytest.approx(ybase - r["gpus_allocated"] / r["gpus_total"] * h, abs=0.01)
            for (xa, ya), (xb, yb) in zip(pts[1::2], pts[0::2], strict=False):
                assert ya == yb  # the hold point keeps the previous row's level


def test_each_dcgm_chart_is_every_scrape_of_its_metric():
    found = charts("dcgm")
    assert {s["data-metric"] for s, _ in found} == {m for m, _, _ in site.DCGM_CHARTS}
    for svg, inner in found:
        rows = [r for r in read_source(ROOT, svg["data-src"]) if r["ok"] and svg["data-metric"] in r["values"]]
        assert len(rows) == 1344  # every scrape of the run was ok (comparison.json: 1344 of 1344)
        (line,) = [a for t, a in inner if t == "polyline"]
        pts = points(line["points"])
        assert len(pts) == len(rows)
        t0, t1, vmax = float(svg["data-t0"]), float(svg["data-t1"]), float(svg["data-vmax"])
        x0, w, ybase, h = (float(svg[k]) for k in ("data-x0", "data-w", "data-ybase", "data-h"))
        for r, (x, y) in zip(rows, pts, strict=True):
            assert x == pytest.approx(x0 + (r["wall_s"] - t0) / (t1 - t0) * w, abs=0.01)
            assert y == pytest.approx(ybase - r["values"][svg["data-metric"]] / vmax * h, abs=0.01)
        assert min(y for _, y in pts) >= ybase - h - 0.01  # nothing drawn above the domain
        phases = [a["data-phase"] for t, a in inner if t == "rect" and "data-phase" in a]
        assert phases == [p["phase"] for p in read_source(ROOT, f"{site.REALVM}/phases.jsonl")]


# ---- the builder ---------------------------------------------------------------------------------------------------

def test_the_builder_refuses_sources_outside_results_or_not_committed(monkeypatch):
    s = site.Sources(ROOT)
    with pytest.raises(site.SiteError, match="results/"):
        s.doc("README.md")
    s.tracked = s.tracked - {site.POLICY_FILE}
    with pytest.raises(site.SiteError, match="not committed"):
        s.doc(site.POLICY_FILE)


def test_the_builder_resolver_matches_the_checker_on_aggregates_and_lines():
    s = site.Sources(ROOT)
    log = f"{site.REALVM}/dcgm.jsonl"
    key = 'DCGM_FI_DEV_BOARD_POWER_WATTS{gpu="0"}'
    got = site.shown(s.get(log, f"/*/values/{key}"), ".1f", agg="max")
    assert got == expected_text(read_source(ROOT, log), {"data-ptr": f"/*/values/{key}", "data-fmt": ".1f",
                                                         "data-agg": "max"})
    assert site.shown(s.get(f"{site.REALVM}/train.log", "/-1/steps"), ",d") == "8,361"
    with pytest.raises(site.SiteError):
        site.shown(2.5, "d")
    with pytest.raises(site.SiteError):
        s.get(site.POLICY_FILE, "/policies/nope")


def test_make_site_builds_and_checks_the_page():
    mk = (ROOT / "Makefile").read_text()
    m = re.search(r"^site:.*\n((?:\t.*\n)+)", mk, re.MULTILINE)
    assert m and "gcs.site build" in m.group(1)
    assert site.main(["check"]) == 0
