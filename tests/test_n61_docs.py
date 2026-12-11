"""N6.1: diagrams, README, walkthrough and portfolio.yml.

Numbers in the README's N6.1 sections and in portfolio.yml must each appear in a committed source (results/,
docs/compute-log.md, docs/lessons.md, docs/decisions.md, changelog.md, runbook/README.md); the checks below find
every number and look it up.
"""

from __future__ import annotations

import json
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml

from gcs import diagrams, site

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text()
SVG_NS = "{http://www.w3.org/2000/svg}"


# ---- diagrams ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(diagrams.BUILDERS))
def test_each_diagram_is_committed_valid_svg_and_a_fresh_build(name):
    path = ROOT / "docs" / "assets" / name
    svg, boxes = diagrams.BUILDERS[name]()
    assert path.read_text() == svg, f"{path} is stale: run make diagrams"
    root = ET.fromstring(svg)
    assert root.tag == f"{SVG_NS}svg" and root.find(f"{SVG_NS}title") is not None
    assert "href" not in svg and "<script" not in svg and "@import" not in svg  # self-contained
    for b in boxes:  # every line fits its box at the stated character width
        for line in [b.title, *b.lines]:
            assert len(line) * diagrams.CHAR_W + 2 * diagrams.PAD <= b.w, (name, b.id, line)


def test_the_diagrams_name_every_part_of_the_system():
    arch = (ROOT / "docs" / "assets" / "architecture.svg").read_text()
    # plain words, no module names or paths (tests/test_n61_page.py scans the visible text of every diagram)
    for part in ("Trace replayer", "Event collector", "Volcano", "Kueue", "SLURM", "Simulated GPU exporter",
                 "DCGM exporter", "Static dashboard", "simulated GPUs", "Landing check", "Real-VM results", "Report"):
        assert part in arch, part
    flow = (ROOT / "docs" / "assets" / "dataflow.svg").read_text()
    for part in ("Admission", "Placement", "Pending", "Evicted", "collector", "report step", "Prereg verdicts"):
        assert part in flow, part


def test_make_diagrams_target_rebuilds_them():
    mk = (ROOT / "Makefile").read_text()
    m = re.search(r"^diagrams:.*\n((?:\t.*\n)+)", mk, re.MULTILINE)
    assert m and "gcs.diagrams build" in m.group(1)
    assert diagrams.main(["check"]) == 0


# ---- number lookup -------------------------------------------------------------------------------------------------

SOURCES = ["docs/compute-log.md", "docs/lessons.md", "docs/decisions.md", "changelog.md", "runbook/README.md",
           "docs/prereg.md"]


