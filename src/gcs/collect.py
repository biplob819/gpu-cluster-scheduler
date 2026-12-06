"""Collector: pod watch events -> per-pod events -> ibench-style raw results, manifest and cross-repeat summaries.

Raw layout (ibench conventions, D-7):  results/raw/<run_id>/run.json, events.jsonl, jobs.jsonl, nodes.jsonl,
summary.json. Every row is type-checked with `ibench.results.check_raw_row` against the field lists below, carries
`run_id`, `simulated` and `synthetic`, and a run is never overwritten. events.jsonl is the primary record; jobs,
nodes and summary are derived from it by `gcs.metrics`, and `report` re-derives and compares them.

    uv run python -m gcs.collect report --results results --traces traces          # rebuild summaries + manifest
    uv run python -m gcs.collect report --results results --traces traces --check  # verify, write nothing

Everything here comes from SIMULATED GPUs on a laptop kind cluster; a run from a synthetic trace is SYNTHETIC.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
from pathlib import Path

import ibench
from ibench.results import ResultsError, check_raw_row

from gcs import latency, metrics, policies, traces
from gcs.simgpu import pod_gpus

SHARED_RESOURCE = "nvidia.com/gpu.shared"   # time-sliced replicas (N3.1 timeslice, D-21)

RESULTS_SCHEMA = "gcs-results-1"
REPEAT_KEYS = ["utilisation", "wait_p95_s", "wait_p95_s_train"]
REPEAT_RULE = ("Across 3 repeats of the same policy on the same trace, utilisation, p95 wait and inference p95 "
               "agree within 5% ((max - min) / median).")
HEADLINE = ["utilisation", "wait_p50_s", "wait_p95_s", "wait_p95_s_train", "jct_p50_s", "jct_p95_s", "makespan_s",
            "fragmentation_mean", "frag_blocked_s", "partial_gang_gpu_h", "idle_gpu_h", "fairness_jain_team",
            "lost_gpu_h", "useful_utilisation", "inference_p95_ms", "inference_down_frac",
            "inference_down_frac_before_bind", "inference_down_frac_bind_to_start", "inference_worst_job_p95_ms"]
# The prereg's 3-repeat rule names three metrics; repeat keys map onto them.
PREREG_LABELS = {"utilisation": "utilisation", "wait_p95_s": "p95 wait", "wait_p95_s_train": "p95 wait",
                 "inference_p95_ms": "inference p95"}
# How a verdict names a repeat metric that broke the 5% rule (the two waits are told apart here).
OUTSIDE_LABELS = {"utilisation": "utilisation", "wait_p95_s": "p95 wait", "wait_p95_s_train": "training p95 wait",
                  "inference_p95_ms": "inference p95"}
ANNOTATION_ABOUT = ("hand-written context from results/annotations.json, not derived from the runs; it never "
                    "changes a number or the verdict")
FLAGS = {"simulated": "bool", "synthetic": "bool"}

RUN_FIELDS: dict[str, str] = {
    "schema_version": "str", "run_id": "str", "set_id": "str", "project": "str", "started_at": "str",
    "git_sha": "str", "git_dirty": "bool", "policy": "str", "trace_id": "str", "trace_sha256": "str", "seed": "int",
    "repeat": "int", "speedup": "num", "cluster": "str", "namespace": "str", "k8s_version": "str",
    "gpu_mix": "str", "gpus_total": "int", "image": "str", "prereg_sha": "str", "ibench_version": "str",
    "timed_out": "bool", "wall_s": "num", "watch_reconnects": "int", "config_hash": "str", "note": "str", **FLAGS,
}
EVENT_FIELDS: dict[str, str] = {
    "run_id": "str", "t_s": "num", "t_real_s": "num", "job_id": "str", "pod": "str?", "event": "str",
    "node": "str?", "gpus": "int", "detail": "str?", **FLAGS,
}
JOB_FIELDS: dict[str, str] = {
    "run_id": "str", "policy": "str", "job_id": "str", "kind": "str", "team": "str", "queue": "str",
    "priority": "int", "gpus_per_pod": "int", "gang_size": "int", "gpus_req": "int", "duration_s": "num",
    "submit_s": "num?", "admit_s": "num?", "first_bind_s": "num?", "bind_s": "num?", "first_start_s": "num?",
    "start_s": "num?", "end_s": "num?", "wait_s": "num?", "jct_s": "num?", "partial_gang_gpu_s": "num",
    "preempted": "int", "nodes": "str?", "pending_reasons": "str?", "completed": "bool", **FLAGS,
}
NODE_FIELDS: dict[str, str] = {
    "run_id": "str", "policy": "str", "t_s": "num", "node": "str", "gpus_total": "int", "gpus_allocated": "num",
    **FLAGS,
}
SUMMARY_FIELDS: dict[str, str] = {
    "run_id": "str", "policy": "str", "trace_id": "str", "gpus_total": "int", "n_jobs": "int",
    "n_completed": "int", "n_pods": "int", "utilisation": "num", "idle_gpu_h": "num", "makespan_s": "num",
    **{f"{m}_{q}_s{k}": "num?" for m in ("wait", "jct") for q in ("p50", "p95")
       for k in ("", *(f"_{kind}" for kind in traces.KINDS))},
    "fairness_jain_team": "num?", "fragmentation_mean": "num", "frag_blocked_s": "num", "partial_gang_gpu_h": "num", "partial_gang_jobs": "int",
    "start_overhead_p50_s": "num?", "submit_lag_max_s": "num", "replay_valid": "bool", "preemptions": "int", "gpu_h_by_team": "str",
    "evictions": "int", "lost_gpu_h": "num", "useful_utilisation": "num",
    "inference_p50_ms": "num?", "inference_p95_ms": "num?", "inference_p99_ms": "num?", "inference_down_frac": "num?",
    "inference_down_frac_before_bind": "num?", "inference_down_frac_bind_to_start": "num?",
    "inference_unserved": "int?", "inference_worst_job_p95_ms": "num?", "inference_model": "str?",
    "inference_p95_note": "str", **FLAGS,
}


# SLURM runs (N4.1, D-13) replace the Kubernetes-only run fields and tag every row with the scheduler. A run with
# no `scheduler` field is a Kubernetes run (every N2.1 run predates the field and is never rewritten).
SCHEDULERS = ("kubernetes", "slurm")
SLURM_RUN_FIELDS: dict[str, str] = {
    **{k: v for k, v in RUN_FIELDS.items() if k not in ("namespace", "k8s_version", "watch_reconnects")},
    "scheduler": "str", "slurm_version": "str", "polls": "int", "poll_p50_s": "num", "jobcomp_max_dev_s": "num",
    "slurm_conf_sha256": "str",
}
NO_INFER_NOTE = ("no inference jobs in this trace: the SLURM comparison runs the train + exp subset only "
                 "(Tech Spec section 5)")
NOTES = {"kubernetes": "SIMULATED GPUs on a laptop kind cluster",
         "slurm": "SLURM in containers with SIMULATED GPUs (gres.conf over placeholder devices)"}


def scheduler_of(run: dict) -> str:
    return run.get("scheduler", "kubernetes")


def field_sets(run: dict) -> dict[str, dict[str, str]]:
    """The field lists a run's files are checked against: SLURM runs carry `scheduler` on every row."""
    load = {"host_loadavg": "str"} if "host_loadavg" in run else {}   # runs from 2026-12-06 on (D-15)
    if "realtime_t0" in run:          # SLURM runs written after the N4.1 verification (agent's wall-clock start)
        load["realtime_t0"] = "num"
    for k in ("shared", "policy_components"):   # N3.1 policy runs (D-20, D-21)
        if k in run:
            load[k] = "str"
    if scheduler_of(run) == "kubernetes":
        return {"run": {**RUN_FIELDS, **load}, "events": EVENT_FIELDS, "jobs": JOB_FIELDS, "nodes": NODE_FIELDS,
                "summary": SUMMARY_FIELDS}
    tag = {"scheduler": "str"}
    return {"run": {**SLURM_RUN_FIELDS, **load}, "events": {**EVENT_FIELDS, **tag}, "jobs": {**JOB_FIELDS, **tag},
            "nodes": {**NODE_FIELDS, **tag}, "summary": {**SUMMARY_FIELDS, **tag}}


