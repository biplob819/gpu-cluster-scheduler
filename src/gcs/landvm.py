"""Land the paid real-VM session's results (N5.1, runbook README step 8).

README step 6 copies the session back from the VM into the fresh folder the launch check made: the run folder
(`realvm-<provider>-<instance>-<time>/`) and `step0-safeguard.txt`, beside `launch-check.yaml`, the cloud's own record
of the VM the launch check saved there (D-26). This tool takes that folder (or a tar or zip of it) and:

1. treats it as UNTRUSTED data: it is copied into a fresh temporary folder first, refusing absolute paths, `..`,
   symlinks and hard links, special files, odd names, duplicates, anything over the size limits, and any layout other
   than the one above. Nothing in it is ever executed or imported; this module has no way to run anything;
2. checks it against everything the GC-05 contract test and the runbook README read (the D-17 pins, the vendors'
   success output, the renamed ratio and byte metrics, the synthetic workloads, the instance type, the session times,
   the auto-shutdown evidence, and the launch record: machine type, zone, on demand, the 4 h DELETE cap, no restart,
   Secure Boot off, its creation time against START, and the VM's own machine type and zone against it) and prints
   PASS, or every problem it finds;
3. lands it: a passing session in `results/real-vm/<run_id>/`, where the contract test looks; a failed or partial one
   in `results/real-vm/not-passing/<run_id>/` with a LANDING.json label (results are published pass or fail, and the
   contract test must not go red on them). The launch record lands only as `launch-check.json`, its checked fields
   with the project id removed (gcloud's URLs carry it; the repo is public). It never overwrites a session; the same
   session again changes nothing;
4. drafts the `docs/compute-log.md` row and the cost against the plan, the session cap and the repo cap, and prints
   the exact next commands. It never commits, pushes, tags, edits the catalog or the compute log, or runs git.

    python -m gcs.landvm --input <folder|.tgz|.zip> --start <UTC> [--end <UTC>]      (make land-vm DIR= START= END=)

Exit 0: PASS and landed. 1: landed, not passing. 2: refused (nothing landed).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

from gcs import realvm

ROOT = Path(__file__).resolve().parents[2]
NODE = "N5.1"

# ---- what D-25 decided (the owner moved D-16's AWS session to Google Cloud): the session, its price, and the three
# lines the cost is held against. Prices from Google's own pricing pages, fetched 2026-12-08 (runbook/README.md).
PROVIDER = "gcp"
INSTANCE_TYPE = "g2-standard-4"
REGION = "us-central1"
GPU_MODEL = "L4"  # the same GPU as D-16's plan, so the simulated-L4 comparison stays like for like
HOURLY_USD = 0.7068  # D-25: g2-standard-4 on demand in us-central1, the L4 included ($0.706832276/h listed)
DISK_USD_H = 0.0137  # D-25: 100 GiB pd-balanced boot disk ($0.000136986 per GiB-hour)
IPV4_USD_H = 0.005  # D-25: one ephemeral external IPv4 address in use on a standard VM
ALL_IN_USD_H = HOURLY_USD + DISK_USD_H + IPV4_USD_H
PLAN_USD = 1.81  # D-25: about 2.5 h
SESSION_CAP_USD = 2.90  # D-25: the 4 h --max-run-duration after which Compute Engine deletes the VM
REPO_CAP_USD = 10.0  # the PRD's cap for this repo (the GC-05 contract test checks the same number)


@dataclass(frozen=True)
class Region:
    """One region a session may run in (D-27), with ITS prices, read from Google's pricing pages on 2026-12-08."""
    zones: tuple[str, ...]  # the zones that offer g2-standard-4 (read-only machine-types check, 2026-12-08)
    listed_usd: float  # g2-standard-4 on demand, the L4 included, $/h as listed
    disk_usd_gib_month: float  # pd-balanced, $/GiB-month (Google bills a month as 730 h)

    @property
    def hourly_usd(self) -> float:
        return round(self.listed_usd, 4)

    @property
    def disk_usd_h(self) -> float:
        return round(self.disk_usd_gib_month / 730 * 100, 4)  # the 100 GiB boot disk

    @property
    def all_in_usd_h(self) -> float:
        return self.hourly_usd + self.disk_usd_h + IPV4_USD_H  # IPv4 is $0.005/h in every region

    @property
    def plan_usd(self) -> float:
        return round(2.5 * self.all_in_usd_h, 2)

    @property
    def cap_usd(self) -> float:
        return round(MAX_RUN_S / 3600 * self.all_in_usd_h, 2)


# D-27 (engineering manager, 2026-12-08): us-central1 first, then these fallbacks in this order (cheapest all-in first;
# us-east1 before us-west1 at the same price). Each is costed at its own price; the zone must be one of its own.
REGIONS = {
    "us-central1": Region(("us-central1-a", "us-central1-b", "us-central1-c"), 0.706832276, 0.10),
    "us-east4": Region(("us-east4-a", "us-east4-c"), 0.704517824, 0.11),
    "us-east1": Region(("us-east1-b", "us-east1-c", "us-east1-d"), 0.706832276, 0.10),
    "us-west1": Region(("us-west1-a", "us-west1-b", "us-west1-c"), 0.706832276, 0.10),
}
REGION_ORDER = tuple(REGIONS)
ALL_ZONES = tuple(z for r in REGIONS.values() for z in r.zones)
MAX_RUN_S = 14400  # D-25: --max-run-duration=4h, counted from when the VM entered RUNNING
# The cap counts from RUNNING, a few seconds after creationTimestamp (START), deletion "can take up to 30 seconds
# longer", and END is read off a clock: a session up to 5 min past 4 h is the cap working, not failing.
CAP_SLACK_S = 300.0
# A paid session that produced no run folder (lost before step 6, say) is still logged: its run id is
# realvm-gcp-g2-standard-4-<launch UTC stamp>-nolanding. Every cap sum counts each compute-log row whose run id
# starts realvm- (this one included); the run id is what keeps a row from being counted twice.
NOLANDING_SUFFIX = "-nolanding"

# ---- the shape of what step 6 copies back -------------------------------------------------------------------------
STEP0_FILE = "step0-safeguard.txt"
LAUNCH_FILE = "launch-check.yaml"  # D-26: `gcloud compute instances describe ... --format=yaml(...)`, from the laptop
LAUNCH_JSON = "launch-check.json"  # what lands of it: the checked fields, basenames only, no project id
LAUNCH_ZONES = ("us-central1-a", "us-central1-b", "us-central1-c")  # the us-central1 zones that offer G2 (L4)
LAUNCH_MAX_BYTES = 64 * 1024  # the real record is well under 2 KiB
LAUNCH_MAX_DEPTH = 4  # its deepest field is resourceStatus.scheduling.terminationTimestamp (3)
# realvm-<provider>-<instance>-<UTC stamp>; GCP instance names have hyphens (g2-standard-4)
RUN_DIR_RE = re.compile(r"realvm-[a-z0-9]+-[a-z0-9]+(?:[.-][a-z0-9]+)*-\d{8}T\d{6}Z")
ALLOWED_RUN_FILES = frozenset({"comparison.json", "dcgm-first-scrape.prom", "dcgm-labels.json", "dcgm.jsonl",
                               "ibench.log", "phases.jsonl", "run.json", "runbook-check.txt", "train.log",
                               ".capture-stop"})  # .capture-stop is the stop flag 05-workloads.sh leaves behind
ALLOWED_RUN_DIRS = frozenset({"ibench"})
REQUIRED_RUN_FILES = frozenset(ALLOWED_RUN_FILES - {".capture-stop"})
REQUIRED_RUN_DIRS = frozenset({"ibench"})
REQUIRED_PHASES = ("idle-start", "train", "idle-gap", "infer-load", "infer", "idle-end")
JOB_PHASES = ("train", "infer")

