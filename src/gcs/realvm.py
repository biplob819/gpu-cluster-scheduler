"""Real-VM run (N5.1): capture the DCGM exporter's metrics and compare them with the SIMULATED exporter.

The laptop cluster's GPUs are simulated (`gcs.simgpu`); the one real run is a rented 1-GPU VM set up by hand with
`runbook/`. This module:

- parses Prometheus text exposition output (`parse_prom`), reading DCGM's blank values as missing;
- maps the real exporter's metrics onto the simulated exporter's names and units (`METRIC_MAP`), for both DCGM
  exporter naming schemes (<= 4.8.x: percent and MiB; >= 4.9.0: 0-1 ratios and bytes), and lists what has no
  counterpart on either side;
- captures the exporter once a second during the session (`capture`, standard library only, runs on the VM);
- compares each phase of the session with the prediction `gcs.simgpu` makes for the same jobs (`compare`).

The comparison is descriptive: the prereg sets no threshold for the real run (D-17).

    python -m gcs.realvm capture --url http://127.0.0.1:9400/metrics --out results/real-vm/<run_id> --stop-file F
    python -m gcs.realvm runinfo --out results/real-vm/<run_id> KEY=VALUE ...
    python -m gcs.realvm compare --run results/real-vm/<run_id> [--check]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from gcs import simgpu
from gcs.metrics import percentile

DCGM_BLANK_MIN = 0x7FFFFFFFFFFFFFF0  # DCGM_FT_INT64_BLANK: this and above mean blank / not found / not supported
MIB = 2**20


@dataclass(frozen=True)
class PromSample:
    name: str
    labels: dict[str, str]
    value: float | None  # None: a DCGM blank


@dataclass(frozen=True)
class RealSource:
    name: str
    scale: float  # multiply the real value by this to get the simulator's unit


# simulated metric -> its real counterparts, newest naming first (4.9.0 renamed them and changed units).
METRIC_MAP: dict[str, tuple[RealSource, ...]] = {
    "gcs_simulated_dcgm_fi_dev_gpu_util": (RealSource("DCGM_FI_DEV_GPU_UTIL_RATIO", 100.0),
                                           RealSource("DCGM_FI_DEV_GPU_UTIL", 1.0)),
    "gcs_simulated_dcgm_fi_dev_fb_used": (RealSource("DCGM_FI_DEV_FB_USED_BYTES", 1 / MIB),
                                          RealSource("DCGM_FI_DEV_FB_USED", 1.0)),
    "gcs_simulated_dcgm_fi_dev_fb_free": (RealSource("DCGM_FI_DEV_FB_FREE_BYTES", 1 / MIB),
                                          RealSource("DCGM_FI_DEV_FB_FREE", 1.0)),
}
NO_REAL_COUNTERPART: dict[str, str] = {
    "gcs_simulated_gpu_allocated": "no DCGM counterpart: allocation is a scheduler fact, DCGM sees the device; "
                                   "the run's phase log says when a job held the GPU",
    "gcs_simulated_exporter_scrape_ok": "no DCGM counterpart: the capture's own HTTP result (ok per scrape) "
                                        "stands in",
}
UNITS = {"gcs_simulated_dcgm_fi_dev_gpu_util": "%", "gcs_simulated_dcgm_fi_dev_fb_used": "MiB",
         "gcs_simulated_dcgm_fi_dev_fb_free": "MiB"}
_REAL_TO_SIM = {src.name: sim for sim, srcs in METRIC_MAP.items() for src in srcs}
UTIL, FB_USED, FB_FREE = METRIC_MAP
STEADY_TRAIN_SKIP_S = 30.0
UTIL_TOLERANCE_PTS = 10
MEM_TOLERANCE_SHARE = 0.10

_NAME = r"[a-zA-Z_:][a-zA-Z0-9_:]*"
_SAMPLE = re.compile(rf"^(?P<name>{_NAME})(?:\{{(?P<labels>.*)\}})?\s+(?P<value>\S+)(?:\s+(?P<ts>-?\d+))?\s*$")
_LABEL = re.compile(r'\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"((?:[^"\\]|\\.)*)"\s*(,|$)')


def _unescape(v: str) -> str:
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), v)


def _labels(text: str, lineno: int) -> dict[str, str]:
    out: dict[str, str] = {}
    pos = 0
    text = text.strip()
    while pos < len(text):
        m = _LABEL.match(text, pos)
        if not m:
            raise ValueError(f"line {lineno}: malformed labels {text!r}")
        out[m.group(1)] = _unescape(m.group(2))
        pos = m.end()
    return out


def _value(raw: str, lineno: int) -> float | None:
    if re.fullmatch(r"[+-]?\d+", raw):  # compare integers exactly: a float cannot tell ...791 from ...792
        return None if int(raw) >= DCGM_BLANK_MIN else float(int(raw))
    try:
        v = float(raw)
    except ValueError:
        raise ValueError(f"line {lineno}: value {raw!r} is not a number") from None
    if not math.isnan(v) and not math.isinf(v) and v >= DCGM_BLANK_MIN:
        return None
    return v


def parse_prom(text: str) -> list[PromSample]:
    """Prometheus text format 0.0.4. Comments and HELP/TYPE lines are skipped; any other unreadable line raises."""
    out = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _SAMPLE.match(line)
        if not m:
            raise ValueError(f"line {lineno}: not a sample line: {line!r}")
        labels = _labels(m.group("labels"), lineno) if m.group("labels") is not None else {}
        out.append(PromSample(m.group("name"), labels, _value(m.group("value"), lineno)))
    return out


def series_key(name: str, gpu: str) -> str:
    return f'{name}{{gpu="{gpu}"}}'


def _split_key(key: str) -> tuple[str, str]:
    m = re.fullmatch(r'(?P<name>[^{]+)\{gpu="(?P<gpu>[^"]*)"\}', key)
    if not m:
        raise ValueError(f"bad series key {key!r}")
    return m.group("name"), m.group("gpu")


def _sim_from_values(values: dict[tuple[str, str], float | None]) -> dict[tuple[str, str], float]:
    """(real name, gpu) -> value  to  (simulated name, gpu) -> value in the simulator's units. Newest name wins."""
    out: dict[tuple[str, str], float] = {}
    gpus = {g for _, g in values}
    for sim, sources in METRIC_MAP.items():
        for gpu in gpus:
            for src in sources:
                v = values.get((src.name, gpu))
                if v is not None:
                    out[(sim, gpu)] = v * src.scale
                    break
    return out