class CollectError(ResultsError):
    """Raw results are missing, inconsistent, unflagged, or do not follow from their events."""


# ---------- watch events -> pod events ----------


class PodTracker:
    """Turns pod watch events into one row per transition: created, pending (each new scheduler reason),
    scheduled, started, preempted, finished | failed | deleted. Times are receive times; t_s = t_real_s * speedup."""

    def __init__(self, speedup: float):
        self.speedup = speedup
        self.rows: list[dict] = []
        self.reconnects = 0
        self._seen: dict[str, set[str]] = {}
        self._reason: dict[str, str | None] = {}
        self._job: dict[str, str] = {}
        self._wl: dict[str, dict[str, bool]] = {}

    def observe(self, t_real: float, ev: dict) -> None:
        typ = ev.get("type")
        if typ == "ERROR":
            raise CollectError(f"watch error: {ev.get('object', {}).get('message', ev)}")
        if typ == "RECONNECT":
            self.reconnects += 1
            return
        if ev["object"].get("kind") == "Workload":
            self._workload(t_real, ev["object"])
            return
        pod = ev["object"]
        md, spec, st = pod["metadata"], pod.get("spec", {}), pod.get("status", {})
        uid = md["uid"]
        seen = self._seen.setdefault(uid, set())
        job = self._job.setdefault(uid, (md.get("labels") or {}).get("gcs.job-id", ""))
        node = spec.get("nodeName")
        gpus = pod_units(pod)

        def emit(kind: str, detail: str | None = None, where: str | None = None) -> None:
            seen.add(kind)
            self.rows.append({"t_s": round(t_real * self.speedup, 3), "t_real_s": round(t_real, 4), "job_id": job,
                              "pod": md["name"], "event": kind, "node": where, "gpus": gpus, "detail": detail})

        if "created" not in seen:
            emit("created")
        conds = {c.get("type"): c for c in st.get("conditions") or []}
        sched = conds.get("PodScheduled", {})
        if not node and sched.get("status") == "False" and sched.get("reason") == "Unschedulable":
            msg = sched.get("message", "")
            if msg != self._reason.get(uid):
                self._reason[uid] = msg
                emit("pending", msg)
        if node and "scheduled" not in seen:
            emit("scheduled", where=node)
        states = {k for c in st.get("containerStatuses") or [] for k in (c.get("state") or {})}
        if node and "started" not in seen and states & {"running", "terminated"}:
            emit("started", where=node)
        dt = conds.get("DisruptionTarget", {})
        if dt.get("status") == "True" and "preempted" not in seen:
            emit("preempted", dt.get("reason"), node)
        ended = seen & set(metrics.END_EVENTS)
        if not ended and st.get("phase") == "Succeeded":
            emit("finished", where=node)
        elif not ended and st.get("phase") == "Failed":
            emit("failed", st.get("reason"), node)
        elif not ended and typ == "DELETED":
            emit("deleted", where=node)

    def _workload(self, t_real: float, wl: dict) -> None:
        """Kueue Workload -> job-level rows on each transition to Admitted or Evicted (N3.1 quota-preempt)."""
        md = wl["metadata"]
        job = next((o["name"] for o in md.get("ownerReferences") or [] if o.get("kind") == "Job"), "")
        conds = {c.get("type"): c for c in (wl.get("status") or {}).get("conditions") or []}
        was = self._wl.setdefault(md["uid"], {"Admitted": False, "Evicted": False})

        def emit(kind: str, detail: str | None) -> None:
            self.rows.append({"t_s": round(t_real * self.speedup, 3), "t_real_s": round(t_real, 4), "job_id": job,
                              "pod": None, "event": kind, "node": None, "gpus": 0, "detail": detail})

        for ctype in ("Evicted", "Admitted"):
            now = conds.get(ctype, {}).get("status") == "True"
            if now and not was[ctype]:
                if ctype == "Admitted":
                    emit("admitted", ((wl.get("status") or {}).get("admission") or {}).get("clusterQueue"))
                else:
                    why = conds[ctype].get("reason") or ""
                    sub = conds.get("Preempted", {})
                    emit("evicted", why + (f": {sub['reason']}" if sub.get("status") == "True" else ""))
            was[ctype] = now

    def done(self, expected: dict[str, int], finished: bool = False) -> bool:
        """Every job has as many ended pods as its gang size (N2.1), or, when victims re-run (`finished`), as
        many finished pods."""
        want = {"finished"} if finished else set(metrics.END_EVENTS)
        ended: dict[str, int] = {}
        for uid, seen in self._seen.items():
            if seen & want:
                ended[self._job[uid]] = ended.get(self._job[uid], 0) + 1
        return all(ended.get(j, 0) >= n for j, n in expected.items())