def source_corpus() -> str:
    tracked = subprocess.run(["git", "ls-files", "results"], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout.splitlines()
    parts = [(ROOT / s).read_text() for s in SOURCES]
    for f in tracked:
        if f.endswith((".json", ".txt", ".log", ".md", "phases.jsonl")):
            parts.append((ROOT / f).read_text())
    return "\n".join(parts)


NUM = re.compile(r"(?<![\w.])\$?\d[\d,]*(?:\.\d+)?%?")
# Names and ids, not quantities: node ids, decisions, lessons, steps, versions, run ids, dates, percentiles.
IDENT = re.compile(r"\b(?:[NW]\d\.\d|D-\d+|L-\d+|p50|p95|r[012]|v?\d+\.\d+\.\d+(?:-[\w.]+)?|\d{4}-\d{2}-\d{2}\w*|"
                   r"\d{8}T\d{6}Z\w*|[\w-]*\d+[\w-]*-[\w-]+|[A-Za-z]+\d+[\w.]*|step \d\w?|steps? \d\w?)")


def numbers_in(text: str) -> list[str]:
    text = re.sub(r"`[^`]*`", " ", text)  # code spans are identifiers or commands
    text = re.sub(r"\]\([^)]*\)", "]", text)  # link targets
    text = IDENT.sub(" ", text)
    return [m.group(0) for m in NUM.finditer(text)]


# A number in the corpus: digits with an optional decimal part, or digits grouped in thousands with commas.
TOKEN = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")


def corpus_numbers(corpus: str) -> set[str]:
    """Every whole number in the corpus, commas dropped. A match is never part of a longer number."""
    return {canonical(m.group(0)) for m in TOKEN.finditer(corpus)}


def canonical(number: str) -> str:
    """Commas dropped, and trailing decimal zeros, so 2158.0 and 2158 are the same number."""
    n = number.replace(",", "")
    return n.rstrip("0").rstrip(".") if "." in n else n


def unsourced(numbers: list[str], corpus: str) -> list[str]:
    known = corpus_numbers(corpus)
    bad = []
    for n in numbers:
        bare = canonical(n.strip("$%"))
        if bare in {"0", "1", "2", "3", "4", "5", "6"}:  # small counts (sessions, sets, policies, repeats)
            continue
        if bare not in known:  # whole numbers only: 4.5 is not sourced by 4.54
            bad.append(n)
    return bad


# ---- README ----------------------------------------------------------------------------------------------------------

def readme_section(start: str, end: str = "\n## ") -> str:
    i = README.index(start)
    j = README.find(end, i + len(start))
    return README[i: j if j > 0 else len(README)]


def test_readme_leads_with_what_it_is_how_to_run_it_and_the_dashboard():
    head = README[:README.index("\n## ")]
    assert "SIMULATED" in head and "SYNTHETIC" in head
    assert "https://biplob819.github.io/gpu-cluster-scheduler/" in README and "site/index.html" in README
    for heading in ("## Results at a glance", "## Run it", "## The real-VM run (N5.1)", "## Limits",
                    "## What it cost", "## Architecture", "## Walkthrough"):
        assert heading in README, heading
    run = readme_section("## Run it")
    for cmd in ("make cluster", "make replay", "make report", "make site", "make test"):
        assert cmd in run, cmd
    assert "docs/assets/architecture.svg" in README and "docs/assets/dataflow.svg" in README


def test_readme_publishes_every_prereg_verdict_as_it_came_out():
    glance = readme_section("## Results at a glance")
    th = json.loads((ROOT / site.POLICY_FILE).read_text())["thresholds"]
    for key in ("utilisation", "gang", "inference"):
        assert f"**{th[key]['status']}**" in glance.split(key, 1)[1][:400], key
    assert f"+{th['utilisation']['gain_points']:.2f} points" in glance
    assert f"{th['gang']['fall_pct']:.2f}%" in glance
    assert "548.1 ms" in glance


def test_readme_cost_is_the_compute_log_sum():
    rows = [r for r in (ROOT / "docs" / "compute-log.md").read_text().splitlines() if r.startswith("| 2026")]
    costs = [float(r.split("|")[5]) for r in rows]
    paid = [c for c in costs if c > 0]
    assert sum(paid) == pytest.approx(3.91) and len(paid) == 3
    cost = readme_section("## What it cost")
    assert "$3.91" in cost and "$2.90" in cost and "$0.26" in cost and "$0.75" in cost


def test_readme_says_what_of_the_runbook_has_not_run_on_a_vm():
    vm = readme_section("## The real-VM run (N5.1)")
    norm = " ".join(vm.split())
    for text in ("step 1a", "kernel check", "has not run on a VM", "minors", "fresh runbook review"):
        assert text in norm, text
    assert "realvm-gcp-g2-standard-4-20261210T084152Z" in vm and "6.8.0-1077-gcp" in vm


def test_readme_new_sections_quote_only_numbers_from_committed_sources():
    corpus = source_corpus()
    new = README[:README.index("## Run the simulated cluster")]  # the N6.1 sections lead the README
    found = numbers_in(new)
    assert len(found) > 20
    assert unsourced(found, corpus) == []


def test_the_number_check_matches_whole_numbers_not_substrings():
    # Each of these is a substring of a published number (0.619..., 0.733..., 0.699209, 5509.7) but none is
    # published itself. (4.5 is not on the list: the changelog has "4.5 h" as a whole number of its own.)
    corpus = source_corpus()
    assert unsourced(numbers_in("waits fell 0.61% and 0.73%; utilisation 0.6992; wait 5509 s"), corpus) == [
        "0.61%", "0.73%", "0.6992", "5509"]
    assert unsourced(["4.54", "0.59%", "5,509.7", "$3.91"], corpus) == []
    # whole tokens: a number inside a longer one, or a JSON list without spaces, is read token by token
    assert unsourced(["48.1", "548.1", "1"], "x [548.1,548.1] 1,234 y") == ["48.1"]
    assert unsourced(["1234", "234"], "a 1,234 b") == ["234"]
    assert unsourced(["2158", "2.90", "2.9"], "p50 2158.0 cost 2.90") == []  # same value, trailing zeros


def test_the_number_check_catches_an_invented_number():
    corpus = source_corpus()
    assert unsourced(numbers_in("utilisation rose 12.34 points"), corpus) == ["12.34"]
    assert unsourced(numbers_in("utilisation rose +4.54 points (`D-22`)"), corpus) == []


# ---- walkthrough ---------------------------------------------------------------------------------------------------

def test_walkthrough_is_a_real_recording_or_a_documented_placeholder():
    doc = (ROOT / "docs" / "walkthrough.md").read_text()
    gif = ROOT / "docs" / "assets" / "walkthrough.gif"
    if gif.exists():
        assert gif.read_bytes()[:6] in (b"GIF87a", b"GIF89a")
        assert "recorded" in doc and "colima-gcs" in doc and "SIMULATED" in doc
        assert "docs/assets/walkthrough.gif" in README
    else:
        assert "placeholder" in doc.lower() and "not recorded" in doc.lower()


# ---- portfolio.yml ---------------------------------------------------------------------------------------------------

def portfolio() -> dict:
    return yaml.safe_load((ROOT / "portfolio.yml").read_text())


STORY = ["overview", "impact", "pain", "bet", "priorities", "evals", "improvements", "monitoring", "learnings", "next"]


def test_portfolio_has_the_site_shape_and_kind_case_study():
    p = portfolio()
    for k in ("slug", "title", "tagline", "kind", "status", "year", "links", "story"):
        assert p.get(k), k
    # owner's review of 2026-12-11: an "AI builds" card like the other builds. The site's schema asks nothing more
    # of case-study than of open-source (same required fields, same status list); the licence chip still shows.
    assert p["kind"] == "case-study" and p["status"] in ("live", "launching", "shipped", "building", "design")
    assert p["license"] == "Apache-2.0"
    assert len(p["tagline"]) < 200 and p["links"]["repo"] == "https://github.com/biplob819/gpu-cluster-scheduler"
    for k, v in p["links"].items():
        assert v.startswith("https://"), k
    st = p["story"]
    assert [k for k in st if k in STORY] == [k for k in STORY if k in st]  # the site's order
    assert all(k in st for k in STORY), [k for k in STORY if k not in st]
    assert st["pain"]["who"] and st["pain"]["problem"]
    assert {x["call"] for x in st["priorities"]} == {"built", "cut", "later"}
    for x in st["priorities"]:
        assert x["item"] and x["why"] and x.get("source"), x
    for e in st["evals"]:
        assert e["name"] and e["data"] and e["method"] and e["result"] and e["status"] in (
            "pass", "final", "provisional", "fail", "pending")
    assert {e["status"] for e in st["evals"]} >= {"pass", "fail"}  # both published
    for i in st["improvements"]:
        assert i["metric"] and i["before"] and i["after"] and i["change"]
    for m in st["monitoring"]:
        assert m["metric"] and m["how"] and m["kind"] in ("north-star", "adoption", "quality", "guardrail", "cost")
    for x in st["learnings"]:
        assert x["lesson"] and x["now"]
    for im in p.get("images", []):
        assert im["src"] and im["alt"] and (ROOT / im["src"]).exists(), im
    for pr in p.get("proof", []):
        assert pr["url"].startswith("https://"), pr


def test_portfolio_priority_sources_exist():
    decisions = (ROOT / "docs" / "decisions.md").read_text()
    for x in portfolio()["story"]["priorities"]:
        for ref in re.findall(r"\bD-\d+\b", x["source"]):
            assert f"## {ref}:" in decisions, ref
        for f in re.findall(r"[\w./ -]+\.md\b", x["source"]):
            assert (ROOT / f.strip()).exists(), f


def test_portfolio_quotes_only_numbers_from_committed_sources():
    corpus = source_corpus()
    text = (ROOT / "portfolio.yml").read_text()
    body = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(("#", "year:", "order:")))
    body = re.sub(r"https://\S+", " ", body)
    assert unsourced(numbers_in(body), corpus) == []


def test_portfolio_and_case_study_carry_no_hiring_or_job_context():
    for path in ("portfolio.yml", "docs/case-study.md", "docs/walkthrough.md", "README.md",
                 "GPU Cluster Scheduler PRD.md", "GPU Cluster Scheduler Tech Spec.md"):
        text = (ROOT / path).read_text().lower()
        for word in ("hiring manager", "recruiter", "job application", "interview", "employer",
                     "systems administration\""):  # the PRD's old goal-6 wording
            assert word not in text, (path, word)


def test_case_study_uses_the_sites_fixed_headings():
    cs = (ROOT / "docs" / "case-study.md").read_text()
    heads = re.findall(r"^## (.+)$", cs, re.MULTILINE)
    assert heads == ["What I built", "Decisions and trade-offs", "What failed", "Cost and how to reproduce"]
    assert unsourced(numbers_in(cs), source_corpus()) == []
