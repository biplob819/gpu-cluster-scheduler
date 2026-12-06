"""SLURM vs Kubernetes on the same subset trace (N4.1, D-14). Built by `make report` from the committed runs.

For each subset trace (a trace whose params name a `parent`) that has a complete SLURM set and a complete
default kube-scheduler set (3 repeats each), the comparison holds every metric's per-repeat values and median on
each side and the difference of the medians. The parent trace's default baseline, restricted to the subset's
jobs, is added as labelled context: its job-level numbers only, because those jobs queued behind the parent's
inference jobs while its cluster-wide numbers (utilisation, fragmentation, makespan) no longer include that load.

docs/prereg.md sets no SLURM threshold, so the comparison is descriptive: it reports, it does not judge.
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path

from gcs import metrics, traces

KEYS = ["wait_p50_s", "wait_p95_s", "wait_p50_s_train", "wait_p95_s_train", "wait_p50_s_exp", "wait_p95_s_exp",
        "jct_p50_s", "jct_p95_s", "jct_p95_s_train", "utilisation", "idle_gpu_h", "fragmentation_mean",
        "frag_blocked_s", "makespan_s", "fairness_jain_team", "partial_gang_gpu_h", "partial_gang_jobs",
        "start_overhead_p50_s", "submit_lag_max_s"]
JOB_LEVEL = [f"{m}_{q}_s{k}" for m in ("wait", "jct") for q in ("p50", "p95") for k in ("", "_train", "_exp")] \
    + ["fairness_jain_team"]
VERDICT = ("descriptive: docs/prereg.md sets no SLURM threshold, so differences are reported, not judged as a "
           "pass or fail")
RESTRICTED_NOTE = ("not comparable, context only: the N2.1 default-scheduler baseline ran the full trace, so these "
                   "same train and exp jobs also queued behind 11 inference jobs on the same 16 SIMULATED GPUs. "
                   "Only job-level metrics are shown; cluster-wide ones would drop the inference load they ran under.")
PAIRING = ("one comparison per pair of sets: the n-th complete SLURM set (repeats 0, 1, 2) against the n-th complete "
           "kube set, in run order. Sets are never pooled and none is chosen over another; each keeps its own prereg "
           "5% verdict and its per-run replay_valid labels (owner, 2026-12-06; D-15).")
SLURM_POLICY = "slurm-backfill"
KUBE_POLICY = "default"


def _median(vals: list) -> float | None:
    return None if not vals or any(v is None for v in vals) else statistics.median(vals)


def rows(slurm: dict[str, list], kube: dict[str, list]) -> dict:
    """Per metric: both sides' per-repeat values and medians, the difference slurm - kube and its percentage of
    the kube median (null when the kube median is 0 or a value is missing)."""
    out = {}
    for k, vals in slurm.items():
        a, b = _median(vals), _median(kube[k])
        diff = None if a is None or b is None else round(a - b, 6)
        pct = None if diff is None or not b else round(100 * diff / b, 2)
        out[k] = {"slurm": {"per_repeat": vals, "median": a}, "kube": {"per_repeat": kube[k], "median": b},
                  "diff": diff, "diff_pct": pct}
    return out


def restricted_summary(events: list[dict], jobs: list[traces.TraceJob], capacities: dict[str, int]) -> dict:
    """Job-level metrics of `jobs` from a run that also ran other jobs (their events are dropped)."""
    ids = {j.job_id for j in jobs}
    plain = [{k: e[k] for k in ("t_s", "t_real_s", "job_id", "pod", "event", "node", "gpus", "detail")}
             for e in events if e["job_id"] in ids]
    s = metrics.derive(plain, list(jobs), capacities).summary
    return {k: s[k] for k in JOB_LEVEL}


def complete_sets(runs: list[dict], pred) -> list[list[dict]]:
    """Every set of repeats 0, 1, 2 whose runs match `pred`, oldest first."""
    sets: dict[str, list[dict]] = {}
    for r in runs:
        if pred(r["run"]):
            sets.setdefault(r["run"]["set_id"], []).append(r)
    done = sorted(sid for sid, rs in sets.items() if sorted(x["run"]["repeat"] for x in rs) == [0, 1, 2])
    return [sorted(sets[sid], key=lambda r: r["run"]["repeat"]) for sid in done]


def _latest_complete(runs: list[dict], pred) -> list[dict] | None:
    done = complete_sets(runs, pred)
    return done[-1] if done else None


def finish_lag(run: dict, jobs: dict[str, traces.TraceJob]) -> dict:
    """Per pod: finished - started - duration (trace s), the time GPUs stay held after the work ends (kubelet
    status lag on kind, COMPLETING and polling on SLURM). p50, p95 and max over the run's pods."""
    first: dict[tuple[str, str], float] = {}
    owner: dict[str, str] = {}
    for e in run["events"]:
        if e["pod"]:
            first.setdefault((e["pod"], e["event"]), e["t_s"])
            owner[e["pod"]] = e["job_id"]
    lags = sorted(first[(p, "finished")] - t - jobs[owner[p]].duration_s
                  for (p, ev), t in first.items() if ev == "started" and (p, "finished") in first)
    if not lags:
        return {"p50": None, "p95": None, "max": None}
    return {"p50": round(metrics.percentile(lags, 0.5), 3), "p95": round(metrics.percentile(lags, 0.95), 3),
            "max": round(lags[-1], 3)}