# What the contract test and the runbook read (kept equal to them by tests/test_n51_land.py).
MIN_COVERAGE = 0.9  # ok scrapes per job phase, as a share of its seconds
RENAMED_METRICS = ("DCGM_FI_DEV_GPU_UTIL_RATIO", "DCGM_FI_DEV_FB_USED_BYTES", "DCGM_FI_DEV_FB_FREE_BYTES")
OLD_METRICS = ("DCGM_FI_DEV_GPU_UTIL", "DCGM_FI_DEV_FB_USED", "DCGM_FI_DEV_FB_FREE")  # percent and MiB, before 4.9.0
MIN_FB_USED_BYTES = 64 * 2**20  # a real job on the GPU uses more; MiB counts for a 24 GB card never reach it
RUNBOOK_CHECKS = ("nvidia-smi", "cuda-samples", "gpu-container", "dcgm-exporter")
DEVICEQUERY_OK = "Result = PASS"  # deviceQuery.cpp line 331 at the pinned tag (L-11)
VECTORADD_OK = "Unified Memory: CPU and GPU answers match"  # vectorAdd.cu line 128 at the pinned tag (L-11)
ALL_PASSED = "ALL 4 CHECKS PASSED"
STEP0_KEYS = ("deadline", "now", "USEC", "MODE")
CLOCK_SLACK_S = 60.0  # the owner reads launch and termination times off a console, to the minute
DEADLINE_SLACK_S = 600.0


@dataclass(frozen=True)
class Limits:
    max_total_bytes: int
    max_file_bytes: int
    max_files: int
    max_depth: int
    max_archive_bytes: int


LIMITS = Limits(max_total_bytes=256 * 2**20, max_file_bytes=128 * 2**20, max_files=5000, max_depth=8,
                max_archive_bytes=256 * 2**20)
NAME_RE = re.compile(r"[A-Za-z0-9._+=@-]{1,100}")
CHUNK = 1 << 20


class Refused(Exception):
    """The input was refused (or the request was unusable): nothing was landed."""


# ---- stage: copy untrusted input into a fresh folder ------------------------------------------------------------

def _components(raw: str, limits: Limits) -> tuple[str, ...]:
    """The path components of one entry name, or Refused. The root entry ('.' or './') has none."""
    if raw.startswith("/"):
        raise Refused(f"{raw!r}: absolute path")
    while raw.startswith("./"):
        raw = raw[2:]
    raw = raw.rstrip("/")
    if raw in ("", "."):
        return ()
    parts = tuple(raw.split("/"))
    if ".." in parts:
        raise Refused(f"{raw!r}: parent-directory component")
    for p in parts:
        if not NAME_RE.fullmatch(p) or p == ".":
            raise Refused(f"{raw!r}: unsafe name (only letters, digits and . _ + = @ - are allowed)")
    if len(parts) > limits.max_depth:
        raise Refused(f"{raw!r}: too deep (more than {limits.max_depth} levels)")
    return parts


class _Stager:
    """Writes vetted entries into `dest`; tracks names, counts and sizes against the limits."""

    def __init__(self, dest: Path, limits: Limits):
        self.dest, self.limits = dest, limits
        self.kinds: dict[str, str] = {}  # lower-cased path -> "f" | "d"
        self.explicit: set[str] = set()
        self.files = 0
        self.bytes = 0
        dest.mkdir(mode=0o755)

    def _claim(self, parts: tuple[str, ...], kind: str, name: str) -> None:
        key = "/".join(parts).lower()
        for i in range(1, len(parts)):  # the folders above it
            up = "/".join(parts[:i]).lower()
            if self.kinds.get(up) == "f":
                raise Refused(f"unexpected layout: {name!r} is inside a file")
            self.kinds.setdefault(up, "d")
        if key in self.explicit or (key in self.kinds and kind == "f"):  # a file over a folder, or listed twice
            raise Refused(f"{name!r}: duplicate entry (names are compared without case)")
        self.kinds[key] = kind
        self.explicit.add(key)
        if len(self.explicit) > self.limits.max_files:
            raise Refused(f"too many files (more than {self.limits.max_files})")

    def add_dir(self, parts: tuple[str, ...], name: str) -> None:
        if not parts:
            return
        self._claim(parts, "d", name)
        (self.dest.joinpath(*parts)).mkdir(mode=0o755, parents=True, exist_ok=True)

    def add_file(self, parts: tuple[str, ...], name: str, chunks) -> None:
        if not parts:
            raise Refused(f"{name!r}: unexpected layout (a file at the top)")
        self._claim(parts, "f", name)
        target = self.dest.joinpath(*parts)
        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        size = 0
        with open(target, "xb") as out:
            for chunk in chunks:
                size += len(chunk)
                self.bytes += len(chunk)
                if size > self.limits.max_file_bytes:
                    raise Refused(f"{name!r}: {size} bytes so far exceeds the limit of {self.limits.max_file_bytes} "
                                  "bytes per file")
                if self.bytes > self.limits.max_total_bytes:
                    raise Refused(f"total size exceeds the limit of {self.limits.max_total_bytes} bytes")
                out.write(chunk)
        os.chmod(target, 0o644)  # nothing from the input keeps an execute bit
        self.files += 1


def _read(fh):
    while True:
        chunk = fh.read(CHUNK)
        if not chunk:
            return
        yield chunk


def _stage_folder(src: Path, st: _Stager) -> None:
    def walk(folder: Path, parts: tuple[str, ...]) -> None:
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: e.name)
        for e in entries:
            sub = parts + (e.name,)
            name = "/".join(sub)
            _components(name, st.limits)
            mode = os.lstat(e.path).st_mode
            if stat.S_ISLNK(mode):
                raise Refused(f"{name!r}: is a symlink")
            if stat.S_ISDIR(mode):
                st.add_dir(sub, name)
                walk(Path(e.path), sub)
            elif stat.S_ISREG(mode):
                try:  # the entry may have been swapped for a link or a fifo since the lstat above
                    fd = os.open(e.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                except OSError as exc:
                    raise Refused(f"{name!r}: cannot be opened safely ({exc.strerror})") from None
                with os.fdopen(fd, "rb") as fh:
                    if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                        raise Refused(f"{name!r}: is a device, fifo or other special file")
                    st.add_file(sub, name, _read(fh))
            else:
                raise Refused(f"{name!r}: is a device, fifo or other special file")
    walk(src, ())


def _stage_tar(src: Path, st: _Stager) -> None:
    with tarfile.open(src, "r:*") as tar:
        for m in tar:
            parts = _components(m.name, st.limits)
            if m.type == tarfile.DIRTYPE:
                st.add_dir(parts, m.name)
            elif m.type in (tarfile.REGTYPE, tarfile.AREGTYPE):
                st.add_file(parts, m.name, _read(tar.extractfile(m)))
            elif m.type in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                raise Refused(f"{m.name!r}: is a symlink or hard link")
            else:
                raise Refused(f"{m.name!r}: is a device, fifo or other special file")


def _stage_zip(src: Path, st: _Stager) -> None:
    with zipfile.ZipFile(src) as z:
        for info in z.infolist():
            parts = _components(info.filename, st.limits)
            if info.flag_bits & 0x1:
                raise Refused(f"{info.filename!r}: encrypted member")
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise Refused(f"{info.filename!r}: is a symlink")
            if info.is_dir():
                st.add_dir(parts, info.filename)
            elif stat.S_IFMT(mode) not in (0, stat.S_IFREG):  # no type bits: a plain file from writestr
                raise Refused(f"{info.filename!r}: is a device, fifo or other special file")
            else:
                with z.open(info) as fh:
                    st.add_file(parts, info.filename, _read(fh))


def stage(source: Path, dest: Path, limits: Limits = LIMITS) -> tuple[int, int, str]:
    """Copy `source` (a folder, tar or zip) into the new folder `dest`. Returns (files, bytes, kind)."""
    source = Path(source)
    if os.path.islink(source):
        raise Refused(f"{source} is a symlink; give the folder or archive itself")
    st = _Stager(dest, limits)
    try:
        if source.is_dir():
            _stage_folder(source, st)
            return st.files, st.bytes, "folder"
        if not source.is_file():
            raise Refused(f"{source} is not a folder or an archive (not found)")
        if source.stat().st_size > limits.max_archive_bytes:
            raise Refused(f"{source}: archive is {source.stat().st_size} bytes, over the archive limit of "
                          f"{limits.max_archive_bytes}")
        with open(source, "rb") as fh:
            head = fh.read(512)
        if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
            _stage_zip(source, st)
            return st.files, st.bytes, "zip"
        if head[:2] == b"\x1f\x8b" or head[:3] == b"BZh" or head[:6] == b"\xfd7zXZ\x00" or head[257:262] == b"ustar":
            _stage_tar(source, st)
            return st.files, st.bytes, "tar"
        raise Refused(f"{source} is not a folder, a tar archive or a zip archive")
    except (tarfile.TarError, zipfile.BadZipFile, EOFError, zlib.error, lzma.LZMAError, UnicodeError) as exc:
        raise Refused(f"cannot read archive {source}: {type(exc).__name__}: {str(exc)[:100]}") from None


def check_layout(staged: Path) -> tuple[str, bool, bool]:
    """The staged folder must hold exactly one run folder, optionally step0-safeguard.txt and launch-check.yaml, and
    nothing else; the run folder only what 05-workloads.sh writes. Returns (run folder name, step-0 file present,
    launch record present). A missing file is a problem for validate, not a refusal: the session still lands."""
    top = sorted(os.listdir(staged))
    if "run.json" in top:
        raise Refused("unexpected layout: this is the run folder itself; give the folder that holds the run folder "
                      f"and {STEP0_FILE} (README step 6)")
    runs = [n for n in top if RUN_DIR_RE.fullmatch(n) and (staged / n).is_dir()]
    if len(runs) != 1:
        raise Refused(f"unexpected layout: expected exactly one run folder (realvm-<provider>-<instance>-<time>), "
                      f"found {len(runs)} in {top}")
    extra = [n for n in top if n not in (runs[0], STEP0_FILE, LAUNCH_FILE)]
    if extra:
        raise Refused(f"unexpected layout: unexpected top-level entries {extra}")
    for name in (STEP0_FILE, LAUNCH_FILE):
        if name in top and not (staged / name).is_file():
            raise Refused(f"unexpected layout: {name} is not a file")
    for entry in sorted((staged / runs[0]).iterdir()):
        ok = ALLOWED_RUN_DIRS if entry.is_dir() else ALLOWED_RUN_FILES
        if entry.name not in ok:
            raise Refused(f"unexpected layout: {runs[0]}/{entry.name} is not something the runbook writes")
    return runs[0], STEP0_FILE in top, LAUNCH_FILE in top


# ---- validate: everything the contract test and the README read ----------------------------------------------------

def load_pins(root: Path) -> dict[str, str]:
    out = {}
    for line in (Path(root) / "runbook" / "versions.env").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k] = v
    return out


