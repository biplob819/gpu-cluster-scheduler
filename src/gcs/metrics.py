"""Scheduling metrics from a run's events (formulas: specs/N2.1-replay/spec.md, "Metrics").

Input is the event log (events.jsonl rows: t_s, job_id, pod, event, node, gpus, detail), the trace's jobs and the
GPU capacity of each simulated node. Output is the per-job rows, the per-node allocation over time and the run
summary. Pure functions with no cluster access, so `python -m gcs.collect report` re-derives every committed number
from the events alone. Times are trace seconds. The GPUs are SIMULATED: "utilisation" is the allocated share.
"""

from __future__ import annotations

import itertools
import json
import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass, field

from gcs.traces import KINDS, TraceJob

POD_EVENTS = ("created", "pending", "scheduled", "started", "finished", "failed", "deleted", "preempted")
END_EVENTS = ("finished", "failed", "deleted")
REPEAT_LIMIT = 0.05
# Replay validity (owner, 2026-12-06; D-15): a run whose largest submit lag exceeds this many trace seconds did not
# replay its trace on time and is labelled replay_valid: false. 10x the worst lag of the clean N2.1 runs (0.302 s).
REPLAY_LAG_BOUND_S = 3.0
INFERENCE_NOTE = ("not modelled at N2.1: the inference latency model (ibench service time plus queueing) is "
                  "defined with the policies in N3.1 (D-9)")


class MetricsError(ValueError):
    """The events cannot be turned into metrics (unknown job, unknown event, unknown node)."""


@dataclass
class PodSpan:
    pod: str
    job_id: str
    gpus: int
    node: str | None = None
    created: float | None = None
    bound: float | None = None
    started: float | None = None
    ended: float | None = None
    end_event: str | None = None
    pending: list[tuple[float, str]] = field(default_factory=list)
    preempted: bool = False


@dataclass
class Derived:
    jobs: list[dict]
    nodes: list[dict]
    summary: dict


def percentile(values: Iterable[float], q: float) -> float | None:
    """Linear interpolation between closest ranks (numpy's default): h = (n-1)q."""
    xs = sorted(values)
    if not xs:
        return None
    h = (len(xs) - 1) * q
    lo, hi = math.floor(h), math.ceil(h)
    return xs[lo] + (h - lo) * (xs[hi] - xs[lo])


def jain(values: list[float]) -> float | None:
    """Jain's fairness index (sum x)^2 / (n * sum x^2): 1 when all equal, 1/n when one takes everything."""
    xs = list(values)
    sq = sum(x * x for x in xs)
    return (sum(xs) ** 2) / (len(xs) * sq) if xs and sq > 0 else None


def _missing(v: object) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def _r(x: float | None, nd: int = 3) -> float | None:
    return None if x is None else round(x, nd)


def spans(events: list[dict]) -> tuple[dict[str, float], dict[str, PodSpan]]:
    """Job submit times and one span per pod. Each pod event counts once: the first of its kind."""
    submits: dict[str, float] = {}
    pods: dict[str, PodSpan] = {}
    for e in sorted(events, key=lambda e: e["t_s"]):
        t, kind = e["t_s"], e["event"]
        if kind == "submit":
            submits.setdefault(e["job_id"], t)
            continue
        if kind not in POD_EVENTS:
            raise MetricsError(f"unknown event {kind!r}")
        s = pods.setdefault(e["pod"], PodSpan(e["pod"], e["job_id"], e["gpus"]))
        if kind == "created" and s.created is None:
            s.created = t
        elif kind == "pending":
            s.pending.append((t, e["detail"] or ""))
        elif kind == "scheduled" and s.bound is None:
            s.bound, s.node = t, e["node"]
        elif kind == "started" and s.started is None:
            s.started = t
        elif kind in END_EVENTS and s.ended is None:
            s.ended, s.end_event = t, kind
        elif kind == "preempted":
            s.preempted = True
    return submits, pods


