"""Inference latency model (D-19; approved by the engineering manager 2026-12-06; spec: specs/N3.1-policies/spec.md,
"Inference latency model").

An inference job (`kind == "infer"`) is a request burst: its requests arrive from the replayer's submit stamp, one per
trace second, for `duration_s` trace seconds, whether or not the service is running. The service is up while
`gang_size` of its pods have started and not ended (finished, failed, deleted or preempted). A request costs
`service_ms` while the service is up; otherwise it waits for the next up time u: (u - a) * 1000 + service_ms. A
request with no later up time is unserved and ranks above every served request.

The service times are the trace's SYNTHETIC `service_ms` (D-18); the measured run will use inference-bench's.
`APPROVED` is the switch D-19 set: with it False, summaries carry no inference latency (as before the approval).
"""

from __future__ import annotations

import math

from gcs.traces import TraceJob

APPROVED = True   # D-19 approved by the engineering manager, 2026-12-06
MODEL = "D-19 v1, synthetic service_ms"
NOTE = ("modelled (D-19, approved 2026-12-06): requests arrive from submit, one per trace second; latency = wait until the service is up + "
        "the trace's SYNTHETIC service_ms (D-18)")
NO_INFER_NOTE = "no inference jobs in this trace, so no inference latency (D-19)"
REQUEST_EVERY_S = 1.0
UP_ENDS = ("finished", "failed", "deleted", "preempted")
FIELDS = ("inference_p50_ms", "inference_p95_ms", "inference_p99_ms", "inference_down_frac",
          "inference_down_frac_before_bind", "inference_down_frac_bind_to_start", "inference_unserved",
          "inference_worst_job_p95_ms", "inference_model")


def up_intervals(events: list[dict], job: TraceJob, begin: str = "started") -> list[tuple[float, float]]:
    """Times when at least gang_size of the job's pods are running (started, not yet ended). With
    begin="scheduled": times when at least gang_size are bound (the split of down time, D-19)."""
    start: dict[str, float] = {}
    end: dict[str, float] = {}
    for e in sorted(events, key=lambda e: e["t_s"]):
        if e["job_id"] != job.job_id or e["pod"] is None:
            continue
        if e["event"] == begin:
            start.setdefault(e["pod"], e["t_s"])
        elif e["event"] in UP_ENDS:
            end.setdefault(e["pod"], e["t_s"])
    edges = sorted([(t, 1) for t in start.values()]
                   + [(end.get(p, math.inf), -1) for p in start], key=lambda x: (x[0], x[1]))
    out, n, since = [], 0, None
    for t, d in edges:
        n += d
        if n >= job.gang_size and since is None:
            since = t
        elif n < job.gang_size and since is not None:
            if t > since:
                out.append((since, t))
            since = None
    return out


def _latency(a: float, ups: list[tuple[float, float]], service_ms: float) -> float | None:
    for lo, hi in ups:
        if lo <= a < hi:
            return service_ms
        if lo > a:
            return (lo - a) * 1000 + service_ms
    return None


def _submits(events: list[dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    for e in sorted(events, key=lambda e: e["t_s"]):
        if e["event"] == "submit":
            out.setdefault(e["job_id"], e["t_s"])
    return out


def request_latencies(events: list[dict], jobs: list[TraceJob]) -> dict[str, list[float | None]]:
    """Per inference job, the latency (ms) of each request in arrival order; None = unserved."""
    submits = _submits(events)
    out = {}
    for j in jobs:
        if j.kind != "infer" or j.job_id not in submits:
            continue
        ups = up_intervals(events, j)
        s = submits[j.job_id]
        n = math.ceil(j.duration_s / REQUEST_EVERY_S)
        out[j.job_id] = [_latency(s + k * REQUEST_EVERY_S, ups, j.service_ms) for k in range(n)]
    return out


def down_split(events: list[dict], jobs: list[TraceJob]) -> tuple[int, int, int]:
    """(requests, arrived down before bind, arrived down from bind to start), pooled over the inference jobs. Down
    before bind: fewer than gang_size pods bound; from bind to start: bound, but not all started (D-19)."""
    submits = _submits(events)
    n = before = bound = 0
    for j in jobs:
        if j.kind != "infer" or j.job_id not in submits:
            continue
        ups, binds = up_intervals(events, j), up_intervals(events, j, "scheduled")
        for k in range(math.ceil(j.duration_s / REQUEST_EVERY_S)):
            a = submits[j.job_id] + k * REQUEST_EVERY_S
            n += 1
            if any(lo <= a < hi for lo, hi in ups):
                continue
            if any(lo <= a < hi for lo, hi in binds):
                bound += 1
            else:
                before += 1
    return n, before, bound


def down_seconds(events: list[dict], jobs: list[TraceJob]) -> float:
    """Trace seconds of the pooled demand windows [submit, submit + duration_s) when the service was down."""
    submits = _submits(events)
    total = 0.0
    for j in jobs:
        if j.kind != "infer" or j.job_id not in submits:
            continue
        lo, hi = submits[j.job_id], submits[j.job_id] + j.duration_s
        up = sum(max(0.0, min(b, hi) - max(a, lo)) for a, b in up_intervals(events, j))
        total += (hi - lo) - up
    return total


def _pct(values: list[float | None], q: float) -> float | None:
    """The N2.1 percentile with unserved requests (None) ranked above every served one; None if it lands on one."""
    xs = sorted(values, key=lambda v: (v is None, v or 0.0))
    if not xs:
        return None
    h = (len(xs) - 1) * q
    lo, hi = xs[math.floor(h)], xs[math.ceil(h)]
    if lo is None or hi is None:
        return None
    return lo + (h - math.floor(h)) * (hi - lo)


def _r(x: float | None, nd: int = 3) -> float | None:
    return None if x is None else round(x, nd)


def fields(events: list[dict], jobs: list[TraceJob]) -> dict:
    lat = request_latencies(events, jobs)
    pooled = [v for vs in lat.values() for v in vs]
    if not pooled:
        return dict.fromkeys(FIELDS)
    by_job = [_pct(vs, 0.95) for vs in lat.values()]
    service = {j.job_id: j.service_ms for j in jobs}
    down = sum(1 for jid, vs in lat.items() for v in vs if v is None or v > service[jid])
    n, before, bound = down_split(events, jobs)
    assert n == len(pooled) and before + bound == down, "the down split must cover exactly the down requests"
    return {
        "inference_p50_ms": _r(_pct(pooled, 0.5)), "inference_p95_ms": _r(_pct(pooled, 0.95)),
        "inference_p99_ms": _r(_pct(pooled, 0.99)), "inference_down_frac": _r(down / len(pooled), 6),
        "inference_down_frac_before_bind": _r(before / n, 6), "inference_down_frac_bind_to_start": _r(bound / n, 6),
        "inference_unserved": sum(v is None for v in pooled),
        "inference_worst_job_p95_ms": None if None in by_job else _r(max(by_job)),
        "inference_model": MODEL,
    }


def summary_fields(events: list[dict], jobs: list[TraceJob]) -> dict:
    """What derive() adds to every run summary: the model's fields once approved, nulls (and the D-9 note) before."""
    from gcs.metrics import INFERENCE_NOTE

    if not APPROVED:
        return {**dict.fromkeys(FIELDS), "inference_p95_note": INFERENCE_NOTE}
    if not any(j.kind == "infer" for j in jobs):
        return {**dict.fromkeys(FIELDS), "inference_p95_note": NO_INFER_NOTE}
    return {**fields(events, jobs), "inference_p95_note": NOTE}