def pod_units(pod: dict) -> int:
    """GPUs a pod requests as the scheduler counts them: nvidia.com/gpu, or time-sliced replicas (one resource per
    pod; a time-sliced pod requests no nvidia.com/gpu)."""
    shared = sum(int((c.get("resources", {}).get("limits") or {}).get(SHARED_RESOURCE, 0))
                 for c in pod.get("spec", {}).get("containers") or [])
    return pod_gpus(pod) + shared


# ---------- raw results ----------


def _check(row: dict, fields: dict[str, str], where: str) -> None:
    try:
        check_raw_row(row, fields, where)
    except ResultsError as exc:
        raise CollectError(str(exc)) from exc


def gpu_mix(capacities: dict[str, int]) -> str:
    return ",".join(f"{n}={g}" for n, g in sorted(capacities.items()))


def parse_gpu_mix(text: str) -> dict[str, int]:
    return {n: int(g) for n, g in (part.split("=") for part in text.split(","))}


def parse_shared(text: str | None) -> dict[str, int]:
    """run.json `shared`: "<node>=<replicas>[,...]" for a time-sliced run (N3.1), absent otherwise."""
    return parse_gpu_mix(text) if text else {}


def derived_rows(run: dict, events: list[dict], trace: traces.Trace, capacities: dict[str, int]) -> dict:
    """events.jsonl rows plus the jobs, nodes and summary they imply, each row tagged with run id and flags."""
    flags = {"simulated": run["simulated"], "synthetic": run["synthetic"]}
    if scheduler_of(run) != "kubernetes":
        flags = {"scheduler": scheduler_of(run), **flags}
    tag = {"run_id": run["run_id"], "policy": run["policy"]}
    plain = [{k: e[k] for k in ("t_s", "t_real_s", "job_id", "pod", "event", "node", "gpus", "detail")}
             for e in events]
    d = metrics.derive(plain, list(trace.jobs), capacities, shared=parse_shared(run.get("shared")))
    return {
        "events": [{"run_id": run["run_id"], **e, **flags} for e in plain],
        "jobs": [{**tag, **j, **flags} for j in d.jobs],
        "nodes": [{**tag, **n, **flags} for n in d.nodes],
        "summary": {**tag, "trace_id": run["trace_id"], **d.summary, **flags},
    }