def _is_num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _wrong(key: str, value, want) -> str:
    return f"run.json {key}={value!r}, expected {want!r}"


def _cuda_ok(v, pins, run_name, meta=None):
    return None if re.search(rf"release {re.escape(pins['GCS_CUDA_RELEASE'])}(?![0-9])", str(v)) \
        else _wrong("cuda_version", v, f"release {pins['GCS_CUDA_RELEASE']}")


def _eq(key: str, want_fn):
    def check(v, pins, run_name, meta=None):
        want = want_fn(pins, run_name)
        return None if v == want and type(v) is type(want) else _wrong(key, v, want)
    return check


def region_of(meta: dict | None) -> str | None:
    """run.json's region if it is a D-27 region, else None (never raises on a hostile value)."""
    r = (meta or {}).get("region")
    return r if isinstance(r, str) and r in REGIONS else None


def _region(v, pins, run_name, meta=None):
    fallbacks = ", ".join(r for r in REGION_ORDER if r != REGION)
    return None if isinstance(v, str) and v in REGIONS else \
        _wrong("region", v, f"{REGION} (or a D-27 fallback: {fallbacks})")


def _hourly(v, pins, run_name, meta=None):
    name = region_of(meta)
    want = REGIONS[name].hourly_usd if name else HOURLY_USD
    label = f"{want} (D-25)" if name is None else f"{want} ({'D-25' if name == REGION else 'D-27'}, {name})"
    return None if _is_num(v) and abs(v - want) < 1e-9 else _wrong("hourly_usd", v, label)


def _repo_digest(v, pins, run_name, meta=None):
    want = "@" + pins["GCS_DCGM_EXPORTER_DIGEST"]
    return None if isinstance(v, str) and v.endswith(want) else _wrong("exporter_repo_digest", v, f"...{want}")


def _gpu(v, pins, run_name, meta=None):
    return None if isinstance(v, str) and GPU_MODEL in v else _wrong("gpu_name", v, f"an {GPU_MODEL}")


def _zone(v, pins, run_name, meta=None):
    name = region_of(meta)
    zones = REGIONS[name].zones if name else ALL_ZONES
    where = f" ({name})" if name else " (a D-27 zone)"
    return None if isinstance(v, str) and v in zones else _wrong("gce_zone", v, f"one of {', '.join(zones)}{where}")


def _sha(v, pins, run_name, meta=None):
    return None if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{7,40}", v) else _wrong("code_sha", v, "a git sha")


RUN_JSON_CHECKS = {
    "driver_version": _eq("driver_version", lambda p, n: p["GCS_DRIVER_VERSION"]),
    "cuda_version": _cuda_ok,
    "container_toolkit_version": _eq("container_toolkit_version", lambda p, n: p["GCS_NCT_VERSION"].split("-")[0]),
    "exporter_image": _eq("exporter_image", lambda p, n: p["GCS_DCGM_EXPORTER_IMAGE"]),
    "exporter_digest": _eq("exporter_digest", lambda p, n: p["GCS_DCGM_EXPORTER_DIGEST"]),
    "exporter_repo_digest": _repo_digest,
    "instance_type": _eq("instance_type", lambda p, n: INSTANCE_TYPE),
    "provider": _eq("provider", lambda p, n: PROVIDER),
    "region": _region,
    "gpu_name": _gpu,
    "hourly_usd": _hourly,
    "simulated": _eq("simulated", lambda p, n: False),
    "synthetic_workload": _eq("synthetic_workload", lambda p, n: True),
    "run_id": _eq("run_id", lambda p, n: n),
    "code_sha": _sha,
    # D-26: what the VM's own metadata server said (05-workloads.sh), cross-checked against the launch record too
    "gce_machine_type": _eq("gce_machine_type", lambda p, n: INSTANCE_TYPE),
    "gce_zone": _zone,
}


def check_run_json(run: Path, pins: dict) -> list[str]:
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    if not isinstance(meta, dict):
        return ["run.json is not a JSON object"]
    problems = []
    for key, check in RUN_JSON_CHECKS.items():
        if key not in meta:
            problems.append(f"run.json {key} is missing")
            continue
        bad = check(meta[key], pins, run.name, meta)
        if bad:
            problems.append(bad)
    return problems


