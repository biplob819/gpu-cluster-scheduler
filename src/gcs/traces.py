"""Job traces (schema `gcs-trace-1`) and the seeded SYNTHETIC trace generator.

A trace is a folder: `trace.json` (metadata) and `jobs.jsonl` (one job per line, keys sorted). Field types are
checked with ibench's `check_raw_row`, the same convention as ibench's raw results; the meaning of every field is
in specs/N2.1-replay/spec.md. A synthetic trace is invented, not recorded: every row and the metadata say
`synthetic: true` and `simulated: true`, and every result made from it says so too.

    uv run python -m gcs.traces generate --seed 42 --out traces/synthetic-v1-seed42

The real traces (inference-bench runs, train-to-serve jobs) convert into the same rows with `synthetic: false`,
`source` set to `ibench` or `t2s` and `source_ref` naming the source run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from ibench.results import ResultsError, check_raw_row

from gcs.cluster import GPU_MIX

TRACE_SCHEMA = "gcs-trace-1"
KINDS = ("train", "infer", "exp")
SOURCES = ("synthetic", "ibench", "t2s")
MAX_GPUS_PER_POD = max(g for g, _, _ in GPU_MIX)
DNS_LABEL = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")

TRACE_FIELDS: dict[str, str] = {
    "schema_version": "str", "trace_id": "str", "generator": "str", "seed": "int", "params": "str",
    "n_jobs": "int", "jobs_sha256": "str", "synthetic": "bool", "simulated": "bool", "note": "str",
}
JOB_FIELDS: dict[str, str] = {
    "job_id": "str", "kind": "str", "team": "str", "queue": "str", "priority": "int", "gpus_per_pod": "int",
    "gang_size": "int", "submit_s": "num", "duration_s": "num", "service_ms": "num?", "source": "str",
    "source_ref": "str?", "synthetic": "bool", "simulated": "bool",
}

SYNTHETIC_NOTE = "SYNTHETIC trace: jobs are generated from a seed, not recorded; replayed on SIMULATED GPUs."

# Synthetic generator v1. Shapes are [gpus_per_pod, gang_size, weight]; durations and service times are uniform
# ranges. Every train shape is multi-GPU (the prereg's "multi-GPU training jobs").
SYNTHETIC_V1: dict = {
    "version": 1,
    "n_jobs": 40,
    "horizon_s": 7200,
    "kinds": {
        "train": {"weight": 0.35, "teams": ["research-a", "research-b"], "queue": "training", "priority": 100,
                  "shapes": [[1, 2, 0.4], [2, 2, 0.3], [4, 2, 0.15], [8, 1, 0.15]], "duration_s": [600, 1800]},
        "infer": {"weight": 0.25, "teams": ["product"], "queue": "inference", "priority": 1000,
                  "shapes": [[1, 1, 0.7], [2, 1, 0.3]], "duration_s": [900, 2700], "service_ms": [150, 600]},
        "exp": {"weight": 0.40, "teams": ["research-a", "research-b", "product"], "queue": "experiments",
                "priority": 10, "shapes": [[1, 1, 0.7], [2, 1, 0.3]], "duration_s": [300, 1200]},
    },
}


class TraceError(ValueError):
    """A trace breaks the schema or its own metadata."""


@dataclass(frozen=True)
class TraceJob:
    job_id: str
    kind: str
    team: str
    queue: str
    priority: int
    gpus_per_pod: int
    gang_size: int
    submit_s: float
    duration_s: float
    service_ms: float | None
    source: str
    source_ref: str | None
    synthetic: bool
    simulated: bool

    @property
    def gpus_req(self) -> int:
        return self.gpus_per_pod * self.gang_size

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Trace:
    meta: dict
    jobs: tuple[TraceJob, ...]


def _job_problems(r: dict) -> list[str]:
    p = []
    if not DNS_LABEL.fullmatch(r["job_id"]):
        p.append(f"job_id {r['job_id']!r} is not a DNS-1123 label")
    if r["kind"] not in KINDS:
        p.append(f"kind {r['kind']!r} not in {KINDS}")
    if not 1 <= r["gpus_per_pod"] <= MAX_GPUS_PER_POD:
        p.append(f"gpus_per_pod {r['gpus_per_pod']} outside 1..{MAX_GPUS_PER_POD} (largest simulated node)")
    if r["gang_size"] < 1:
        p.append(f"gang_size {r['gang_size']} < 1")
    if r["submit_s"] < 0:
        p.append(f"submit_s {r['submit_s']} < 0")
    if r["duration_s"] <= 0:
        p.append(f"duration_s {r['duration_s']} <= 0")
    if (r["kind"] == "infer") != (r["service_ms"] is not None):
        p.append("service_ms is required for infer jobs and only for them")
    if r["source"] not in SOURCES:
        p.append(f"source {r['source']!r} not in {SOURCES}")
    if r["synthetic"] != (r["source"] == "synthetic"):
        p.append(f"synthetic={r['synthetic']} does not match source {r['source']!r}")
    if r["synthetic"] and not r["simulated"]:
        p.append("a synthetic row must say simulated: true")
    return p


def validate_jobs(rows: list[dict]) -> list[TraceJob]:
    """Type-check (ibench convention) and sanity-check job rows; raises TraceError listing the first problems."""
    jobs, seen, last = [], set(), None
    for i, r in enumerate(rows, 1):
        try:
            check_raw_row(r, JOB_FIELDS, f"jobs.jsonl:{i}")
        except ResultsError as exc:
            raise TraceError(str(exc)) from exc
        problems = _job_problems(r)
        if r["job_id"] in seen:
            problems.append(f"duplicate job_id {r['job_id']!r}")
        if last is not None and r["submit_s"] < last:
            problems.append("submit_s must be non-decreasing by row")
        if problems:
            raise TraceError(f"jobs.jsonl:{i}: " + "; ".join(problems))
        seen.add(r["job_id"])
        last = r["submit_s"]
        jobs.append(TraceJob(**r))
    return jobs


def jobs_jsonl(jobs) -> str:
    return "".join(json.dumps(j.to_dict(), sort_keys=True) + "\n" for j in jobs)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def make_trace(trace_id: str, jobs, *, seed: int, generator: str, params: dict, note: str | None = None) -> Trace:
    jobs = tuple(validate_jobs([j.to_dict() for j in jobs]))
    synthetic = any(j.synthetic for j in jobs)
    meta = {"schema_version": TRACE_SCHEMA, "trace_id": trace_id, "generator": generator, "seed": seed,
            "params": json.dumps(params, sort_keys=True), "n_jobs": len(jobs),
            "jobs_sha256": sha256_text(jobs_jsonl(jobs)), "synthetic": synthetic,
            "simulated": synthetic or any(j.simulated for j in jobs),
            "note": note or (SYNTHETIC_NOTE if synthetic else "Recorded trace.")}
    _check_meta(meta, jobs)
    return Trace(meta, jobs)


def _check_meta(meta: dict, jobs) -> None:
    try:
        check_raw_row(meta, TRACE_FIELDS, "trace.json")
    except ResultsError as exc:
        raise TraceError(str(exc)) from exc
    if meta["schema_version"] != TRACE_SCHEMA:
        raise TraceError(f"trace.json schema_version {meta['schema_version']!r} is not {TRACE_SCHEMA}")
    if meta["n_jobs"] != len(jobs):
        raise TraceError(f"trace.json n_jobs {meta['n_jobs']} but jobs.jsonl has {len(jobs)} rows")
    if any(j.synthetic for j in jobs) and not (meta["synthetic"] and meta["simulated"]
                                               and "SYNTHETIC" in meta["note"]):
        raise TraceError("a trace with synthetic rows must say synthetic: true, simulated: true and SYNTHETIC")


def synthetic(seed: int, params: dict | None = None) -> Trace:
    """Seeded synthetic trace: Poisson arrivals (n of them) over horizon_s; kind by weight; team, shape, duration by kind."""
    p = params or SYNTHETIC_V1
    rng = random.Random(seed)
    kinds = list(p["kinds"])
    # n arrivals of a Poisson process on [0, horizon_s], conditioned on n: sorted uniform times
    arrivals = sorted(rng.uniform(0, p["horizon_s"]) for _ in range(p["n_jobs"]))
    jobs = []
    for i, t in enumerate(arrivals, 1):
        kind = rng.choices(kinds, weights=[p["kinds"][k]["weight"] for k in kinds])[0]
        spec = p["kinds"][kind]
        team = rng.choice(spec["teams"])
        g, gang, _ = rng.choices(spec["shapes"], weights=[s[2] for s in spec["shapes"]])[0]
        lo, hi = spec["duration_s"]
        duration = float(round(rng.uniform(lo, hi) / 10) * 10)
        service = round(rng.uniform(*spec["service_ms"]), 1) if "service_ms" in spec else None
        jobs.append(TraceJob(job_id=f"j{i:03d}-{kind}", kind=kind, team=team, queue=spec["queue"],
                             priority=spec["priority"], gpus_per_pod=g, gang_size=gang,
                             submit_s=round(t, 1), duration_s=duration, service_ms=service,
                             source="synthetic", source_ref=None, synthetic=True, simulated=True))
    return make_trace(f"synthetic-v{p['version']}-seed{seed}", jobs, seed=seed,
                      generator=f"gcs.traces.synthetic v{p['version']}", params=p)


def subset(parent: Trace, kinds: tuple[str, ...] | list[str]) -> Trace:
    """The parent's jobs of the given kinds, unchanged (same ids, arrivals, shapes, durations). Used for the SLURM
    comparison's train + exp subset (N4.1). The id is the kinds joined, then the parent id."""
    kinds = tuple(kinds)
    bad = [k for k in kinds if k not in KINDS]
    if bad or not kinds:
        raise TraceError(f"unknown kind {bad} (known: {KINDS})")
    jobs = [j for j in parent.jobs if j.kind in kinds]
    pid = parent.meta["trace_id"]
    note = (f"{SYNTHETIC_NOTE} This is the {'+'.join(kinds)} subset of {pid}, jobs unchanged."
            if parent.meta["synthetic"] else f"Recorded trace: the {'+'.join(kinds)} subset of {pid}.")
    return make_trace("".join(kinds) + "-" + pid, jobs, seed=parent.meta["seed"],
                      generator=f"gcs.traces.subset v1 of {pid}",
                      params={"parent": pid, "parent_jobs_sha256": parent.meta["jobs_sha256"], "kinds": list(kinds)},
                      note=note)