def _flag_problems(run: dict, trace: traces.Trace) -> list[str]:
    p = []
    if run.get("simulated") is not True:
        p.append("every laptop run is on SIMULATED GPUs and must say simulated: true")
    if run.get("synthetic") is not trace.meta["synthetic"]:
        p.append(f"run says synthetic: {run.get('synthetic')} but its trace says {trace.meta['synthetic']}")
    if run.get("synthetic") and "SYNTHETIC" not in run.get("note", ""):
        p.append("a synthetic run's note must say SYNTHETIC")
    if "SIMULATED" not in run.get("note", ""):
        p.append("the run's note must say SIMULATED")
    if scheduler_of(run) not in SCHEDULERS:
        p.append(f"unknown scheduler {run.get('scheduler')!r}")
    if run.get("policy", "").startswith("slurm") != (scheduler_of(run) == "slurm"):
        p.append(f"policy {run.get('policy')!r} with scheduler {scheduler_of(run)!r}: a slurm policy runs on slurm")
    if scheduler_of(run) == "slurm" and "SLURM" not in run.get("note", ""):
        p.append("a SLURM run's note must say SLURM")
    return p


def _dump(obj: dict) -> str:
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


def _jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def write_run(results_dir: Path, run: dict, events: list[dict], trace: traces.Trace,
              capacities: dict[str, int]) -> Path:
    """Write one run's raw files. Refuses an unflagged run and never overwrites an existing one."""
    run = {**run, "schema_version": RESULTS_SCHEMA, "ibench_version": ibench.__version__}
    problems = _flag_problems(run, trace)
    if problems:
        raise CollectError(f"{run.get('run_id')}: " + "; ".join(problems))
    fs = field_sets(run)
    _check(run, fs["run"], "run.json")
    d = Path(results_dir) / "raw" / run["run_id"]
    if d.exists():
        raise CollectError(f"raw run {run['run_id']} already exists")
    rows = derived_rows(run, events, trace, capacities)
    for name in ("events", "jobs", "nodes"):
        for i, r in enumerate(rows[name], 1):
            _check(r, fs[name], f"{name}.jsonl:{i}")
    _check(rows["summary"], fs["summary"], "summary.json")
    d.mkdir(parents=True)
    (d / "run.json").write_text(_dump(run))
    for name in ("events", "jobs", "nodes"):
        (d / f"{name}.jsonl").write_text(_jsonl(rows[name]))
    (d / "summary.json").write_text(_dump(rows["summary"]))
    return d