def _phase_spans(run: Path) -> tuple[list[str], dict[str, tuple[float, float]]]:
    problems, spans, order = [], {}, []
    for line in (run / "phases.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        name, a, b = row["phase"], float(row["start_wall_s"]), float(row["end_wall_s"])
        if name in spans:
            problems.append(f"phases.jsonl lists {name!r} more than once")
            continue
        spans[name] = (a, b)
        order.append(name)
        if b <= a:
            problems.append(f"phases.jsonl {name!r} ends before it starts")
    problems += [f"phases.jsonl has no {name!r} phase" for name in REQUIRED_PHASES if name not in spans]
    present = [n for n in REQUIRED_PHASES if n in spans]
    if [n for n in order if n in REQUIRED_PHASES] != present:
        problems.append(f"phases.jsonl lists the phases out of order: {order}")
    for prev, nxt in pairwise(present):
        if spans[nxt][0] < spans[prev][1] - 1:
            problems.append(f"phases.jsonl phases overlap: {nxt!r} starts before {prev!r} ends")
    return problems, spans


def _series_name(key: str) -> str:
    return key.split("{", 1)[0]


def check_capture(run: Path, spans: dict) -> list[str]:
    problems = []
    scrapes = [json.loads(x) for x in (run / "dcgm.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    ok = [s for s in scrapes if s["ok"]]
    seen = {_series_name(k) for s in ok for k in s["values"]}
    for old, new in zip(OLD_METRICS, RENAMED_METRICS):
        if old in seen:
            problems.append(f"dcgm.jsonl carries the old-unit metric {old}; exporter 4.9.0+ names are {new}")
    util_max = max((v for s in ok for k, v in s["values"].items()
                    if _series_name(k) == "DCGM_FI_DEV_GPU_UTIL_RATIO" and _is_num(v)), default=None)
    if util_max is not None and util_max > 1.0001:
        problems.append(f"dcgm.jsonl DCGM_FI_DEV_GPU_UTIL_RATIO reaches {util_max:g}: a 0-1 ratio is expected, "
                        "this looks like a percent")
    used_max = max((v for s in ok for k, v in s["values"].items()
                    if _series_name(k) == "DCGM_FI_DEV_FB_USED_BYTES" and _is_num(v)), default=None)
    if used_max is not None and used_max < MIN_FB_USED_BYTES:
        problems.append(f"dcgm.jsonl DCGM_FI_DEV_FB_USED_BYTES never exceeds {used_max:g}: these look like MiB, "
                        "not bytes")
    for name in JOB_PHASES:
        if name not in spans:
            continue
        a, b = spans[name]
        have = [s for s in ok if a <= s["wall_s"] < b
                and any(_series_name(k) == RENAMED_METRICS[0] for k in s["values"])
                and any(_series_name(k) == RENAMED_METRICS[1] for k in s["values"])]
        secs = b - a
        if len(have) < MIN_COVERAGE * secs:
            problems.append(f"DCGM capture covers {len(have)} of {secs:.0f} s of the {name} phase")
    return problems


def check_first_scrape(run: Path) -> list[str]:
    names = {s.name for s in realvm.parse_prom((run / "dcgm-first-scrape.prom").read_text(encoding="utf-8"))}
    problems = [f"dcgm-first-scrape.prom has no {n} (exporter 4.9.0+ ratio and byte names expected)"
                for n in RENAMED_METRICS if n not in names]
    problems += [f"dcgm-first-scrape.prom has {o}, the old (pre-4.9.0, percent or MiB) name of {n}"
                 for o, n in zip(OLD_METRICS, RENAMED_METRICS) if o in names]
    return problems


def check_comparison(run: Path) -> list[str]:
    try:
        fresh = json.loads(json.dumps(realvm.compare(run)))
    except (ValueError, KeyError, TypeError) as exc:
        return [f"comparison.json: a fresh comparison cannot be made from this capture: {str(exc)[:150]}"]
    try:
        have = json.loads((run / "comparison.json").read_text(encoding="utf-8"))
    except ValueError:
        return ["comparison.json is not valid JSON"]
    return [] if have == fresh else ["comparison.json differs from a fresh `python -m gcs.realvm compare`"]


def check_runbook_check(run: Path, pins: dict) -> list[str]:
    lines = [x.strip() for x in (run / "runbook-check.txt").read_text(encoding="utf-8").splitlines() if x.strip()]
    problems = [f"runbook-check.txt: {x}" for x in lines if x.startswith("FAIL ")]
    for name in RUNBOOK_CHECKS:
        got = [x for x in lines if x.startswith(f"PASS {name}:")]
        if not got:
            problems.append(f"runbook-check.txt has no PASS {name} line")
        elif name == "nvidia-smi" and f"driver {pins['GCS_DRIVER_VERSION']};" not in got[-1]:
            problems.append(f"runbook-check.txt: {got[-1]!r} does not show driver {pins['GCS_DRIVER_VERSION']}")
        elif name == "cuda-samples" and not (DEVICEQUERY_OK in got[-1] and VECTORADD_OK in got[-1]):
            problems.append(f"runbook-check.txt cuda-samples line lacks the vendor's success output "
                            f"({DEVICEQUERY_OK!r} and {VECTORADD_OK!r}): {got[-1]!r}")
    if not lines or lines[-1] != ALL_PASSED:
        problems.append(f"runbook-check.txt does not end with {ALL_PASSED!r}")
    return problems


def check_workloads(run: Path, pins: dict) -> list[str]:
    problems = []
    ended = False
    for line in (run / "train.log").read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue  # docker's own warnings share the log
        if isinstance(ev, dict) and ev.get("event") == "end" and _is_num(ev.get("steps")) and ev["steps"] > 0 \
                and _is_num(ev.get("wall_s")) and ev["wall_s"] > 0:
            ended = True
    if not ended:
        problems.append("train.log has no end event with steps > 0: the synthetic training job did not finish")
    if not (run / "ibench.log").read_text(encoding="utf-8", errors="replace").strip():
        problems.append("ibench.log is empty")
    raw = run / "ibench" / "raw"
    runs = sorted(p for p in raw.iterdir() if (p / "run.json").is_file()) if raw.is_dir() else []
    if not runs:
        problems.append("ibench has no run under raw/ (the inference load did not write results)")
    for r in runs:
        meta = json.loads((r / "run.json").read_text(encoding="utf-8"))
        for key, want in (("engine", "vllm"), ("engine_version", pins["GCS_VLLM_VERSION"]),
                          ("model", pins["GCS_VLLM_MODEL"]), ("simulated", False)):
            if meta.get(key) != want or type(meta.get(key)) is not type(want):
                problems.append(f"ibench run {r.name}: {key}={meta.get(key)!r}, expected {want!r}")
        req = r / "requests.jsonl"
        if not req.is_file():
            problems.append(f"ibench run {r.name}: requests.jsonl missing")
        elif not any(json.loads(x).get("ok") is True for x in req.read_text(encoding="utf-8").splitlines() if x.strip()):
            problems.append(f"ibench run {r.name}: no ok request in requests.jsonl")
    return problems


@dataclass
class Step0:
    blocks: list[dict]
    problems: list[str]
    warnings: list[str] = field(default_factory=list)


def check_safeguard(path: Path | None, pins: dict, start_ts: float, first_phase_ts: float | None) -> Step0:
    """The step-0 evidence: one block per run (before and after the step-1 reboot), each a `deadline=`, `now=`,
    `USEC=` and `MODE=` line (the README's step-0 command writes them)."""
    f = STEP0_FILE
    if path is None:
        return Step0([], [f"{f} missing: no evidence that the auto-shutdown was armed (README step 0)"])
    text = path.read_text(encoding="utf-8", errors="replace")
    raw: list[dict] = []
    for line in text.splitlines():
        m = re.fullmatch(r"\s*(deadline|now|USEC|MODE)=(\S*)\s*", line)
        if not m:
            continue
        if m.group(1) == "deadline":
            raw.append({})
        if raw and m.group(1) not in raw[-1]:
            raw[-1][m.group(1)] = m.group(2)
    if not raw:
        return Step0([], [f"{f} has no step-0 block (a deadline= line followed by now=, USEC= and MODE= lines)"])
    problems, blocks = [], []
    window_s = int(pins["GCS_AUTOSHUTDOWN_MIN"]) * 60
    for i, b in enumerate(raw, 1):
        missing = [k for k in STEP0_KEYS if k not in b]
        if missing:
            problems.append(f"{f} block {i}: no {', '.join(missing)} line")
            continue
        try:
            deadline, now, usec = int(b["deadline"]), int(b["now"]), int(b["USEC"])
        except ValueError:
            problems.append(f"{f} block {i}: deadline, now and USEC must be whole numbers")
            continue
        if b["MODE"] != "poweroff":
            problems.append(f"{f} block {i}: MODE={b['MODE']}, expected MODE=poweroff (a reboot does not end billing)")
        if usec / 1e6 > deadline + 1:
            problems.append(f"{f} block {i}: the power-off is scheduled {usec / 1e6 - deadline:.0f} s after the "
                            "deadline")
        blocks.append({"deadline": deadline, "now": now, "usec_s": usec / 1e6})
    if blocks:
        first, last = blocks[0], blocks[-1]
        if first["deadline"] - first["now"] > window_s + 60:
            problems.append(f"{f}: the deadline is {(first['deadline'] - first['now']) // 60} min after the first "
                            f"step-0 run, more than the {pins['GCS_AUTOSHUTDOWN_MIN']} min window")
        if len({b["deadline"] for b in blocks}) > 1:
            problems.append(f"{f}: the deadline moved between runs: {[b['deadline'] for b in blocks]}")
        if first["now"] < start_ts - CLOCK_SLACK_S:
            problems.append(f"{f}: step 0 first ran at {_iso(first['now'])}, before the launch time {_iso(start_ts)}")
        if first_phase_ts is not None and last["now"] > first_phase_ts:
            problems.append(f"{f}: the last step-0 run ({_iso(last['now'])}) is after the first measured phase began "
                            f"({_iso(first_phase_ts)}); it must be armed before measuring")
    warnings = []
    if len(raw) == 1:
        warnings.append(f"{f} records one step-0 run: the re-run after the reboot of step 1 (L-12) is not evidenced")
    return Step0(blocks, problems, warnings)


# ---- the cloud's own launch record (D-26) --------------------------------------------------------------------------
# The README's launch check prints `gcloud compute instances describe` as YAML and tees it into launch-check.yaml; it
# is read here by a small parser for exactly what gcloud prints: nested `key: value` mappings, plain, 'single' or
# "double" quoted scalars, comments and one optional `---`. Anything else (anchors, aliases, tags, lists, flow
# collections, block scalars, a second document) is a problem, never interpreted: no YAML library, nothing to run.

class _NotGcloudYaml(ValueError):
    pass


_KEY_LINE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*):(?:[ ]+(.*))?")
_REFUSED_START = {"&": "an anchor (&)", "*": "an alias (*)", "!": "a tag (!)", "[": "a flow collection ([...])",
                  "{": "a flow collection ({...})", "|": "a block scalar (|)", ">": "a block scalar (>)",
                  "-": "a list (-)", "@": "a reserved character (@)", "`": "a reserved character (`)",
                  "%": "a directive (%)"}


def _scalar(raw: str, n: int):
    v = raw.strip()
    if v.startswith("'"):
        m = re.fullmatch(r"'((?:[^']|'')*)'(?:\s+#.*)?", v)
        if not m:
            raise _NotGcloudYaml(f"line {n}: a single-quoted string that does not close")
        return m.group(1).replace("''", "'")
    if v.startswith('"'):
        m = re.fullmatch(r'"((?:[^"\\]|\\["\\])*)"(?:\s+#.*)?', v)
        if not m:
            raise _NotGcloudYaml(f"line {n}: a double-quoted string with escapes this tool does not read")
        return re.sub(r'\\(["\\])', r"\1", m.group(1))
    v = re.sub(r"\s+#.*$", "", v)
    if v == "{}":
        return {}
    if v[:1] in _REFUSED_START:
        raise _NotGcloudYaml(f"line {n}: {_REFUSED_START[v[:1]]}")
    if ": " in v or v.endswith(":"):
        raise _NotGcloudYaml(f"line {n}: a value with ': ' in it (not a mapping gcloud prints)")
    if v in ("true", "True", "TRUE", "false", "False", "FALSE"):
        return v.lower() == "true"
    if v in ("", "~", "null", "Null", "NULL"):
        return None
    if re.fullmatch(r"[0-9]{1,18}", v):
        return int(v)
    return v


def parse_launch_record(data: bytes) -> dict:
    """The launch record as a dict, or _NotGcloudYaml saying why it is not the plain gcloud YAML read here."""
    if len(data) > LAUNCH_MAX_BYTES:
        raise _NotGcloudYaml(f"{len(data)} bytes, over {LAUNCH_MAX_BYTES // 1024} KiB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _NotGcloudYaml("not UTF-8 text") from None
    root: dict = {}
    stack: list[tuple[int, dict]] = [(0, root)]  # (indent of its keys, mapping)
    pending: tuple[int, str, dict] | None = None  # a `key:` with no value yet: a nested mapping, or null
    started = content = False
    for n, line in enumerate(text.split("\n"), 1):
        line = line.rstrip("\r")
        if "\t" in line:
            raise _NotGcloudYaml(f"line {n}: a tab (YAML indents with spaces)")
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s == "---" or s.startswith("--- "):
            if started or content:
                raise _NotGcloudYaml(f"line {n}: a second document (---)")
            started = True
            continue
        if s == "...":
            raise _NotGcloudYaml(f"line {n}: a document end marker (...)")
        if s.startswith("- ") or s == "-":
            raise _NotGcloudYaml(f"line {n}: a list (-)")
        m = _KEY_LINE.fullmatch(s)
        if not m:
            raise _NotGcloudYaml(f"line {n}: not a mapping entry (key: value)")
        content = True
        indent = len(line) - len(line.lstrip(" "))
        if pending is not None:
            p_indent, p_key, p_map = pending
            pending = None
            if indent > p_indent:
                p_map[p_key] = {}
                stack.append((indent, p_map[p_key]))
            else:
                p_map[p_key] = None
        while stack[-1][0] > indent:
            stack.pop()
        if stack[-1][0] != indent:
            raise _NotGcloudYaml(f"line {n}: an indent that matches no mapping above it")
        if len(stack) > LAUNCH_MAX_DEPTH:
            raise _NotGcloudYaml(f"line {n}: nested too deep (more than {LAUNCH_MAX_DEPTH} levels)")
        key, value = m.group(1), m.group(2)
        target = stack[-1][1]
        if key in target:
            raise _NotGcloudYaml(f"line {n}: a duplicate key {key!r}")
        if value is None or not re.sub(r"\s+#.*$", "", " " + value).strip():
            target[key] = None
            pending = (indent, key, target)
        else:
            target[key] = _scalar(value, n)
    if not content:
        raise _NotGcloudYaml("empty: no fields at all")
    return root


_MISSING = object()


def _at(rec: dict, path: str):
    v = rec
    for k in path.split("."):
        if not isinstance(v, dict) or k not in v:
            return _MISSING
        v = v[k]
    return v


def _resource_name(v, kind: str) -> str | None:
    """`.../<kind>/<name>` (gcloud prints full URLs with the project id in them) or a bare name: the name only."""
    if not isinstance(v, str):
        return None
    m = re.fullmatch(rf"(?:[^\s]*/)?{kind}/([a-z0-9-]{{1,63}})", v) or re.fullmatch(r"([a-z0-9-]{1,63})", v)
    return m.group(1) if m else None


def _run_s(v) -> int | None:
    s = v.get("seconds", _MISSING) if isinstance(v, dict) else _MISSING
    if isinstance(s, bool) or s is _MISSING:
        return None
    if isinstance(s, int):
        return s
    return int(s) if isinstance(s, str) and re.fullmatch(r"[0-9]{1,12}", s) else None


def _launch_time(v) -> float | None:
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})", v):
        return None
    try:
        return datetime.fromisoformat(v).timestamp()
    except ValueError:
        return None


def _shown(v) -> str:
    return repr(v)[:60]


def _launch_eq(field: str, want):
    def check(v, start_ts):
        return None if v == want and type(v) is type(want) else \
            f"{LAUNCH_FILE} {field}={_shown(v)}, expected {want!r}"
    return check


def _launch_name(field: str, kind: str, ok, want: str):
    def check(v, start_ts):
        name = _resource_name(v, kind)
        if name is None:
            return f"{LAUNCH_FILE} {field} is not a {kind} name or URL, expected {want}"
        return None if ok(name) else f"{LAUNCH_FILE} {field}={name!r}, expected {want}"
    return check


def _launch_run(v, start_ts):
    s = _run_s(v)
    if s == MAX_RUN_S:
        return None
    shown = f"{s} s" if s is not None else _shown(v)
    return f"{LAUNCH_FILE} maxRunDuration={shown}, expected seconds: '{MAX_RUN_S}' (--max-run-duration=4h)"


def _launch_created(v, start_ts):
    ts = _launch_time(v)
    if ts is None:
        return f"{LAUNCH_FILE} creationTimestamp={_shown(v)} is not an ISO 8601 time with a zone"
    d = abs(ts - start_ts)
    if d > CLOCK_SLACK_S:
        return (f"{LAUNCH_FILE} creationTimestamp {v} is {d:.0f} s from START ({_iso(start_ts)}): START must be the "
                f"instance's creationTimestamp, within {CLOCK_SLACK_S:.0f} s (README step 8)")
    return None


# field -> (where gcloud prints it, the check). Every one is what D-25's launch command sets (D-26).
LAUNCH_CHECKS = {
    "machineType": ("machineType", _launch_name("machineType", "machineTypes", lambda x: x == INSTANCE_TYPE,
                                                repr(INSTANCE_TYPE))),
    "zone": ("zone", _launch_name("zone", "zones", lambda x: x in ALL_ZONES,
                                  f"a D-27 zone ({', '.join(ALL_ZONES)})")),
    "provisioningModel": ("scheduling.provisioningModel", _launch_eq("provisioningModel", "STANDARD")),
    "instanceTerminationAction": ("scheduling.instanceTerminationAction",
                                  _launch_eq("instanceTerminationAction", "DELETE")),
    "maxRunDuration": ("scheduling.maxRunDuration", _launch_run),
    "onHostMaintenance": ("scheduling.onHostMaintenance", _launch_eq("onHostMaintenance", "TERMINATE")),
    "automaticRestart": ("scheduling.automaticRestart", _launch_eq("automaticRestart", False)),
    "enableSecureBoot": ("shieldedInstanceConfig.enableSecureBoot", _launch_eq("enableSecureBoot", False)),
    "creationTimestamp": ("creationTimestamp", _launch_created),
}


def _plain(v):
    """A scalar for the landed record; nothing with a path in it (a project id could hide there)."""
    if isinstance(v, str):
        return None if "/" in v else v[:100]
    return v if isinstance(v, (bool, int)) or v is None else None


def reduce_launch_record(rec: dict) -> dict:
    """What lands of the launch record: its checked fields, the status and the termination time, basenames only."""
    get = lambda path: None if _at(rec, path) is _MISSING else _at(rec, path)
    return {"creation_timestamp": _plain(get("creationTimestamp")),
            "machine_type": _resource_name(get("machineType"), "machineTypes"),
            "zone": _resource_name(get("zone"), "zones"),
            "provisioning_model": _plain(get("scheduling.provisioningModel")),
            "instance_termination_action": _plain(get("scheduling.instanceTerminationAction")),
            "max_run_duration_s": _run_s(get("scheduling.maxRunDuration")),
            "on_host_maintenance": _plain(get("scheduling.onHostMaintenance")),
            "automatic_restart": _plain(get("scheduling.automaticRestart")),
            "enable_secure_boot": _plain(get("shieldedInstanceConfig.enableSecureBoot")),
            "status": _plain(get("status")),
            "termination_timestamp": _plain(get("resourceStatus.scheduling.terminationTimestamp"))}


def check_launch(path: Path | None, start_ts: float, meta: dict) -> tuple[list[str], dict | None]:
    """The launch record against D-25's launch command, START against its creation time, and the VM's own metadata
    (run.json gce_*) against it. Returns (problems, the record to land or None)."""
    f = LAUNCH_FILE
    if path is None:
        missing = (f"{f} missing: the cloud's own launch record, which the README's launch check tees into $IN "
                   "(README Launch, 'Check the cap is set'; D-26). Without it nothing shows the VM had the 4 h cap")
        return [missing], None
    try:
        rec = parse_launch_record(path.read_bytes())
    except _NotGcloudYaml as exc:
        return [f"{f} is not the plain gcloud YAML this tool reads: {exc}"], None
    problems = []
    for name, (where, check) in LAUNCH_CHECKS.items():
        v = _at(rec, where)
        if v is _MISSING:
            problems.append(f"{f} {name} is missing ({where}); the README's launch check prints it")
            continue
        bad = check(v, start_ts)
        if bad:
            problems.append(bad)
    reduced = reduce_launch_record(rec)
    name, zone = region_of(meta), reduced["zone"]
    if name is not None and zone in ALL_ZONES and zone not in REGIONS[name].zones:  # D-27: one region, all of it
        problems.append(f"{f} zone {zone!r} is not in run.json's region {name!r} (D-27: "
                        f"{', '.join(REGIONS[name].zones)})")
    for key, field_, launched in (("gce_machine_type", "machineType", reduced["machine_type"]),
                                  ("gce_zone", "zone", reduced["zone"])):
        seen = meta.get(key)
        if isinstance(seen, str) and launched is not None and seen != launched:
            problems.append(f"run.json {key}={seen!r} differs from {f} {field_} {launched!r}: the VM that ran is "
                            "not the one the launch record shows")
    return problems, reduced


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _guard(label: str, fn, *args) -> list[str]:
    try:
        return fn(*args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        return [f"{label} cannot be read: {type(exc).__name__}: {str(exc)[:120]}"]


def validate(run: Path, step0: Path | None, launch: Path | None, pins: dict, start_ts: float, end_ts: float | None
             ) -> tuple[list[str], list[str], list[dict], dict | None]:
    """Returns (problems, warnings, step-0 blocks, the launch record to land). Never raises on bad data: unreadable
    files are problems."""
    problems: list[str] = []
    for name in sorted(REQUIRED_RUN_FILES):
        if not (run / name).is_file():
            problems.append(f"{name} missing")
    for name in sorted(REQUIRED_RUN_DIRS):
        if not (run / name).is_dir():
            problems.append(f"{name} missing")
    have = lambda *names: all((run / n).exists() for n in names)
    if have("run.json"):
        problems += _guard("run.json", check_run_json, run, pins)
    spans: dict = {}
    if have("phases.jsonl"):
        try:
            more, spans = _phase_spans(run)
            problems += more
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems.append(f"phases.jsonl cannot be read: {type(exc).__name__}: {str(exc)[:120]}")
    if have("dcgm.jsonl"):
        problems += _guard("dcgm.jsonl", check_capture, run, spans)
    if have("dcgm-first-scrape.prom"):
        problems += _guard("dcgm-first-scrape.prom", check_first_scrape, run)
    if have("run.json", "phases.jsonl", "dcgm.jsonl", "dcgm-labels.json", "comparison.json"):
        problems += _guard("comparison.json", check_comparison, run)
    if have("runbook-check.txt"):
        problems += _guard("runbook-check.txt", check_runbook_check, run, pins)
    if have("train.log", "ibench.log", "ibench"):
        problems += _guard("workload results", check_workloads, run, pins)
    first_phase = min((a for a, _ in spans.values()), default=None)
    last_phase = max((b for _, b in spans.values()), default=None)
    try:
        s0 = check_safeguard(step0, pins, start_ts, first_phase)
    except (OSError, ValueError) as exc:
        s0 = Step0([], [f"{STEP0_FILE} cannot be read: {type(exc).__name__}: {str(exc)[:120]}"])
    problems += s0.problems
    warnings = list(s0.warnings)
    try:
        more, launch_rec = check_launch(launch, start_ts, _meta(run))
    except OSError as exc:
        more, launch_rec = [f"{LAUNCH_FILE} cannot be read: {type(exc).__name__}: {str(exc)[:120]}"], None
    problems += more
    if first_phase is not None and first_phase < start_ts - CLOCK_SLACK_S:
        problems.append(f"the first phase began at {_iso(first_phase)}, before the launch time {_iso(start_ts)}")
    if end_ts is not None and last_phase is not None and last_phase > end_ts + CLOCK_SLACK_S:
        problems.append(f"the termination time {_iso(end_ts)} is before the last phase ended ({_iso(last_phase)})")
    return problems, warnings, s0.blocks, launch_rec


# ---- cost ------------------------------------------------------------------------------------------------------------

def parse_utc(text, label: str) -> datetime:
    if isinstance(text, datetime):
        if text.tzinfo is None:
            raise Refused(f"{label} time must be UTC (it has no time zone)")
        return text.astimezone(UTC)
    if not isinstance(text, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})", text.strip()):
        raise Refused(f"{label} time {text!r} is not an ISO 8601 UTC time such as 2026-12-07T14:03:00Z")
    try:
        return datetime.fromisoformat(text.strip()).astimezone(UTC)
    except ValueError:
        raise Refused(f"{label} time {text!r} is not an ISO 8601 UTC time such as 2026-12-07T14:03:00Z") from None


def priced_region(meta: dict, launch_rec: dict | None) -> str:
    """The region the session is costed in (D-27): run.json's if listed, else the launch record's zone's, else the
    plan's. A session priced by the fallback is not passing anyway: its region is a problem of its own."""
    name = region_of(meta)
    if name is not None:
        return name
    zone = (launch_rec or {}).get("zone")
    if isinstance(zone, str) and zone in ALL_ZONES:
        return zone.rsplit("-", 1)[0]
    return REGION


def session_cost(start: datetime, end: datetime, region: str = REGION) -> dict:
    r = REGIONS[region]
    hours = max((end - start).total_seconds(), 0.0) / 3600
    row_hours = round(hours, 2)
    return {"hours": hours, "row_hours": row_hours, "compute_usd": row_hours * r.hourly_usd,
            "usd": round(row_hours * r.all_in_usd_h, 2), "region": region, "hourly_usd": r.hourly_usd,
            "disk_usd_h": r.disk_usd_h, "all_in_usd_h": r.all_in_usd_h, "plan_usd": r.plan_usd, "cap_usd": r.cap_usd}


def compute_log_rows(root: Path) -> list[list[str]]:
    rows = []
    log = Path(root) / "docs" / "compute-log.md"
    for line in (log.read_text(encoding="utf-8").splitlines() if log.is_file() else []):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 7 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[0]):
            rows.append(cells)
    return rows