def slice_jobs(parent: Trace, start: int, stop: int) -> Trace:
    """Jobs parent.jobs[start:stop], unchanged except that arrivals are shifted so the first is at 0. For SMOKE
    replays only (N3.1): a slice is never a measured trace."""
    jobs = list(parent.jobs[start:stop])
    if not jobs:
        raise TraceError(f"empty slice {start}:{stop} of {parent.meta['trace_id']}")
    t0 = jobs[0].submit_s
    shifted = [TraceJob(**{**j.to_dict(), "submit_s": round(j.submit_s - t0, 1)}) for j in jobs]
    pid = parent.meta["trace_id"]
    note = (f"{SYNTHETIC_NOTE} This is the slice {start}:{stop} of {pid} (arrivals shifted to 0), for smoke runs."
            if parent.meta["synthetic"] else f"Recorded trace: the slice {start}:{stop} of {pid}, for smoke runs.")
    return make_trace(f"slice{start}-{stop}", shifted, seed=parent.meta["seed"],
                      generator=f"gcs.traces.slice_jobs v1 of {pid}",
                      params={"parent": pid, "parent_jobs_sha256": parent.meta["jobs_sha256"], "start": start,
                              "stop": stop}, note=note)


def write_trace(trace: Trace, out: Path) -> Path:
    out = Path(out)
    if out.exists():
        raise TraceError(f"{out} exists; traces are never overwritten")
    out.mkdir(parents=True)
    (out / "jobs.jsonl").write_text(jobs_jsonl(trace.jobs))
    (out / "trace.json").write_text(json.dumps(trace.meta, indent=2, sort_keys=True) + "\n")
    return out