def read_primary(d: Path) -> dict:
    """run.json and events.jsonl only, type-checked: the record the derived files are rebuilt from."""
    d = Path(d)
    try:
        out = {"run": json.loads((d / "run.json").read_text()),
               "events": [json.loads(ln) for ln in (d / "events.jsonl").read_text().splitlines() if ln.strip()]}
    except (OSError, json.JSONDecodeError) as exc:
        raise CollectError(f"{d}: unreadable raw run: {exc}") from exc
    fs = field_sets(out["run"])
    _check(out["run"], fs["run"], f"{d.name}/run.json")
    for i, r in enumerate(out["events"], 1):
        _check(r, fs["events"], f"{d.name}/events.jsonl:{i}")
    return out


def read_run(d: Path) -> dict:
    d = Path(d)
    try:
        out = {"run": json.loads((d / "run.json").read_text()),
               "summary": json.loads((d / "summary.json").read_text())}
        for name in ("events", "jobs", "nodes"):
            out[name] = [json.loads(ln) for ln in (d / f"{name}.jsonl").read_text().splitlines() if ln.strip()]
    except (OSError, json.JSONDecodeError) as exc:
        raise CollectError(f"{d}: unreadable raw run: {exc}") from exc
    fs = field_sets(out["run"])
    _check(out["run"], fs["run"], f"{d.name}/run.json")
    _check(out["summary"], fs["summary"], f"{d.name}/summary.json")
    for name in ("events", "jobs", "nodes"):
        for i, r in enumerate(out[name], 1):
            _check(r, fs[name], f"{d.name}/{name}.jsonl:{i}")
            if r["run_id"] != d.name:
                raise CollectError(f"{d.name}/{name}.jsonl:{i} belongs to run {r['run_id']!r}")
    if out["run"]["run_id"] != d.name:
        raise CollectError(f"{d}/run.json run_id does not match its folder")
    return out