def _side(rs: list[dict], keys: list[str], jobs: dict[str, traces.TraceJob]) -> tuple[dict, dict]:
    from gcs import collect

    per = {k: [r["summary"].get(k) for r in rs] for k in keys}
    summary = collect.set_summary(rs)
    first = rs[0]["run"]
    meta = {"scheduler": collect.scheduler_of(first), "policy": first["policy"], "set_id": first["set_id"],
            "speedup": first["speedup"], "runs": [r["run"]["run_id"] for r in rs], "gpu_mix": first["gpu_mix"],
            "repeatability": summary["verdict"], "git_sha": first["git_sha"],
            "replay_valid": summary["replay_valid"], "host_loadavg": [r["run"].get("host_loadavg") for r in rs],
            "finish_lag_s": [finish_lag(r, jobs) for r in rs]}
    return per, meta


def build_all(runs: list[dict], traces_dir: Path) -> list[tuple[str, dict]]:
    from gcs import collect

    out = []
    for trace_id in sorted({r["run"]["trace_id"] for r in runs}):
        tdir = Path(traces_dir) / trace_id
        if not (tdir / "trace.json").is_file():
            continue
        trace = traces.read_trace(tdir)
        params = json.loads(trace.meta["params"])
        if "parent" not in params:
            continue
        preds = {"slurm": lambda r, t=trace_id: r["trace_id"] == t and collect.scheduler_of(r) == "slurm"
                 and r["policy"] == SLURM_POLICY,
                 "kube": lambda r, t=trace_id: r["trace_id"] == t and collect.scheduler_of(r) == "kubernetes"
                 and r["policy"] == KUBE_POLICY}
        all_sets = {side: complete_sets(runs, pred) for side, pred in preds.items()}
        jobs = {j.job_id: j for j in trace.jobs}
        parent = _latest_complete(runs, lambda r, p=params["parent"]: r["trace_id"] == p
                                  and collect.scheduler_of(r) == "kubernetes" and r["policy"] == KUBE_POLICY)
        for n, (sl, ku) in enumerate(zip(all_sets["slurm"], all_sets["kube"], strict=False), start=1):
            out.append((f"slurm-vs-kube-{trace_id}-set{n}", _pair(n, sl, ku, trace, params, jobs, parent)))
    return out


def _pair(n: int, sl: list[dict], ku: list[dict], trace: traces.Trace, params: dict,
          jobs: dict[str, traces.TraceJob], parent: list[dict] | None) -> dict:
    from gcs import collect

    s_per, s_meta = _side(sl, KEYS, jobs)
    k_per, k_meta = _side(ku, KEYS, jobs)
    comp = {
        "pair": n,
        "trace_id": trace.meta["trace_id"], "parent_trace_id": params["parent"], "subset_kinds": params["kinds"],
        "n_jobs": len(trace.jobs), "verdict": VERDICT,
        "sets": {"slurm": s_meta, "kube": k_meta},
        "repeatability": {"slurm": s_meta["repeatability"], "kube": k_meta["repeatability"]},
        "rows": rows(s_per, k_per),
        "how": "median of 3 repeats on each side; diff = slurm - kube; diff_pct = diff / kube median x 100",
        "pairing": PAIRING,
    }
    if parent:
        per = [restricted_summary(r["events"], list(trace.jobs), collect.parse_gpu_mix(r["run"]["gpu_mix"]))
               for r in parent]
        comp["context_restricted_baseline"] = {
            "runs": [r["run"]["run_id"] for r in parent], "note": RESTRICTED_NOTE,
            "rows": {k: {"per_repeat": [p[k] for p in per], "median": _median([p[k] for p in per])}
                     for k in JOB_LEVEL}}
    comp["simulated"] = all(r["run"]["simulated"] for r in sl + ku)
    comp["synthetic"] = any(r["run"]["synthetic"] for r in sl + ku)
    comp["note"] = ("SIMULATED GPUs on both sides (kind node-status patch; SLURM gres placeholders); "
                    "SYNTHETIC trace" if comp["synthetic"] else "SIMULATED GPUs on both sides")
    return comp
