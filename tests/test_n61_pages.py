"""N6.1: the GitHub Pages workflow deploys the committed site/ folder and nothing else (owner's go, 2026-12-10)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "pages.yml"
ACTIONS = ["actions/checkout", "actions/configure-pages", "actions/upload-pages-artifact", "actions/deploy-pages"]


def load() -> dict:
    wf = yaml.safe_load(WORKFLOW.read_text())
    wf["on"] = wf.pop(True, wf.get("on"))  # YAML 1.1 reads the bare key `on` as true
    return wf


def pages_problems(wf: dict) -> list[str]:
    problems = []
    on = wf.get("on") or {}
    if set(on) != {"push", "workflow_dispatch"} or (on.get("push") or {}).get("branches") != ["main"]:
        problems.append(f"triggers must be push to main and workflow_dispatch: {on}")
    if wf.get("permissions") != {"contents": "read", "pages": "write", "id-token": "write"}:
        problems.append(f"permissions: {wf.get('permissions')}")
    if not (wf.get("concurrency") or {}).get("group"):
        problems.append("no concurrency group")
    jobs = wf.get("jobs") or {}
    if len(jobs) != 1:
        problems.append(f"one job expected, got {list(jobs)}")
    for name, job in jobs.items():
        env = job.get("environment") or {}
        if (env.get("name") if isinstance(env, dict) else env) != "github-pages":
            problems.append(f"{name}: environment must be github-pages")
        steps = job.get("steps") or []
        uses = [s.get("uses", "") for s in steps]
        if [u.split("@")[0] for u in uses] != ACTIONS:
            problems.append(f"{name}: steps must be exactly {ACTIONS}: {uses}")
        for u in uses:
            if not re.fullmatch(r"[\w./-]+@v\d+", u):
                problems.append(f"{name}: {u} is not pinned to a major version")
        if any("run" in s for s in steps):
            problems.append(f"{name}: a run step would build or change what is deployed")
        for s in steps:
            w = s.get("with") or {}
            if s.get("uses", "").startswith("actions/upload-pages-artifact"):
                if w != {"path": "site/"}:
                    problems.append(f"{name}: the artifact must be site/ only: {w}")
            elif w:
                problems.append(f"{name}: {s.get('uses')} takes no inputs here: {w}")
    return problems


def test_the_pages_workflow_deploys_site_and_nothing_else():
    assert pages_problems(load()) == []


def test_the_pages_check_refuses_a_wider_artifact_a_build_step_or_loose_permissions():
    good = load()
    import copy

    def broken(fn):
        wf = copy.deepcopy(good)
        fn(wf)
        return pages_problems(wf)

    job = next(iter(good["jobs"]))
    up = next(i for i, s in enumerate(good["jobs"][job]["steps"]) if "upload-pages-artifact" in s["uses"])
    assert broken(lambda wf: wf["jobs"][job]["steps"][up].update({"with": {"path": "."}}))
    assert broken(lambda wf: wf["jobs"][job]["steps"].insert(1, {"run": "make site"}))
    assert broken(lambda wf: wf.update({"permissions": {"contents": "write", "pages": "write", "id-token": "write"}}))
    assert broken(lambda wf: wf["jobs"][job]["steps"][0].update({"uses": "actions/checkout@main"}))
    assert broken(lambda wf: wf["jobs"][job].update({"environment": "production"}))
    assert broken(lambda wf: wf.update({"on": {"push": {"branches": ["main", "dev"]}, "workflow_dispatch": None}}))
    assert broken(lambda wf: wf.pop("concurrency"))


def test_the_deployed_folder_is_the_committed_site():
    page = ROOT / "site" / "index.html"
    assert page.exists() and sorted(p.name for p in (ROOT / "site").iterdir()) == ["index.html"]