# ---------- report: re-derive, summarise, manifest ----------


def _first_difference(name: str, stored, derived) -> str:
    if isinstance(stored, dict) and isinstance(derived, dict):
        for k in sorted(set(stored) | set(derived)):
            if stored.get(k) != derived.get(k):
                return f"{name}: {k} is {stored.get(k)!r}, the events give {derived.get(k)!r}"
    if isinstance(stored, list) and isinstance(derived, list):
        if len(stored) != len(derived):
            return f"{name}: {len(stored)} rows, the events give {len(derived)}"
        for i, (a, b) in enumerate(zip(stored, derived, strict=True), 1):
            if a != b:
                return _first_difference(f"{name}:{i}", a, b)
    return f"{name} differs from what the events give"


def verify_run(d: Path, traces_dir: Path, rederive: bool = False) -> dict:
    """Check one run against its trace and its events. With rederive, rewrite jobs, nodes and summary from the
    events (run.json and events.jsonl, the primary record, are never rewritten and must still check out)."""
    r = read_primary(d) if rederive else read_run(d)
    run = r["run"]
    tdir = Path(traces_dir) / run["trace_id"]
    trace = traces.read_trace(tdir)
    if run["trace_sha256"] != traces.sha256_file(tdir / "jobs.jsonl"):
        raise CollectError(f"{run['run_id']}: trace_sha256 does not match {tdir}/jobs.jsonl")
    problems = _flag_problems(run, trace)
    if problems:
        raise CollectError(f"{run['run_id']}: " + "; ".join(problems))
    want = derived_rows(run, r["events"], trace, parse_gpu_mix(run["gpu_mix"]))
    if want["events"] != r["events"]:
        raise CollectError(_first_difference(f"{d.name}/events.jsonl", r["events"], want["events"]))
    if rederive:
        for name in ("jobs", "nodes"):
            (Path(d) / f"{name}.jsonl").write_text(_jsonl(want[name]))
        (Path(d) / "summary.json").write_text(_dump(want["summary"]))
        r = read_run(d)
    for name in ("jobs", "nodes"):
        if want[name] != r[name]:
            raise CollectError(_first_difference(f"{d.name}/{name}.jsonl", r[name], want[name]))
    if want["summary"] != r["summary"]:
        raise CollectError(_first_difference(f"{d.name}/summary.json", r["summary"], want["summary"]))
    return r


def prereg_verdict(rep: dict, not_evaluable: dict, n_runs: int, why: dict | None = None) -> tuple[str, str]:
    """(status, verdict text). The text always says how many of the prereg's metrics were checked and names the
    ones that were not, so a partial check never reads as a bare pass."""
    missing = sorted(k for k, v in rep.items() if v["median"] is None and v["note"] and "missing" in v["note"])
    if n_runs < 3:
        status = "incomplete"
    elif missing or not all(v["within_5pct"] is True for v in rep.values()):
        status = "fail"
    else:
        status = "pass"
    labels = list(dict.fromkeys(PREREG_LABELS.values()))
    skipped = list(dict.fromkeys(PREREG_LABELS[k] for k in not_evaluable))
    parts = [f"{len(labels) - len(skipped)} of {len(labels)} prereg metrics evaluated"]
    parts += [f"{OUTSIDE_LABELS[k]} outside 5%: {100 * v['spread']:.2f}%" for k, v in rep.items()
              if v["within_5pct"] is False and v["spread"] is not None]
    why = why or {}
    parts += [f"{PREREG_LABELS[k]} not evaluable, {why.get(k, 'D-9')}"
              for k in dict.fromkeys(k for k in not_evaluable if PREREG_LABELS[k] in skipped)]
    parts += [f"{k} missing in a repeat" for k in missing]
    return status, f"{status} ({'; '.join(parts)})"


def _clean(v: object) -> object:
    return None if isinstance(v, float) and math.isnan(v) else v