def to_sim_units(samples: list[PromSample]) -> dict[tuple[str, str], float]:
    return _sim_from_values({(s.name, s.labels.get("gpu", "")): s.value for s in samples})


def classify(real_names) -> dict[str, list[str]]:
    """Real DCGM metric names: mapped onto a simulated metric, or real-only."""
    names = sorted(set(real_names))
    return {"mapped": [n for n in names if n in _REAL_TO_SIM], "real_only": [n for n in names if n not in _REAL_TO_SIM]}


def simulated_label_names() -> set[str]:
    node = simgpu.SimGpuNode("n", 1, "m", 2)
    return {k for s in simgpu.samples([node], []) for k in s.labels}


# Real label -> the simulator's name for the same thing. Exporter 4.8.3 renamed `Hostname` to `hostname`
# (dcgm-exporter release 4.6.0-4.8.3, PR #655; 4.10.0 internal/pkg/metriclabels/labels.go).
REAL_LABEL_ALIASES = {"hostname": "Hostname"}


def label_comparison(real: set[str]) -> dict:
    sim = simulated_label_names()
    aliases = {r: s for r, s in REAL_LABEL_ALIASES.items() if r in real}
    norm = {aliases.get(x, x) for x in real}
    return {"shared": sorted(sim & norm), "simulated_only": sorted(sim - norm), "real_only": sorted(norm - sim),
            "aliases": aliases}


def predict(model: str, capacity_mib: int, holding: bool) -> dict[str, float]:
    """What the simulated exporter reports for one GPU of this model and memory: free, or held by one pod with no
    annotations (its defaults). Computed by gcs.simgpu itself, never re-implemented here."""
    node = simgpu.SimGpuNode("realvm", 1, model, capacity_mib)
    claims = [simgpu.PodClaim("job", "realvm", "job", "realvm", 1, "0", None, None)] if holding else []
    return {s.name: s.value for s in simgpu.samples([node], claims)}


# ---- capture (runs on the VM) ---------------------------------------------------------------------------------

def _fetch(url: str, timeout: float = 5.0) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read().decode()