def derive(events: list[dict], jobs: list[TraceJob], capacities: dict[str, int]) -> Derived:
    by_id = {j.job_id: j for j in jobs}
    unknown = sorted({e["job_id"] for e in events} - set(by_id))
    if unknown:
        raise MetricsError(f"events for jobs not in the trace: {unknown[:5]}")
    submits, pods = spans(events)
    t_last = max((e["t_s"] for e in events), default=0.0)
    for s in pods.values():                       # a pod that never ends is closed at the run's last event
        if s.node is not None and s.node not in capacities:
            raise MetricsError(f"pod {s.pod} bound to {s.node}, which has no simulated GPUs")
        if s.ended is None:
            s.ended = t_last
        if s.created is None:
            s.created = s.bound if s.bound is not None else s.ended
    t0 = min(submits.values(), default=0.0)
    t1 = max([s.ended for s in pods.values()] + [t0])
    makespan = t1 - t0
    total = sum(capacities.values())
    members: dict[str, list[PodSpan]] = {}
    for s in pods.values():
        members.setdefault(s.job_id, []).append(s)

    job_rows = [_job_row(j, submits.get(j.job_id), members.get(j.job_id, [])) for j in jobs]
    bound = [s for s in pods.values() if s.bound is not None]

    # piecewise-constant state between change points
    points = sorted({t0, t1} | {s.bound for s in bound} | {s.ended for s in pods.values()}
                    | {s.created for s in pods.values()})
    points = [p for p in points if t0 <= p <= t1]

    def alloc_at(t: float) -> dict[str, int]:
        a = dict.fromkeys(capacities, 0)
        for s in bound:
            if s.bound <= t < s.ended:
                a[s.node] += s.gpus
        return a

    frag_integral = blocked = 0.0
    for a_t, b_t in itertools.pairwise(points):
        a = alloc_at(a_t)
        free = {n: capacities[n] - a[n] for n in capacities}
        f_total, largest = sum(free.values()), max(free.values(), default=0)
        frag = 1 - largest / f_total if f_total > 0 else 0.0
        frag_integral += frag * (b_t - a_t)
        waiting = [s for s in pods.values()
                   if s.created <= a_t < (s.bound if s.bound is not None else s.ended)]
        if any(largest < s.gpus <= f_total for s in waiting):
            blocked += b_t - a_t

    change = sorted({t0, t1} | {s.bound for s in bound} | {s.ended for s in bound})
    node_rows = [{"t_s": _r(t), "node": n, "gpus_total": capacities[n], "gpus_allocated": a[n]}
                 for t in change if t0 <= t <= t1 for a in [alloc_at(t)] for n in sorted(capacities)]

    def held(s: PodSpan) -> float:
        return s.gpus * max(0.0, min(s.ended, t1) - max(s.bound, t0))

    gpu_s = sum(held(s) for s in bound)
    by_team: dict[str, float] = {}
    for s in bound:
        team = by_id[s.job_id].team
        by_team[team] = by_team.get(team, 0.0) + held(s)

    done = [r for r in job_rows if r["completed"]]
    summary: dict = {
        "gpus_total": total, "n_jobs": len(jobs), "n_completed": len(done), "n_pods": len(pods),
        "utilisation": _r(gpu_s / (total * makespan), 6) if makespan > 0 and total else 0.0,
        "idle_gpu_h": _r((total * makespan - gpu_s) / 3600, 6),
        "makespan_s": _r(makespan),
    }
    for metric in ("wait", "jct"):
        for q, name in ((0.5, "p50"), (0.95, "p95")):
            summary[f"{metric}_{name}_s"] = _r(percentile([r[f"{metric}_s"] for r in done], q))
            for kind in KINDS:
                summary[f"{metric}_{name}_s_{kind}"] = _r(
                    percentile([r[f"{metric}_s"] for r in done if r["kind"] == kind], q))
    team_x: dict[str, list[float]] = {}
    for r in done:
        team_x.setdefault(r["team"], []).append(r["duration_s"] / r["jct_s"] if r["jct_s"] else 1.0)
    summary.update({
        "fairness_jain_team": _r(jain([sum(v) / len(v) for _, v in sorted(team_x.items())]), 6),
        "fragmentation_mean": _r(frag_integral / makespan, 6) if makespan > 0 else 0.0,
        "frag_blocked_s": _r(blocked),
        "partial_gang_gpu_h": _r(sum(r["partial_gang_gpu_s"] for r in job_rows) / 3600, 6),
        "partial_gang_jobs": sum(_partial_gang(members.get(j.job_id, [])) for j in jobs if j.gang_size > 1),
        "start_overhead_p50_s": _r(percentile([s.started - s.bound for s in bound if s.started is not None], 0.5)),
        "submit_lag_max_s": (lag := _r(max((submits[j] - by_id[j].submit_s for j in submits), default=0.0))),
        "replay_valid": lag <= REPLAY_LAG_BOUND_S,
        "preemptions": sum(s.preempted for s in pods.values()),
        "gpu_h_by_team": json.dumps({k: round(v / 3600, 6) for k, v in sorted(by_team.items())}, sort_keys=True),
        "inference_p95_ms": None,
        "inference_p95_note": INFERENCE_NOTE,
    })
    return Derived(job_rows, node_rows, summary)