def set_summary(runs: list[dict], annotations: dict | None = None) -> dict:
    """Cross-repeat summary of one set (one `replay run --repeats N` invocation) with the prereg 5% verdict."""
    runs = sorted(runs, key=lambda r: r["run"]["repeat"])
    first = runs[0]["run"]
    per = [{k: _clean(v) for k, v in r["summary"].items()} for r in runs]
    scheduler = scheduler_of(first)
    # a trace with no inference jobs (known only when every run carries its job rows) has no inference p95 at all
    no_infer = all("jobs" in r for r in runs) and not any(j["kind"] == "infer" for r in runs for j in r["jobs"])
    keys = REPEAT_KEYS + (["inference_p95_ms"] if latency.APPROVED and not no_infer else [])
    rep = metrics.repeatability(per, keys)
    if no_infer:
        not_evaluable, why = {"inference_p95_ms": NO_INFER_NOTE}, {"inference_p95_ms": "no inference jobs in this trace"}
    elif latency.APPROVED:
        not_evaluable, why = {}, {}
    else:
        not_evaluable, why = {"inference_p95_ms": metrics.INFERENCE_NOTE}, {}
    status, verdict = prereg_verdict(rep, not_evaluable, len(runs), why)
    out = {
        "policy": first["policy"], "scheduler": scheduler, "trace_id": first["trace_id"], "set_id": first["set_id"],
        "runs": [r["run"]["run_id"] for r in runs], "speedup": first["speedup"], "prereg_sha": first["prereg_sha"],
        "prereg_rule": REPEAT_RULE, "repeatability": rep, "verdict": verdict, "verdict_status": status,
        "medians": {k: (statistics.median(v) if None not in (v := [s.get(k) for s in per]) else None)
                    for k in HEADLINE},
        "per_repeat": {k: [s.get(k) for s in per] for k in HEADLINE},
        "replay_valid": [s.get("replay_valid") for s in per],
        "replay_valid_bound_s": metrics.REPLAY_LAG_BOUND_S,
        "not_evaluable": not_evaluable,
        "note": NOTES[scheduler] + ("; SYNTHETIC trace" if first["synthetic"] else "")
        + (f"; {policies.TIMESLICE_SETUP} (D-21)" if first["policy"] == "timeslice" else ""),
        **({"latency_model": latency.MODEL, "service_times": "synthetic"} if not not_evaluable else {}),
        "simulated": all(r["run"]["simulated"] for r in runs),
        "synthetic": any(r["run"]["synthetic"] for r in runs),
    }
    if annotations:
        out["annotations"] = {"_about": ANNOTATION_ABOUT, **annotations}
    return out


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def report(results_dir: Path, traces_dir: Path, write: bool = True, rederive: bool = False) -> dict:
    """Re-derive every run from its events, (re)write the set summaries and the manifest; with write=False,
    compare against what is on disk instead and write nothing."""
    raw = Path(results_dir) / "raw"
    dirs = sorted(p for p in raw.iterdir() if p.is_dir()) if raw.is_dir() else []
    if not dirs:
        raise CollectError(f"no raw runs under {raw}")
    return summarise(results_dir, [verify_run(d, traces_dir, rederive=rederive and write) for d in dirs], write=write,
                     traces_dir=traces_dir)