def _cell(text, limit: int = 80) -> str:
    t = re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in str(text))).strip()
    return t.replace("|", "/")[:limit]


def draft_row(meta: dict, pins: dict, run_name: str, start: datetime, end: datetime | None, cost: dict,
              status: str) -> str:
    dcgm, exporter = pins["GCS_DCGM_EXPORTER_IMAGE"].rsplit(":", 1)[1].split("-", 1)
    sha = str(meta.get("code_sha", ""))
    sha = sha[:7] if re.fullmatch(r"[0-9a-f]{7,40}", sha) else "unknown"
    when = f"{_iso(start.timestamp())} to {_iso(end.timestamp())} (terminated)" if end else \
        f"{_iso(start.timestamp())} to now, VM NOT confirmed terminated"
    lead = {"PASS": "", "NOT-PASSING": "NOT PASSING (landed in results/real-vm/not-passing): "}[status]
    if cost["provisional"]:
        lead = "PROVISIONAL, hours so far: " + lead
    what = (f"{lead}N5.1 runbook session on REAL hardware, SYNTHETIC load (PyTorch MLP training + vLLM "
            f"{pins['GCS_VLLM_VERSION']} {pins['GCS_VLLM_MODEL']} via ibench, concurrency 16); {when}; "
            f"driver {pins['GCS_DRIVER_VERSION']}, CUDA {pins['GCS_CUDA_RELEASE']}, container toolkit "
            f"{pins['GCS_NCT_VERSION'].split('-')[0]}, DCGM exporter {exporter} (DCGM {dcgm}); cost = hours x "
            f"(${cost['hourly_usd']} + disk + IPv4, {cost['region']}, "
            f"{'D-25' if cost['region'] == REGION else 'D-27'}); code {sha}")
    provider = f"{_cell(meta.get('provider') or PROVIDER, 20).upper()} {_cell(meta.get('instance_type') or INSTANCE_TYPE, 30)}" \
               f" {_cell(meta.get('region') or REGION, 30)}"
    gpu = f"1x {_cell(meta.get('gpu_name') or 'unknown', 60)}"
    return (f"| {start.strftime('%Y-%m-%d')} | {provider} | {gpu} | {cost['row_hours']:.2f} | {cost['usd']:.2f} | "
            f"{what.replace('|', '/')} | {run_name} |")