def _partial_gang(ms: list[PodSpan]) -> bool:
    """A member was bound before another member that had to wait (had a pending event)."""
    return any(p is not q and q.pending and p.bound is not None and (q.bound is None or p.bound < q.bound)
               for q in ms for p in ms)


def _job_row(j: TraceJob, submit: float | None, ms: list[PodSpan]) -> dict:
    full = len(ms) == j.gang_size
    binds = [s.bound for s in ms if s.bound is not None]
    starts = [s.started for s in ms if s.started is not None]
    all_bound = full and len(binds) == j.gang_size
    completed = full and all(s.end_event == "finished" for s in ms)
    bind_s = max(binds) if all_bound else None
    end_s = max(s.ended for s in ms) if completed else None
    cutoff = bind_s if bind_s is not None else math.inf
    partial = sum(s.gpus * max(0.0, min(cutoff, s.ended) - s.bound) for s in ms if s.bound is not None) \
        if j.gang_size > 1 else 0.0
    reasons = list(dict.fromkeys(msg for s in ms for _, msg in s.pending))
    nodes = sorted({s.node for s in ms if s.node})
    return {
        "job_id": j.job_id, "kind": j.kind, "team": j.team, "queue": j.queue, "priority": j.priority,
        "gpus_per_pod": j.gpus_per_pod, "gang_size": j.gang_size, "gpus_req": j.gpus_req,
        "duration_s": j.duration_s, "submit_s": _r(submit), "admit_s": None,
        "first_bind_s": _r(min(binds)) if binds else None, "bind_s": _r(bind_s),
        "first_start_s": _r(min(starts)) if starts else None,
        "start_s": _r(max(starts)) if full and len(starts) == j.gang_size else None,
        "end_s": _r(end_s),
        "wait_s": _r(bind_s - submit) if bind_s is not None and submit is not None else None,
        "jct_s": _r(end_s - submit) if end_s is not None and submit is not None else None,
        "partial_gang_gpu_s": _r(partial), "preempted": sum(s.preempted for s in ms),
        "nodes": ",".join(nodes) or None, "pending_reasons": " | ".join(reasons) or None,
        "completed": completed,
    }


def repeatability(summaries: list[dict], keys: list[str], limit: float = REPEAT_LIMIT) -> dict:
    """Prereg rule: (max - min) / median <= limit for each metric across the repeats."""
    out = {}
    for k in keys:
        vals = [s.get(k) for s in summaries]
        if not vals or any(_missing(v) for v in vals):
            vals = [None if _missing(v) else v for v in vals]
            out[k] = {"values": vals, "median": None, "spread": None, "within_5pct": None,
                      "note": "a repeat is missing this metric"}
            continue
        med = statistics.median(vals)
        spread = (max(vals) - min(vals)) / med if med else None
        out[k] = {"values": vals, "median": med, "spread": spread,
                  "within_5pct": None if spread is None else spread <= limit,
                  "note": None if spread is not None else "median is 0"}
    return out