def capture(url: str, out_dir: Path, interval_s: float = 1.0, *, stop_file: Path | None = None,
            max_scrapes: int | None = None, clock=time.time, sleep=time.sleep, fetch=_fetch) -> int:
    """Scrape the exporter every interval_s until stop_file exists (or max_scrapes). One JSON line per scrape:
    wall_s, ok, values (series key -> value, DCGM metrics only; blanks as null), error. Failed scrapes are written
    as failures, never filled. Labels are kept once per series in dcgm-labels.json; the first good scrape's raw text
    in dcgm-first-scrape.prom."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    labels: dict[str, dict[str, str]] = {}
    labels_file = out_dir / "dcgm-labels.json"
    first = out_dir / "dcgm-first-scrape.prom"
    n = 0
    with (out_dir / "dcgm.jsonl").open("a") as f:
        while (max_scrapes is None or n < max_scrapes) and not (stop_file and Path(stop_file).exists()):
            wall = clock()
            row: dict = {"wall_s": wall, "ok": False, "values": {}}
            try:
                text = fetch(url)
                samples = [s for s in parse_prom(text) if s.name.startswith("DCGM_")]
                row["values"] = {series_key(s.name, s.labels.get("gpu", "")): s.value for s in samples}
                row["ok"] = True
                new = {series_key(s.name, s.labels.get("gpu", "")): s.labels for s in samples}
                if any(k not in labels for k in new):
                    labels.update(new)
                    labels_file.write_text(json.dumps(labels, indent=1, sort_keys=True) + "\n")
                if not first.exists():
                    first.write_text(text)
            except (OSError, ValueError, urllib.error.URLError) as exc:
                row["error"] = repr(exc)[:300]
            f.write(json.dumps(row) + "\n")
            f.flush()
            n += 1
            sleep(interval_s)
    return n


# ---- comparison -----------------------------------------------------------------------------------------------

def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def _windows(phases: dict[str, dict]) -> list[tuple[str, list[str], float, float, bool]]:
    """(window, phases, start, end, holding) in session order."""
    for need in ("train", "infer-load", "infer"):
        if need not in phases:
            raise ValueError(f"phases.jsonl has no {need!r} phase")
    tr, il, inf = phases["train"], phases["infer-load"], phases["infer"]
    out = []
    for name in ("idle-start", "train", "idle-gap", "infer", "idle-end"):
        if name.startswith("idle"):
            if name in phases:
                out.append((name, [name], phases[name]["start_wall_s"], phases[name]["end_wall_s"], False))
        elif name == "train":
            out.append(("train-whole", ["train"], tr["start_wall_s"], tr["end_wall_s"], True))
            out.append(("train-steady", ["train"], tr["start_wall_s"] + STEADY_TRAIN_SKIP_S, tr["end_wall_s"], True))
        else:
            out.append(("infer-whole", ["infer-load", "infer"], il["start_wall_s"], inf["end_wall_s"], True))
            out.append(("infer-steady", ["infer"], inf["start_wall_s"], inf["end_wall_s"], True))
    return out


def _stats(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0, "mean": None, "p50": None, "p95": None, "min": None, "max": None}
    return {"n": len(xs), "mean": round(sum(xs) / len(xs), 6), "p50": round(percentile(xs, 0.5), 6),
            "p95": round(percentile(xs, 0.95), 6), "min": round(min(xs), 6), "max": round(max(xs), 6)}


def compare(run_dir: Path) -> dict:
    run_dir = Path(run_dir)
    meta = json.loads((run_dir / "run.json").read_text())
    if meta.get("simulated") is not False:
        raise ValueError("run.json does not say simulated: false; only a real run is compared")
    phases = {p["phase"]: p for p in _read_jsonl(run_dir / "phases.jsonl")}
    scrapes = _read_jsonl(run_dir / "dcgm.jsonl")
    labels: dict[str, dict] = json.loads((run_dir / "dcgm-labels.json").read_text())
    gpus = sorted({_split_key(k)[1] for k in labels})
    if len(gpus) != 1:
        raise ValueError(f"expected one GPU, found {gpus}")
    gpu = gpus[0]
    per_scrape = []
    for s in scrapes:
        vals = {_split_key(k): v for k, v in s["values"].items()} if s["ok"] else {}
        per_scrape.append((s["wall_s"], s["ok"], _sim_from_values(vals), vals))
    if not any((UTIL, gpu) in sim for _, ok, sim, _ in per_scrape if ok):
        raise ValueError("no GPU utilisation metric in the capture (neither naming scheme)")
    model = next((lab.get("modelName") for lab in labels.values() if lab.get("modelName")), "unknown")
    capacity = None
    for _, ok, sim, vals in per_scrape:
        if not ok:
            continue
        if vals.get(("DCGM_FI_DEV_FB_CAPACITY_BYTES", gpu)) is not None:
            capacity = round(vals[("DCGM_FI_DEV_FB_CAPACITY_BYTES", gpu)] / MIB)
        elif (FB_USED, gpu) in sim and (FB_FREE, gpu) in sim:
            reserved = vals.get(("DCGM_FI_DEV_FB_RESERVED_BYTES", gpu))
            reserved_mib = reserved / MIB if reserved is not None else (vals.get(("DCGM_FI_DEV_FB_RESERVED", gpu)) or 0)
            capacity = round(sim[(FB_USED, gpu)] + sim[(FB_FREE, gpu)] + reserved_mib)
        if capacity:
            break
    if not capacity:
        raise ValueError("cannot tell the GPU's framebuffer capacity from the capture")

    windows = []
    for name, names, start, end, holding in _windows(phases):
        inside = [x for x in per_scrape if start <= x[0] < end]
        ok = [x for x in inside if x[1]]
        pred = predict(model, capacity, holding)
        metrics = {}
        for sim_name, sources in METRIC_MAP.items():
            xs = [x[2][(sim_name, gpu)] for x in ok if (sim_name, gpu) in x[2]]
            src = next((s.name for s in sources if any((s.name, gpu) in x[3] for x in ok)), None)
            tol = UTIL_TOLERANCE_PTS if sim_name == UTIL else capacity * MEM_TOLERANCE_SHARE
            st = _stats(xs)
            metrics[sim_name] = {
                "unit": UNITS[sim_name], "real_source": src, "real": st, "simulated": pred[sim_name],
                "real_minus_simulated": None if st["mean"] is None else round(st["mean"] - pred[sim_name], 6),
                "tolerance": tol,
                "share_within_tolerance": (round(sum(abs(v - pred[sim_name]) <= tol for v in xs) / len(xs), 6)
                                           if xs else None)}
        windows.append({"window": name, "phases": names, "start_wall_s": start, "end_wall_s": end,
                        "holding": holding, "n_scrapes": len(ok), "n_failed": len(inside) - len(ok),
                        "metrics": metrics,
                        "gpu_allocated": {"simulated": pred["gcs_simulated_gpu_allocated"],
                                          "real": NO_REAL_COUNTERPART["gcs_simulated_gpu_allocated"]}})
    real_names = sorted({_split_key(k)[0] for k in labels})
    real_label_names = set().union(*(set(v) for v in labels.values()))
    n_ok = sum(1 for s in scrapes if s["ok"])
    return {
        "run_id": meta.get("run_id", run_dir.name), "simulated": False, "prediction_simulated": True,
        "descriptive": True, "threshold": None,
        "note": "Real DCGM metrics from one rented GPU beside what the SIMULATED exporter (gcs.simgpu) reports for "
                "the same jobs with its defaults. Descriptive: the prereg sets no threshold for the real run.",
        "gpu": {"modelName": model, "capacity_mib": capacity},
        "metric_map": [{"simulated": sim, "unit": UNITS[sim], "real": [s.name for s in srcs]}
                       for sim, srcs in METRIC_MAP.items()],
        "no_real_counterpart": NO_REAL_COUNTERPART,
        "real_only": classify(real_names)["real_only"],
        "labels": label_comparison(real_label_names),
        "scrapes": {"total": len(scrapes), "ok": n_ok, "failed": len(scrapes) - n_ok},
        "windows": windows,
    }


RUNINFO_FLOATS = ("hourly_usd",)


def runinfo(out_dir: Path, pairs: list[str]) -> dict:
    """Write <out>/run.json from KEY=VALUE pairs read on the VM. Always simulated: false and synthetic_workload: true
    (the hardware is real, the two jobs are synthetic load)."""
    meta: dict = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not re.fullmatch(r"[a-z][a-z0-9_]*", key):
            raise ValueError(f"not KEY=VALUE: {pair!r}")
        meta[key] = float(value) if key in RUNINFO_FLOATS else value.strip()
    meta.update({"simulated": False, "synthetic_workload": True})
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    (Path(out_dir) / "run.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
    return meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m gcs.realvm", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("capture", help="scrape the DCGM exporter once a second into <out>/dcgm.jsonl")
    c.add_argument("--url", default="http://127.0.0.1:9400/metrics")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--interval-s", type=float, default=1.0)
    c.add_argument("--stop-file", type=Path, required=True)
    r = sub.add_parser("runinfo", help="write <out>/run.json from KEY=VALUE pairs")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("pairs", nargs="+")
    k = sub.add_parser("compare", help="write <run>/comparison.json (or --check it)")
    k.add_argument("--run", type=Path, required=True)
    k.add_argument("--check", action="store_true", help="exit 1 if the committed comparison.json differs")
    args = ap.parse_args(argv)
    if args.cmd == "capture":
        n = capture(args.url, args.out, args.interval_s, stop_file=args.stop_file)
        print(f"realvm: {n} scrapes written to {args.out / 'dcgm.jsonl'}", flush=True)
        return 0
    if args.cmd == "runinfo":
        runinfo(args.out, args.pairs)
        print(f"realvm: wrote {args.out / 'run.json'}")
        return 0
    result = json.loads(json.dumps(compare(args.run)))
    target = args.run / "comparison.json"
    if args.check:
        same = target.is_file() and json.loads(target.read_text()) == result
        print(f"realvm: {target} {'matches' if same else 'DIFFERS from'} a fresh comparison")
        return 0 if same else 1
    target.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    print(f"realvm: wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