# ---- landing ---------------------------------------------------------------------------------------------------------

@dataclass
class Landing:
    status: str  # "PASS" | "NOT-PASSING"
    exit_code: int
    run_name: str
    dest: Path
    problems: list[str]
    warnings: list[str]
    notes: list[str]
    row: str | None
    cost: dict
    commands: list[str]
    source: str
    staged: tuple[int, int, str]
    start: str
    end: str | None
    root: Path

    def render(self) -> str:
        out = [(f"land-vm: input {self.source} ({self.staged[2]}, {self.staged[0]} files, {self.staged[1]} bytes), "
                f"run {self.run_name}")]
        if self.status == "PASS":
            out.append("land-vm: PASS")
        else:
            n = len(self.problems)
            out.append(f"land-vm: NOT PASSING, {n} problem{'s' if n != 1 else ''}:")
            out += [f"  {i}. {p}" for i, p in enumerate(self.problems, 1)]
        label = "" if self.status == "PASS" else " (labelled NOT-PASSING, kept out of the contract test's reach)"
        out.append(f"landed{label}: {self.dest}")
        out += [f"note: {n}" for n in self.notes]
        c = self.cost
        kind = "so far, NOT final" if c["provisional"] else "final"
        out.append("")
        rule = "D-25" if c["region"] == REGION else "D-27"
        out.append(f"cost ({kind}): {c['row_hours']:.2f} h x ${c['all_in_usd_h']:.4f}/h = ${c['usd']:.2f}  "
                    f"(${c['hourly_usd']}/h compute + ${c['disk_usd_h']}/h disk + ${IPV4_USD_H}/h IPv4, "
                    f"{c['region']}, {rule})")
        out.append(f"      planned ~${c['plan_usd']:.2f} | one-session cap ${c['cap_usd']:.2f} | this repo's cap "
                    f"${REPO_CAP_USD:.2f}: ${c['prior_usd']:.2f} logged earlier + ${c['usd']:.2f} = "
                    f"${c['total_usd']:.2f}")
        for w in self.warnings:
            out += ["", f">>> WARNING: {w}"]
        if self.row:
            out += ["", "Draft docs/compute-log.md row (NOT committed, not written anywhere):", self.row]
        out.append("")
        if self.status != "PASS":
            out.append("This session did not pass. It is landed and labelled, and published as it is (results are "
                        "published pass or fail). Add its compute-log row and the failures to runbook/README.md "
                        "('Failures and fixes'). A second session needs the owner's go.")
        elif self.cost["provisional"]:
            out.append("Not final: terminate the VM now (README step 7), then re-run the same command with the "
                        "termination time, so the hours and the cost row are final:")
            out.append(f"  make land-vm DIR='{self.source}' START={self.start} END=<termination time, UTC>")
        else:
            out.append("Next (nothing was committed, pushed or tagged; the row above is NOT committed):")
            out.append("  1. Append the row above as the last line of the table in docs/compute-log.md, and fill in "
                        "'Failures and fixes' in runbook/README.md.")
            out.append("  2. Run:")
            out += [f"       {cmd}" for cmd in self.commands]
            out.append("  GC-05 stays `building` in docs/graph/catalog.tsv until a verifier has passed this "
                        "session; do not edit it.")
        return "\n".join(out)