def summarise(results_dir: Path, runs: list[dict], write: bool = True, traces_dir: Path | None = None) -> dict:
    """Set summaries (one per policy, trace and set), the SLURM vs Kubernetes comparisons (N4.1), and the manifest
    over every file under raw/, summaries/ and comparisons/."""
    from gcs import compare

    results_dir = Path(results_dir)
    traces_dir = Path(traces_dir) if traces_dir is not None else results_dir.parent / "traces"
    sets: dict[tuple, list[dict]] = {}
    for r in runs:
        sets.setdefault((r["run"]["policy"], r["run"]["trace_id"], r["run"]["set_id"]), []).append(r)
    sdir = results_dir / "summaries"
    ann_path = results_dir / "annotations.json"
    annotations = json.loads(ann_path.read_text()) if ann_path.is_file() else {}
    for (policy, trace_id, set_id), members in sorted(sets.items()):
        path = sdir / f"{policy}-{trace_id}-{set_id}.json"
        text = _dump(set_summary(members, annotations.get(path.stem)))
        if write:
            sdir.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        elif not path.is_file() or path.read_text() != text:
            raise CollectError(f"{path} does not match its runs (run `make report`)")
    cdir = results_dir / "comparisons"
    for name, comp in compare.build_all(runs, traces_dir):
        path = cdir / f"{name}.json"
        text = _dump(comp)
        if write:
            cdir.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        elif not path.is_file() or path.read_text() != text:
            raise CollectError(f"{path} does not match its runs (run `make report`)")
    from gcs import verdicts

    summaries = [json.loads(p.read_text()) for p in sorted(sdir.glob("*.json"))] if write else \
        [set_summary(m, annotations.get(f"{k[0]}-{k[1]}-{k[2]}")) for k, m in sorted(sets.items())]
    for name, comp in verdicts.build_all(summaries):
        path = cdir / f"{name}.json"
        text = _dump(comp)
        if write:
            cdir.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        elif not path.is_file() or path.read_text() != text:
            raise CollectError(f"{path} does not match its set summaries (run `make report`)")
    raw = results_dir / "raw"
    files = sorted(p for p in list(raw.rglob("*")) + list(sdir.glob("*.json")) + list(cdir.glob("*.json"))
                   + [ann_path] if p.is_file())
    manifest = {
        "schema_version": RESULTS_SCHEMA, "ibench_version": ibench.__version__,
        "runs": sorted(r["run"]["run_id"] for r in runs),
        "simulated_runs": sorted(r["run"]["run_id"] for r in runs if r["run"]["simulated"]),
        "synthetic_runs": sorted(r["run"]["run_id"] for r in runs if r["run"]["synthetic"]),
        "files": {p.relative_to(results_dir).as_posix(): _sha(p) for p in files},
    }
    if write:
        (results_dir / "manifest.json").write_text(_dump(manifest))
    return manifest


def describe_comparison(name: str, d: dict) -> str:
    """One report line per comparison file: the N3.1 policies verdicts, or a SLURM-vs-kube comparison."""
    if "thresholds" in d:
        return f"{name}: " + "; ".join(f"{k} {t['status']}" for k, t in d["thresholds"].items())
    return f"{name}: {d['verdict']}; " + ", ".join(
        f"{k} slurm {d['rows'][k]['slurm']['median']} vs kube {d['rows'][k]['kube']['median']}"
        for k in ("wait_p95_s", "utilisation", "makespan_s"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="re-derive every run, rebuild summaries and manifest")
    r.add_argument("--results", default="results")
    r.add_argument("--traces", default="traces")
    r.add_argument("--check", action="store_true", help="verify only; write nothing")
    r.add_argument("--rederive", action="store_true",
                   help="rewrite jobs/nodes/summary from events.jsonl (after a metric is added)")
    args = ap.parse_args(argv)
    m = report(Path(args.results), Path(args.traces), write=not args.check, rederive=args.rederive)
    print(f"{len(m['runs'])} runs re-derived from their events (SIMULATED GPUs; "
          f"{len(m['synthetic_runs'])} from SYNTHETIC traces); {'checked' if args.check else 'wrote'} "
          f"{args.results}/manifest.json")
    for c in sorted(Path(args.results, "comparisons").glob("*.json")):
        print("  " + describe_comparison(c.name, json.loads(c.read_text())))
    for s in sorted(Path(args.results, "summaries").glob("*.json")):
        d = json.loads(s.read_text())
        print(f"  {s.name}: verdict {d['verdict']}, medians " +
              ", ".join(f"{k}={d['medians'][k]}" for k in ("utilisation", "wait_p50_s", "wait_p95_s", "makespan_s")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