def read_trace(d: Path) -> Trace:
    d = Path(d)
    meta = json.loads((d / "trace.json").read_text())
    text = (d / "jobs.jsonl").read_text()
    if meta.get("jobs_sha256") != sha256_text(text):
        raise TraceError(f"{d}/jobs.jsonl does not match the jobs_sha256 in trace.json")
    jobs = tuple(validate_jobs([json.loads(ln) for ln in text.splitlines() if ln.strip()]))
    _check_meta(meta, jobs)
    return Trace(meta, jobs)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="write a seeded SYNTHETIC trace")
    g.add_argument("--seed", type=int, required=True)
    g.add_argument("--out", required=True)
    sb = sub.add_parser("subset", help="write the jobs of some kinds of a trace as a new trace")
    sb.add_argument("--parent", required=True)
    sb.add_argument("--kinds", required=True, help="comma-separated, e.g. train,exp")
    sb.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "subset":
        t = subset(read_trace(Path(args.parent)), args.kinds.split(","))
        write_trace(t, Path(args.out))
        print(f"{t.meta['trace_id']}: {len(t.jobs)} jobs ({args.kinds}) from {args.parent} -> {args.out}"
              + (" (SYNTHETIC)" if t.meta["synthetic"] else ""))
        return 0
    t = synthetic(args.seed)
    write_trace(t, Path(args.out))
    gpu_s = sum(j.gpus_req * j.duration_s for j in t.jobs)
    print(f"SYNTHETIC trace {t.meta['trace_id']}: {len(t.jobs)} jobs, {gpu_s / 3600:.1f} GPU-hours requested "
          f"-> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