def _gates_test_command(root: Path) -> str:
    for line in (Path(root) / "harness" / "gates.tsv").read_text().splitlines():
        cells = line.split("\t")
        if len(cells) == 3 and cells[0] == "tests":
            return cells[2]
    raise Refused("harness/gates.tsv has no `tests` gate")


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in _read(fh):
            h.update(chunk)
    return h.hexdigest()


def _same_session(run: Path, extras: list[Path], dest: Path) -> bool:
    def files(base: Path) -> dict[str, str]:
        return {str(p.relative_to(base)): _file_hash(p) for p in sorted(base.rglob("*")) if p.is_file()}
    want = files(run)
    for extra in extras:
        want[extra.name] = _file_hash(extra)
    have = files(dest)
    have.pop("LANDING.json", None)
    return want == have


def _copy_into(run: Path, extras: list[Path], dest: Path, label: dict | None) -> None:
    tmp = dest.parent / f".landing-{dest.name}-{os.getpid()}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        tmp.mkdir(mode=0o755)
        for p in sorted(run.rglob("*")):
            target = tmp / p.relative_to(run)
            if p.is_dir():
                target.mkdir(mode=0o755, parents=True, exist_ok=True)
            else:
                shutil.copyfile(p, target)
                os.chmod(target, 0o644)
        for extra in extras:  # the step-0 evidence and the reduced launch record, beside the run's own files
            shutil.copyfile(extra, tmp / extra.name)
            os.chmod(tmp / extra.name, 0o644)
        if label is not None:
            (tmp / "LANDING.json").write_text(json.dumps(label, indent=1, sort_keys=True) + "\n")
        os.rename(tmp, dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def land(source, *, start, end=None, root: Path = ROOT, now=None, limits: Limits = LIMITS) -> Landing:
    root = Path(root)
    start_dt = parse_utc(start, "start")
    end_dt = parse_utc(end, "end") if end not in (None, "") else None
    if end_dt is not None and end_dt <= start_dt:
        raise Refused(f"end {end} is not after start {start}")
    now_dt = parse_utc(now, "now") if now is not None else datetime.now(UTC)
    work = Path(tempfile.mkdtemp(prefix="gcs-land-vm-"))
    try:
        staged = work / "in"
        stats = stage(Path(source), staged, limits)
        run_name, has_step0, has_launch = check_layout(staged)
        return _land_staged(staged, run_name, has_step0, has_launch, stats, str(source), start_dt, end_dt, now_dt,
                            root)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _land_staged(staged: Path, run_name: str, has_step0: bool, has_launch: bool, stats, source: str,
                 start_dt: datetime, end_dt: datetime | None, now_dt: datetime, root: Path) -> Landing:
    pins = load_pins(root)
    run = staged / run_name
    step0 = staged / STEP0_FILE if has_step0 else None
    launch = staged / LAUNCH_FILE if has_launch else None
    problems, warnings, blocks, launch_rec = validate(run, step0, launch, pins, start_dt.timestamp(),
                                                      end_dt.timestamp() if end_dt else None)
    extras = [step0] if step0 is not None else []
    if launch_rec is not None:  # written outside the staged input, so it can never be mistaken for part of it
        reduced = staged.parent / LAUNCH_JSON
        reduced.write_text(json.dumps(launch_rec, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        extras.append(reduced)
    status = "PASS" if not problems else "NOT-PASSING"
    base = root / "results" / "real-vm"
    here = base / run_name if status == "PASS" else base / "not-passing" / run_name
    there = base / "not-passing" / run_name if status == "PASS" else base / run_name
    notes: list[str] = []
    if os.path.lexists(there):
        raise Refused(f"{run_name} already landed as {'not-passing' if status == 'PASS' else 'passing'} ({there}); a "
                      "session is landed once and never overwritten. If that landing was a mistake, move it away "
                      "yourself and run this again")
    if os.path.lexists(here):
        if not os.path.islink(here) and _same_session(run, extras, here):
            notes.append(f"already landed, identical, nothing changed: {here}")
        else:
            raise Refused(f"{run_name} already landed ({here}) and these results differ; not overwriting an earlier "
                          "session")
    else:
        label = None if status == "PASS" else {
            "status": status, "problems": problems, "start_utc": _iso(start_dt.timestamp()),
            "end_utc": _iso(end_dt.timestamp()) if end_dt else None, "tool": "gcs.landvm",
            "note": "This session did not pass the landing checks. Its results are published as they came (pass or "
                    "fail); it is kept out of results/real-vm/realvm-*, which the GC-05 contract test reads."}
        _copy_into(run, extras, here, label)

    # cost: the hours are start to end (or to now, provisional), at the D-25 rate with its disk and IPv4
    provisional = end_dt is None
    region = priced_region(_meta(run), launch_rec)
    cost = session_cost(start_dt, end_dt or now_dt, region) | {"provisional": provisional}
    rows = compute_log_rows(root)
    logged = [r for r in rows if run_name in r[6]]
    prior = 0.0
    for r in rows:
        if "realvm-" in r[6] and run_name not in r[6]:
            try:
                prior += float(r[4])
            except ValueError:
                pass
    cost["prior_usd"], cost["total_usd"] = prior, prior + cost["usd"]
    landed = {p.name for p in list(base.glob("realvm-*")) + list(base.glob("not-passing/realvm-*"))}
    unlanded = {r[6] for r in rows if r[6].startswith("realvm-") and r[6].endswith(NOLANDING_SUFFIX)}
    others = sorted((landed | unlanded) - {run_name})
    if others:
        warnings.append(f"{len(others)} earlier session(s) already landed ({', '.join(others)}): a further paid "
                        "session needs the owner's go (RUN-STATE)")
    if provisional:
        warnings.append("THE VM MAY STILL BE RUNNING: no termination time was given, so nothing confirms that "
                        "billing has stopped. Open the Google Cloud console now (Compute Engine, VM instances, "
                        f"{region}) and delete the instance with its disk (README step 7); a VM that only stopped "
                        "still bills its disk. The cost below is only what has accrued so far")
    if cost["usd"] > cost["plan_usd"]:
        warnings.append(f"OVER THE PLAN: ${cost['usd']:.2f} is above the planned ~${cost['plan_usd']:.2f} "
                        f"({region}, {'D-25' if region == REGION else 'D-27'}). Check the "
                        "Google Cloud console: the instance deleted, no disk, static IP, snapshot or image left, "
                        "and the day-after bill")
    if cost["hours"] * 3600 > MAX_RUN_S + CAP_SLACK_S:
        warnings.append(f"OVER THE SESSION CAP: {cost['hours']:.2f} h (${cost['usd']:.2f}) is more than 4 h plus "
                        f"{CAP_SLACK_S / 60:.0f} min, when the cloud-side cap (--max-run-duration=4h, then DELETE) "
                        f"deletes the VM (about ${cost['cap_usd']:.2f} in {region}). Check the Google Cloud console now: the "
                        "safeguard did not do its job")
    if cost["total_usd"] > REPO_CAP_USD:
        warnings.append(f"OVER THE ${REPO_CAP_USD:.0f} REPO CAP: ${cost['total_usd']:.2f} with the sessions already "
                        f"logged; the GC-05 contract test fails above ${REPO_CAP_USD:.2f}. Tell the owner before "
                        "anything else")
    if blocks and end_dt is not None and end_dt.timestamp() > blocks[0]["deadline"] + DEADLINE_SLACK_S:
        warnings.append(f"the termination time is {(end_dt.timestamp() - blocks[0]['deadline']) / 60:.0f} min past the "
                        "auto-shutdown deadline: billing may have run on after the safeguard should have ended the "
                        "VM. Check the Google Cloud console")
    if logged:
        notes.append(f"docs/compute-log.md already has a row naming {run_name}: not drafting a second row, and it is "
                     "not counted twice in the total")
    row = None if logged else draft_row(_meta(run), pins, run_name, start_dt, end_dt, cost, status)
    commands: list[str] = []
    if status == "PASS" and not provisional:
        rel = f"results/real-vm/{run_name}"
        commands = [f"cd '{root}'", f"{_gates_test_command(root)} tests/test_n51_real_run.py -rs",
                    f"python3 harness/node_converge.py {NODE}",
                    f"git add {rel} docs/compute-log.md runbook/README.md",
                    f'git commit -m "{NODE}: real-VM session {run_name}: results and compute-log row"']
    return Landing(status, 0 if status == "PASS" else 1, run_name, here, problems, warnings, notes, row, cost,
                   commands, source, stats, _iso(start_dt.timestamp()),
                   _iso(end_dt.timestamp()) if end_dt else None, root)


def _meta(run: Path) -> dict:
    try:
        meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m gcs.landvm", description=__doc__.splitlines()[0])
    ap.add_argument("--input", required=True, help="the folder README step 6 copied the session into, or a tar/zip of it")
    ap.add_argument("--start", required=True, help="launch time, ISO 8601 with a zone (the instance's creationTimestamp)")
    ap.add_argument("--end", default=None, help="deletion time, ISO 8601 with a zone (after README step 7)")
    ap.add_argument("--repo-root", type=Path, default=ROOT)
    args = ap.parse_args(argv)
    try:
        result = land(args.input, start=args.start, end=args.end, root=args.repo_root)
    except Refused as exc:
        print(f"land-vm: REFUSED: {exc}\nland-vm: nothing was landed.", file=sys.stderr)
        return 2
    print(result.render())
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
