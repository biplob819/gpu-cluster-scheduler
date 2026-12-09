"""N5.1: `gcs.landvm`, the tool that lands the paid VM session's results (README step 8).

Everything here is hand-made and small: a fake incoming folder (what README step 6 copies back), a fake repo root,
and made-up numbers. The input is untrusted, so most of the file is refusals: every unsafe archive shape, every kind
of special file, every limit. Each refusal set is listed here literally, one case per key (L-14), and the module's own
constant is compared with the list, so a key dropped from the module fails here even if its case would not run.
"""
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import zipfile
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from test_n51_real_run import (
    CAP_USD,
    COST_TOLERANCE,
    D27_REGIONS,
    MIN_COVERAGE,
    pins,
    real_run_problems,
    real_runs,
)
from test_n51_realvm import make_run, new_names, used, util
from test_n51_runbook import VENDOR_OUTPUT

from gcs import landvm, realvm

ROOT = Path(__file__).resolve().parents[1]
T0 = 1_800_000_000.0  # make_run's first phase starts here (epoch s); its last ends at T0 + 140
S0 = T0 - 3600  # the first step-0 run
D0 = S0 + 14400  # its absolute deadline
RUN = "realvm-gcp-g2-standard-4-20270115T074500Z"  # the instance name has hyphens (D-25)
LOG_HEADER = ("# Compute log\n\n| Date | Provider | GPU | Hours | Cost (USD) | What ran | Run IDs |\n"
              "| --- | --- | --- | --- | --- | --- | --- |\n")
P = pins()


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


START = iso(T0 - 4200)  # launch: 70 min before the first measured phase
END = iso(T0 + 140 + 900)  # termination: 15 min after the last phase; 5240 s = 1.46 h = $1.06
NOW = datetime.fromtimestamp(T0 + 140 + 1200, UTC)
PROJECT = "example-project-4711"  # appears only in the URLs gcloud prints; must never be landed (public repo)


def gcloud_time(t: float) -> str:
    """creationTimestamp as gcloud prints it: milliseconds and a Pacific offset."""
    return datetime.fromtimestamp(t, timezone(timedelta(hours=-8))).isoformat(timespec="milliseconds")


def launch_record(**over) -> dict:
    """What the README's launch check tees into launch-check.yaml (gcloud compute instances describe, yaml)."""
    base = "https://www.googleapis.com/compute/v1/projects/" + PROJECT
    rec = {"creationTimestamp": gcloud_time(T0 - 4200 + 20),
           "machineType": f"{base}/zones/us-central1-a/machineTypes/g2-standard-4", "name": "gcs-n51",
           "resourceStatus": {"scheduling": {"terminationTimestamp": gcloud_time(T0 - 4200 + 14460)}},
           "scheduling": {"automaticRestart": False, "instanceTerminationAction": "DELETE",
                          "maxRunDuration": {"seconds": "14400"}, "onHostMaintenance": "TERMINATE",
                          "preemptible": False, "provisioningModel": "STANDARD"},
           "shieldedInstanceConfig": {"enableIntegrityMonitoring": True, "enableSecureBoot": False,
                                      "enableVtpm": True},
           "status": "RUNNING", "zone": f"{base}/zones/us-central1-a"}
    return rec | over


def launch_yaml(rec: dict | None = None) -> str:
    return yaml.safe_dump(launch_record() if rec is None else rec, default_flow_style=False, sort_keys=True)


# ---- builders ------------------------------------------------------------------------------------------------

def block(now: float, usec_s: float, *, deadline: float = D0, mode: str = "poweroff", skip: str = "") -> str:
    lines = {"say": "==> auto-shutdown in 239 min. Check: cat /run/systemd/shutdown/scheduled",
             "deadline": f"deadline={int(deadline)}", "now": f"now={int(now)}", "USEC": f"USEC={int(usec_s * 1e6)}",
             "WARN_WALL": "WARN_WALL=true", "MODE": f"MODE={mode}"}
    return "".join(v + "\n" for k, v in lines.items() if k != skip)


def step0_text(**kw) -> str:
    """Two runs of step 0: right after login, and again after the step-1 reboot (L-12)."""
    return block(S0 + 3, S0 + 3 + 239 * 60, **kw) + block(S0 + 1500, D0, **kw)


RUNBOOK_CHECK = ("PASS nvidia-smi: driver 620.70.10; GPU 0: NVIDIA L4 (UUID: GPU-x)\n"
                 "PASS cuda-samples: deviceQuery: Result = PASS; vectorAdd: Unified Memory: CPU and GPU answers match\n"
                 "PASS gpu-container: GPU 0: NVIDIA L4 (UUID: GPU-x)\n"
                 "PASS dcgm-exporter: 41 DCGM samples at http://127.0.0.1:9400/metrics\nALL 4 CHECKS PASSED\n")
TRAIN_LOG = ('{"event": "progress", "t_s": 5.0, "steps": 100, "steps_per_s": 20.0, "loss": 2.3, "max_mem_mib": 900}\n'
             'not json: a docker warning line\n'
             '{"event": "end", "wall_s": 480.1, "steps": 9000, "steps_per_s": 18.7, "loss": 1.1, "max_mem_mib": 950}\n')


def run_meta(**over) -> dict:
    meta = {"run_id": RUN, "simulated": False, "synthetic_workload": True, "provider": "gcp",
            "instance_type": "g2-standard-4", "region": "us-central1", "gpu_name": "NVIDIA L4", "hourly_usd": 0.7068,
            "driver_version": P["GCS_DRIVER_VERSION"], "exporter_digest": P["GCS_DCGM_EXPORTER_DIGEST"],
            "container_toolkit_version": P["GCS_NCT_VERSION"].split("-")[0],
            "cuda_version": f"Cuda compilation tools, release {P['GCS_CUDA_RELEASE']}, V13.5.79",
            "exporter_image": P["GCS_DCGM_EXPORTER_IMAGE"],
            "exporter_repo_digest": "nvcr.io/nvidia/k8s/dcgm-exporter@" + P["GCS_DCGM_EXPORTER_DIGEST"],
            "code_sha": "0123456789abcdef0123456789abcdef01234567", "docker_version": "27.5.1",
            "model": P["GCS_VLLM_MODEL"], "kernel": "6.14.0-1000-gcp", "os": "Ubuntu 24.04.3 LTS",
            "gce_machine_type": "g2-standard-4", "gce_zone": "us-central1-a"}
    return meta | over


def build_incoming(base: Path) -> Path:
    """What README step 6 leaves in a fresh folder: the run folder and step0-safeguard.txt."""
    inc = base / "incoming"
    inc.mkdir(parents=True)
    run = make_run(inc, util, used).rename(inc / RUN)
    (run / "run.json").write_text(json.dumps(run_meta(), indent=1, sort_keys=True))
    (run / "dcgm-first-scrape.prom").write_text(new_names(0.1))
    (run / "runbook-check.txt").write_text(RUNBOOK_CHECK)
    (run / "train.log").write_text(TRAIN_LOG)
    (run / "ibench.log").write_text("20270115T080000Z-vllm-short-c16-r0-abcd1234: 1023/1024 ok\n")
    raw = run / "ibench" / "raw" / "20270115T080000Z-vllm-short-c16-r0-abcd1234"
    raw.mkdir(parents=True)
    (raw / "run.json").write_text(json.dumps({"schema_version": 1, "run_id": raw.name, "engine": "vllm",
                                              "engine_version": P["GCS_VLLM_VERSION"], "model": P["GCS_VLLM_MODEL"],
                                              "simulated": False, "gpu_name": "NVIDIA L4"}))
    (raw / "requests.jsonl").write_text('{"req_id": 0, "ok": true}\n{"req_id": 1, "ok": false, "error": "timeout"}\n')
    (run / ".capture-stop").write_text("")
    (run / "comparison.json").write_text(json.dumps(realvm.compare(run)))
    (inc / "step0-safeguard.txt").write_text(step0_text())
    (inc / "launch-check.yaml").write_text(launch_yaml())
    return inc


def build_root(base: Path, log_rows: str = "") -> Path:
    root = base / "repo"
    for d in ("runbook", "docs/graph", "harness", "results"):
        (root / d).mkdir(parents=True)
    shutil.copy(ROOT / "runbook" / "versions.env", root / "runbook" / "versions.env")
    shutil.copy(ROOT / "harness" / "gates.tsv", root / "harness" / "gates.tsv")
    shutil.copy(ROOT / "docs" / "graph" / "catalog.tsv", root / "docs" / "graph" / "catalog.tsv")
    (root / "docs" / "compute-log.md").write_text(LOG_HEADER + log_rows)
    return root


def log_row(run_id: str, cost: float, hours: float = 2.0) -> str:
    return f"| 2026-12-01 | GCP g2-standard-4 us-central1 | 1x NVIDIA L4 | {hours} | {cost} | earlier | {run_id} |\n"


@pytest.fixture
def env(tmp_path):
    inc = build_incoming(tmp_path / "in")
    root = build_root(tmp_path)
    return {"inc": inc, "root": root, "run": inc / RUN, "tmp": tmp_path}


def land(env, source=None, **kw):
    args = {"start": START, "end": END, "root": env["root"], "now": NOW} | kw
    return landvm.land(env["inc"] if source is None else source, **args)


def tree(path: Path) -> dict[str, bytes]:
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


def digest(path: Path) -> str:
    h = hashlib.sha256()
    for k, v in tree(path).items():
        h.update(k.encode() + b"\0" + v)
    return h.hexdigest()


def passing_dest(env) -> Path:
    return env["root"] / "results" / "real-vm" / RUN


def failing_dest(env) -> Path:
    return env["root"] / "results" / "real-vm" / "not-passing" / RUN


def edit_json(path: Path, **kw):
    path.write_text(json.dumps(json.loads(path.read_text()) | kw))


def drop_json_key(path: Path, key: str):
    d = json.loads(path.read_text())
    d.pop(key)
    path.write_text(json.dumps(d))


def wipe(env):
    """Forget what a test landed, so the same root can take another attempt."""
    shutil.rmtree(env["root"] / "results" / "real-vm", ignore_errors=True)


def nothing_landed(env):
    base = env["root"] / "results" / "real-vm"
    assert not base.exists() or not any(base.iterdir()), list(base.rglob("*"))


# ---- a complete session passes and lands where the contract test looks -------------------------------------------

def test_a_complete_session_passes_and_lands_where_the_contract_test_looks(env):
    before = tree(env["inc"])
    r = land(env)
    assert (r.status, r.exit_code, r.problems) == ("PASS", 0, [])
    assert r.dest == passing_dest(env) and not failing_dest(env).exists()
    landed = tree(passing_dest(env))
    want = {k.split("/", 1)[1]: v for k, v in before.items() if k.startswith(RUN + "/")} | {
        "step0-safeguard.txt": before["step0-safeguard.txt"], "launch-check.json": landed["launch-check.json"]}
    assert landed == want  # every file byte for byte, the step-0 evidence beside them, nothing else
    rec = json.loads((passing_dest(env) / "launch-check.json").read_text())  # the cloud's launch record, reduced
    assert rec == {"creation_timestamp": launch_record()["creationTimestamp"], "machine_type": "g2-standard-4",
                   "zone": "us-central1-a", "provisioning_model": "STANDARD", "instance_termination_action": "DELETE",
                   "max_run_duration_s": 14400, "on_host_maintenance": "TERMINATE", "automatic_restart": False,
                   "enable_secure_boot": False, "status": "RUNNING",
                   "termination_timestamp": launch_record()["resourceStatus"]["scheduling"]["terminationTimestamp"]}
    for p in passing_dest(env).rglob("*"):  # gcloud's URLs carry the project id: it never reaches the repo
        assert p.name != "launch-check.yaml" and (p.is_dir() or PROJECT.encode() not in p.read_bytes()), p
    assert tree(env["inc"]) == before  # the input is never touched
    modes = {stat.S_IMODE(p.stat().st_mode) for p in passing_dest(env).rglob("*") if p.is_file()}
    assert modes == {0o644}  # nothing from the input keeps an execute bit
    assert real_runs(env["root"]) == [passing_dest(env)]  # the contract test's own glob finds it
    # round trip: the drafted row, appended to the compute log, satisfies the GC-05 contract's own checks
    log = env["root"] / "docs" / "compute-log.md"
    log.write_text(log.read_text() + r.row + "\n")
    assert real_run_problems(env["root"], passing_dest(env)) == []


def test_the_drafted_row_and_its_cost(env):
    r = land(env)
    cells = [c.strip() for c in r.row.strip().strip("|").split("|")]
    assert len(cells) == 7
    date, prov, gpu, hours, cost, what, run_id = cells
    assert (date, prov, gpu, hours, cost, run_id) == (iso(T0 - 4200)[:10], "GCP g2-standard-4 us-central1",
                                                      "1x NVIDIA L4", "1.46", "1.06", RUN)
    for need in (f"{START} to {END}", "SYNTHETIC", "REAL", "620.70.10", "13.5", "1.20.2", "4.10.0", "4.8.0",
                 "0123456", "$0.7068", "D-25"):
        assert need in what, need
    assert r.cost["hours"] == pytest.approx(5240 / 3600) and r.cost["row_hours"] == 1.46
    assert r.cost["compute_usd"] == pytest.approx(1.46 * 0.7068, abs=0.005) and r.cost["usd"] == 1.06
    assert [x for x in compute_log_rows_of(r.row)] == [cells]


def compute_log_rows_of(row: str) -> list[list[str]]:
    rows = []
    for line in row.splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) == 7 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", c[0]):
            rows.append(c)
    return rows


@pytest.mark.parametrize("seconds", [180, 3600, 5240, 9000, 14400, 21600])
def test_the_row_always_satisfies_the_contracts_cost_check(env, seconds):
    t0 = datetime.fromisoformat(START).timestamp()
    r = land(env, end=iso(t0 + seconds))
    hours, cost = float(r.cost["row_hours"]), r.cost["usd"]
    expected = hours * 0.7068
    assert abs(cost - expected) <= max(0.05, COST_TOLERANCE * expected)


def test_a_hostile_run_json_cannot_break_the_row(env):
    edit_json(env["run"] / "run.json", gpu_name="NVIDIA L4 | 9\nx|y", provider="gcp|x")
    r = land(env)
    assert r.status == "NOT-PASSING" and r.row.count("\n") == 0
    assert len(compute_log_rows_of(r.row)) == 1 and r.row.count("|") == 8


# ---- archives and folders: same session, same result -------------------------------------------------------------

def make_archive(inc: Path, out: Path, kind: str, style: str = "dot") -> Path:
    if kind == "zip":
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(inc.rglob("*")):
                rel = p.relative_to(inc).as_posix()
                z.write(p, rel + "/" if p.is_dir() else rel)
        return out
    with tarfile.open(out, {"tgz": "w:gz", "tbz": "w:bz2", "txz": "w:xz", "tar": "w"}[kind]) as t:
        if style == "dot":
            t.add(inc, arcname=".")  # `tar -czf x.tgz -C incoming .`
        else:
            for child in sorted(inc.iterdir()):
                t.add(child, arcname=child.name)
    return out


@pytest.mark.parametrize("kind,style", [("tgz", "dot"), ("tgz", "names"), ("tar", "dot"), ("zip", "names"),
                                        ("tbz", "dot"), ("txz", "dot")])
def test_an_archive_lands_exactly_like_the_folder(env, kind, style):
    arc = make_archive(env["inc"], env["tmp"] / f"in.{kind}", kind, style)
    r = land(env, arc)
    assert (r.status, r.problems) == ("PASS", [])
    want = tree(env["inc"])
    got = tree(passing_dest(env))
    top = {"step0-safeguard.txt", "launch-check.json"}
    assert {f"{RUN}/{k}" for k in got if k not in top} | {"step0-safeguard.txt", "launch-check.yaml"} == set(want)
    assert top <= set(got)


def test_an_old_format_tar_member_is_still_a_file(env):
    """Type 0x00 (AREGTYPE) is what very old tars write for a regular file."""
    arc = env["tmp"] / "old.tar"
    with tarfile.open(arc, "w") as t:
        for p in sorted(env["inc"].rglob("*")):
            info = t.gettarinfo(p, arcname=p.relative_to(env["inc"]).as_posix())
            if info.isreg():
                info.type = tarfile.AREGTYPE
                t.addfile(info, io.BytesIO(p.read_bytes()))
            else:
                t.addfile(info)
    assert land(env, arc).status == "PASS"


# ---- untrusted input: refusals (nothing lands, nothing is written outside) ---------------------------------------

def tar_with(path: Path, members: list[tuple[str, bytes, bytes]]) -> Path:
    """members: (name, type, data) with an optional linkname after a NUL in `type`: b'2\\0target'."""
    with tarfile.open(path, "w") as t:
        for name, typ, data in members:
            kind, _, target = typ.partition(b"\0")
            info = tarfile.TarInfo(name)
            info.type = kind
            info.linkname = target.decode()
            info.size = len(data) if kind in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.CONTTYPE) else 0
            info.mode = 0o755
            t.addfile(info, io.BytesIO(data) if info.size else None)
    return path


REG = tarfile.REGTYPE
GOOD = (f"{RUN}/run.json", REG, b"{}")


@pytest.mark.parametrize("name,why", [
    ("/etc/cron.d/x", "absolute path"), ("/tmp/evil", "absolute path"), (f"{RUN}/" + "a" * 101, "unsafe name"),
    (f"{RUN}/./run.json", "unsafe name"), (f"{RUN}//run.json", "unsafe name"), (f"{RUN}/ru\x7fn", "unsafe name"),
    (f"{RUN}/../../evil", "parent-directory"), ("../evil", "parent-directory"), (f"./{RUN}/../../evil", "parent-directory"),
    (f"{RUN}\\..\\evil", "unsafe name"), (f"{RUN}/run\njson", "unsafe name"), (f"{RUN}/ru n.json", "unsafe name"),
    (f"{RUN}/$(touch x)", "unsafe name"), ("C:/evil", "unsafe name"),
])
def test_unsafe_archive_member_names_are_refused(env, name, why):
    for make in (lambda p: tar_with(p, [GOOD, (name, REG, b"x")]),
                 lambda p: zip_with(p, [(GOOD[0], b"{}"), (name, b"x")])):
        arc = make(env["tmp"] / f"bad-{abs(hash(name))}")
        with pytest.raises(landvm.Refused, match=why):
            land(env, arc)
        nothing_landed(env)
    assert not (env["tmp"] / "evil").exists() and not (env["tmp"].parent / "evil").exists()


def zip_with(path: Path, members: list[tuple[str, bytes]], *, attr: dict[str, int] | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members:
            info = zipfile.ZipInfo(name)
            info.external_attr = (attr or {}).get(name, 0o100644 << 16)
            z.writestr(info, data)
    return path


@pytest.mark.parametrize("typ,why", [
    (tarfile.SYMTYPE + b"\0/etc/passwd", "symlink or hard link"), (tarfile.LNKTYPE + b"\0run.json", "symlink or hard link"),
    (tarfile.CHRTYPE, "special file"), (tarfile.BLKTYPE, "special file"), (tarfile.FIFOTYPE, "special file"),
    (tarfile.CONTTYPE, "special file")])
def test_every_tar_member_type_but_files_and_folders_is_refused(env, typ, why):
    arc = tar_with(env["tmp"] / "t.tar", [GOOD, (f"{RUN}/ibench.log", typ, b"x")])
    with pytest.raises(landvm.Refused, match=why):
        land(env, arc)
    nothing_landed(env)


def test_a_zip_symlink_is_refused(env):
    arc = zip_with(env["tmp"] / "s.zip", [(GOOD[0], b"{}"), (f"{RUN}/ibench.log", b"/etc/passwd")],
                   attr={f"{RUN}/ibench.log": 0o120777 << 16})
    with pytest.raises(landvm.Refused, match="symlink"):
        land(env, arc)
    nothing_landed(env)


def test_a_zip_member_that_is_not_a_plain_file_is_refused(env):
    arc = zip_with(env["tmp"] / "s.zip", [(f"{RUN}/run.json", b"{}"), (f"{RUN}/ibench.log", b"")],
                   attr={f"{RUN}/ibench.log": 0o010644 << 16})  # a fifo
    with pytest.raises(landvm.Refused, match="special file"):
        land(env, arc)


def test_duplicate_members_are_refused(env):
    with pytest.warns(UserWarning, match="Duplicate name"):  # zipfile itself warns when writing the duplicate
        dup_zip = zip_with(env["tmp"] / "d.zip", [(GOOD[0], b"{}")] * 2)
    for arc in (tar_with(env["tmp"] / "d.tar", [GOOD, GOOD]), dup_zip):
        with pytest.raises(landvm.Refused, match="duplicate"):
            land(env, arc)
    arc = tar_with(env["tmp"] / "c.tar", [GOOD, (f"{RUN}/RUN.JSON", REG, b"{}")])  # one file on a Mac
    with pytest.raises(landvm.Refused, match="duplicate"):
        land(env, arc)
    nothing_landed(env)


def test_a_file_cannot_also_be_a_folder(env):
    arc = tar_with(env["tmp"] / "f.tar", [GOOD, (f"{RUN}/run.json/inner", REG, b"x")])
    with pytest.raises(landvm.Refused, match="unexpected layout|duplicate|not a folder"):
        land(env, arc)


def test_an_encrypted_or_corrupt_archive_is_refused_not_crashed(env):
    junk = env["tmp"] / "junk.tgz"
    junk.write_bytes(b"\x1f\x8b\x08\x00" + b"not really gzip" * 10)
    with pytest.raises(landvm.Refused, match="cannot read"):
        land(env, junk)
    plain = env["tmp"] / "plain.txt"
    plain.write_text("hello")
    with pytest.raises(landvm.Refused, match="not a folder"):
        land(env, plain)
    with pytest.raises(landvm.Refused, match="not a folder"):
        land(env, env["tmp"] / "does-not-exist")


# the limits: one case per field of Limits, each set so that only that field is exceeded
LIMIT_CASES = {
    "max_total_bytes": ({"max_total_bytes": 20000}, "total size"),  # dcgm.jsonl alone is about 40 KB
    "max_file_bytes": ({"max_file_bytes": 2000}, "exceeds the limit"),
    "max_files": ({"max_files": 5}, "too many files"),
    "max_depth": ({"max_depth": 3}, "too deep"),
    "max_archive_bytes": ({"max_archive_bytes": 1000}, "archive"),
}


def small_limits(**kw) -> "landvm.Limits":
    """Every limit out of reach except the ones given."""
    return landvm.Limits(**({"max_total_bytes": 10**9, "max_file_bytes": 10**9, "max_files": 10**6, "max_depth": 50,
                             "max_archive_bytes": 10**9} | kw))


def test_the_limits_have_these_fields_and_sane_real_values():
    assert set(LIMIT_CASES) == {f for f in landvm.Limits.__dataclass_fields__}
    lim = landvm.LIMITS
    assert 10 * 2**20 < lim.max_file_bytes <= 512 * 2**20  # a real dcgm.jsonl is a few MiB
    assert lim.max_file_bytes <= lim.max_total_bytes <= 1024 * 2**20 and lim.max_archive_bytes <= 1024 * 2**20
    assert 100 <= lim.max_files <= 20000 and 4 <= lim.max_depth <= 16


@pytest.mark.parametrize("field", sorted(LIMIT_CASES))
@pytest.mark.parametrize("kind", ["folder", "tgz", "zip"])
def test_each_limit_refuses_folders_and_archives(env, field, kind):
    if field == "max_archive_bytes" and kind == "folder":
        return  # the archive size limit is for archives
    over, why = LIMIT_CASES[field]
    if field == "max_depth":  # deepest real file: ibench/raw/<id>/requests.jsonl under the run folder = depth 5
        deep = env["run"] / "ibench" / "raw" / "a" / "b" / "c"
        deep.mkdir(parents=True)
        (deep / "x.json").write_text("{}")
    src = env["inc"] if kind == "folder" else make_archive(env["inc"], env["tmp"] / f"x.{kind}", kind, "names")
    with pytest.raises(landvm.Refused, match=why):
        land(env, src, limits=small_limits(**over))
    nothing_landed(env)
    assert land(env, src).status in ("PASS", "NOT-PASSING")  # under the real limits the same input is accepted


def test_a_compression_bomb_is_stopped_by_counting_real_bytes(env):
    """Both gzip and deflate shrink zeros a thousandfold: the limit must count what comes out, not the headers."""
    big = b"\0" * (6 * 2**20)
    tgz = env["tmp"] / "bomb.tgz"
    with tarfile.open(tgz, "w:gz") as t:
        info = tarfile.TarInfo(f"{RUN}/train.log")
        info.size = len(big)
        t.addfile(info, io.BytesIO(big))
    z = env["tmp"] / "bomb.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as f:
        f.writestr(f"{RUN}/train.log", big)
    assert tgz.stat().st_size < 20000 and z.stat().st_size < 20000
    for arc in (tgz, z):
        with pytest.raises(landvm.Refused, match="exceeds the limit"):
            land(env, arc, limits=small_limits(max_file_bytes=2**20))
        nothing_landed(env)


def test_the_stage_is_removed_even_when_the_input_is_refused(env, tmp_path, monkeypatch):
    stage_parent = tmp_path / "stages"
    stage_parent.mkdir()
    monkeypatch.setenv("TMPDIR", str(stage_parent))
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", None)
    with pytest.raises(landvm.Refused):
        land(env, tar_with(env["tmp"] / "bad.tar", [("/abs", REG, b"x")]))
    land(env)
    assert list(stage_parent.iterdir()) == []


def test_an_empty_zip_a_top_level_file_and_a_corrupt_zip_are_refused(env):
    empty = env["tmp"] / "empty.zip"
    with zipfile.ZipFile(empty, "w"):
        pass
    with pytest.raises(landvm.Refused, match="exactly one"):
        land(env, empty)
    top = tar_with(env["tmp"] / "top.tar", [(".", REG, b"x")])
    with pytest.raises(landvm.Refused, match="file at the top"):
        land(env, top)
    bad = env["tmp"] / "bad.zip"
    bad.write_bytes(b"PK\x03\x04" + b"junk" * 50)
    with pytest.raises(landvm.Refused, match="cannot read"):
        land(env, bad)
    for kind, magic in (("bz2", b"BZh9" + b"junk" * 20), ("xz", b"\xfd7zXZ\x00" + b"junk" * 20)):
        junk = env["tmp"] / f"junk.{kind}"
        junk.write_bytes(magic)
        with pytest.raises(landvm.Refused, match="cannot read"):
            land(env, junk)
    nothing_landed(env)


def test_an_encrypted_zip_member_is_refused(env):
    arc = zip_with(env["tmp"] / "enc.zip", [(f"{RUN}/run.json", b"{}")])
    raw = bytearray(arc.read_bytes())
    cd = raw.index(b"PK\x01\x02")
    raw[cd + 8] |= 0x01  # general purpose flag: encrypted
    arc.write_bytes(bytes(raw))
    with pytest.raises(landvm.Refused, match="encrypted"):
        land(env, arc)


def test_the_step0_name_must_be_a_file(env):
    (env["inc"] / "step0-safeguard.txt").unlink()
    (env["inc"] / "step0-safeguard.txt").mkdir()
    with pytest.raises(landvm.Refused, match="unexpected layout"):
        land(env)


def test_the_launch_record_name_must_be_a_file(env):
    (env["inc"] / "launch-check.yaml").unlink()
    (env["inc"] / "launch-check.yaml").mkdir()
    with pytest.raises(landvm.Refused, match="unexpected layout"):
        land(env)
    nothing_landed(env)


def test_a_symlinked_launch_record_is_refused(env):
    (env["inc"] / "launch-check.yaml").unlink()
    (env["inc"] / "launch-check.yaml").symlink_to("/etc/hosts")
    with pytest.raises(landvm.Refused, match="symlink"):
        land(env)
    nothing_landed(env)


# folders: the same refusals, by lstat
def test_a_symlink_anywhere_in_a_folder_is_refused(env):
    where = {"run folder entry": env["run"] / "link.log", "deep entry": env["run"] / "ibench" / "link",
             "step-0 file": env["inc"] / "step0-safeguard.txt"}
    for link in where.values():
        saved = None
        if link.exists():
            saved = link.read_bytes()
            link.unlink()
        link.symlink_to("/etc/hosts")
        with pytest.raises(landvm.Refused, match="symlink"):
            land(env)
        link.unlink()
        if saved is not None:
            link.write_bytes(saved)
        nothing_landed(env)


def test_a_symlinked_run_folder_or_input_is_refused(env):
    real = env["inc"].parent / "elsewhere"
    shutil.copytree(env["run"], real)
    shutil.rmtree(env["run"])
    (env["inc"] / RUN).symlink_to(real, target_is_directory=True)
    with pytest.raises(landvm.Refused, match="symlink"):
        land(env)
    nothing_landed(env)


def test_a_symlink_given_as_the_input_itself_is_refused(env):
    top = env["tmp"] / "top-link"
    top.symlink_to(env["inc"], target_is_directory=True)
    assert land(env, env["inc"]).status == "PASS"  # the folder it points at is fine
    wipe(env)
    with pytest.raises(landvm.Refused, match="symlink"):
        land(env, top)
    arc = make_archive(env["inc"], env["tmp"] / "in.tgz", "tgz", "names")
    link = env["tmp"] / "arc-link.tgz"
    link.symlink_to(arc)
    with pytest.raises(landvm.Refused, match="symlink"):
        land(env, link)
    nothing_landed(env)


def test_a_fifo_or_other_special_file_in_a_folder_is_refused_without_opening_it(env):
    os.mkfifo(env["run"] / "ibench.log.pipe")
    (env["run"] / "ibench.log").unlink()
    os.rename(env["run"] / "ibench.log.pipe", env["run"] / "ibench.log")
    with pytest.raises(landvm.Refused, match="special file"):  # opening a fifo would block forever
        land(env)


def _lstat_says_regular(monkeypatch, victim: Path):
    """Make lstat report `victim` as a plain file, as it would if it were swapped after the check."""
    real = os.lstat

    def fake(path, *a, **k):
        st = real(path, *a, **k)
        if str(path) == str(victim):
            return os.stat_result((stat.S_IFREG | 0o644,) + tuple(st)[1:])
        return st
    monkeypatch.setattr(landvm.os, "lstat", fake)


def test_a_file_swapped_for_a_symlink_after_the_check_is_still_refused(env, monkeypatch):
    log = env["run"] / "ibench.log"
    log.unlink()
    log.symlink_to("/etc/hosts")
    _lstat_says_regular(monkeypatch, log)  # lstat is fooled; only O_NOFOLLOW can stop the open
    with pytest.raises(landvm.Refused, match="cannot be opened safely"):
        land(env)
    nothing_landed(env)


def test_a_file_swapped_for_a_fifo_after_the_check_is_refused_without_blocking(env, monkeypatch):
    log = env["run"] / "ibench.log"
    log.unlink()
    os.mkfifo(log)
    _lstat_says_regular(monkeypatch, log)
    with pytest.raises(landvm.Refused, match="special file"):
        land(env)  # a blocking open would hang here; the pgrun timeout would catch it
    nothing_landed(env)


def test_an_unsafe_name_in_a_folder_is_refused(env):
    (env["run"] / "ibench" / "weird name").write_text("x")
    with pytest.raises(landvm.Refused, match="unsafe name"):
        land(env)


# layout
def test_unexpected_layouts_are_refused(env):
    inc, run = env["inc"], env["run"]

    def refused(why="unexpected layout"):
        with pytest.raises(landvm.Refused, match=why):
            land(env)
        nothing_landed(env)

    (inc / "notes.txt").write_text("hi")
    refused()
    (inc / "notes.txt").unlink()
    shutil.copytree(run, inc / "realvm-gcp-g2-standard-4-20270115T090000Z")
    refused("exactly one")
    shutil.rmtree(inc / "realvm-gcp-g2-standard-4-20270115T090000Z")
    (run / "extra.sh").write_text("#!/bin/sh\n")
    refused()
    (run / "extra.sh").unlink()
    (run / "ibench.log").unlink()
    (run / "ibench.log").mkdir()
    refused()
    (run / "ibench.log").rmdir()
    (run / "ibench.log").write_text("x")
    (run / "ibench").rename(run / "ibench-old")
    (run / "ibench").write_text("x")  # ibench must be a folder
    refused()
    (run / "ibench").unlink()
    (run / "ibench-old").rename(run / "ibench")
    run.rename(inc / "results-copy")  # not a run folder name
    refused("exactly one")
    (inc / "results-copy").rename(run)
    # the run folder itself, as step 6 used to copy it, is not the incoming folder
    with pytest.raises(landvm.Refused, match="holds the run folder"):
        land(env, run)
    empty = env["tmp"] / "empty"
    empty.mkdir()
    with pytest.raises(landvm.Refused, match="exactly one"):
        land(env, empty)
    wrapper = env["tmp"] / "wrapper"
    wrapper.mkdir()
    shutil.copytree(inc, wrapper / "incoming")
    with pytest.raises(landvm.Refused, match="exactly one"):
        land(env, wrapper)


ALLOWED_RUN_FILES = ["comparison.json", "dcgm-first-scrape.prom", "dcgm-labels.json", "dcgm.jsonl", "ibench.log",
                     "phases.jsonl", "run.json", "runbook-check.txt", "train.log", ".capture-stop"]


def test_the_allowed_run_folder_entries_are_exactly_what_the_runbook_writes():
    assert set(landvm.ALLOWED_RUN_FILES) == set(ALLOWED_RUN_FILES) and landvm.ALLOWED_RUN_DIRS == frozenset({"ibench"})
    readme = (ROOT / "runbook" / "README.md").read_text()
    step5 = readme[readme.index("## Step 5"):readme.index("## Step 6")]
    listed = re.search(r"`ls results/real-vm/realvm-\*/`\. Expected: `([^`]+)`", step5).group(1).split()
    assert set(listed) == set(ALLOWED_RUN_FILES) - {".capture-stop"} | {"ibench"}
    script = (ROOT / "runbook" / "05-workloads.sh").read_text()
    assert '.capture-stop' in script and "touch \"$STOP\"" in script  # the one dotfile it leaves behind


@pytest.mark.parametrize("name", ALLOWED_RUN_FILES)
def test_every_runbook_file_is_accepted(env, name):
    if name != ".capture-stop":
        assert (env["run"] / name).exists()  # the fixture carries it, and the PASS test lands it
    else:
        assert (env["run"] / name).exists()
    assert land(env).status == "PASS"


# ---- validation: PASS, or every problem; a failing session still lands, labelled ----------------------------------

def problems_after(env, edit, **kw) -> list[str]:
    edit()
    r = land(env, **kw)
    assert r.exit_code == 1 and r.status == "NOT-PASSING"
    return r.problems


def has(problems: list[str], *needles: str) -> bool:
    return any(all(n in p for n in needles) for p in problems)


def test_a_failed_session_lands_labelled_and_out_of_the_contracts_reach(env):
    edit_json(env["run"] / "run.json", driver_version="580.196.11")
    r = land(env)
    assert (r.status, r.exit_code) == ("NOT-PASSING", 1) and has(r.problems, "driver_version", "580.196.11")
    assert r.dest == failing_dest(env) and not passing_dest(env).exists()
    label = json.loads((failing_dest(env) / "LANDING.json").read_text())
    assert label["status"] == "NOT-PASSING" and label["problems"] == r.problems
    assert label["start_utc"] == START and label["end_utc"] == END and "published" in label["note"]
    assert (failing_dest(env) / "run.json").read_bytes() == (env["run"] / "run.json").read_bytes()
    assert real_runs(env["root"]) == []  # a failed run cannot turn the suite's contract test red
    out = r.render()
    assert not re.search(r"^land-vm: PASS$", out, re.MULTILINE) and "driver_version" in out and "NOT-PASSING" in out
    assert "land-vm: NOT PASSING, 1 problem:" in out


def test_a_partial_session_lists_every_problem_it_finds(env):
    run = env["run"]
    (run / "phases.jsonl").write_text("".join(x + "\n" for x in (run / "phases.jsonl").read_text().splitlines()
                                              if '"infer"' not in x and '"infer-load"' not in x))
    shutil.rmtree(run / "ibench")
    (run / "runbook-check.txt").write_text("PASS nvidia-smi: driver 620.70.10; GPU 0\nFAIL dcgm-exporter: nothing\n"
                                           "1 OF 4 CHECKS FAILED\n")
    (run / "train.log").unlink()
    (env["inc"] / "step0-safeguard.txt").unlink()
    r = land(env)
    assert r.status == "NOT-PASSING"
    for needles in (("phases.jsonl", "infer"), ("ibench",), ("runbook-check.txt", "FAIL dcgm-exporter"),
                    ("runbook-check.txt", "cuda-samples"), ("train.log",), ("step0-safeguard.txt",)):
        assert has(r.problems, *needles), (needles, r.problems)
    assert len(r.problems) >= 7
    assert not has(r.problems, "cannot be read"), r.problems  # a missing file is named, never a crash in a check
    out = r.render()
    assert re.search(r"land-vm: NOT PASSING, \d+ problems:", out)
    for i in range(1, len(r.problems) + 1):  # numbered, all of them printed
        assert f" {i}. " in out
    assert (failing_dest(env) / "runbook-check.txt").is_file() and not (failing_dest(env) / "train.log").exists()


RUN_JSON_KEYS = {  # key -> a wrong value
    "driver_version": "580.196.11", "cuda_version": "Cuda compilation tools, release 13.4, V13.4.1",
    "container_toolkit_version": "1.19.0", "exporter_image": "nvcr.io/nvidia/k8s/dcgm-exporter:4.7.0-4.9.0",
    "exporter_digest": "sha256:" + "0" * 64, "exporter_repo_digest": "nvcr.io/nvidia/k8s/dcgm-exporter@sha256:" + "1" * 64,
    "instance_type": "g6.xlarge", "provider": "aws", "region": "us-east-1", "gpu_name": "Tesla T4",
    "hourly_usd": 0.8048, "simulated": True, "synthetic_workload": False,
    "run_id": "realvm-gcp-g2-standard-4-20270101T000000Z",
    "code_sha": "unknown",
    "gce_machine_type": "g2-standard-8", "gce_zone": "us-east1-b",  # D-26: what the VM's metadata server said
}


def test_the_pinned_run_json_keys_are_exactly_these():
    assert set(landvm.RUN_JSON_CHECKS) == set(RUN_JSON_KEYS)


@pytest.mark.parametrize("key", sorted(RUN_JSON_KEYS))
def test_a_wrong_run_json_value_is_a_problem_naming_the_key(env, key):
    p = problems_after(env, lambda: edit_json(env["run"] / "run.json", **{key: RUN_JSON_KEYS[key]}))
    assert has(p, f"run.json {key}"), p


@pytest.mark.parametrize("key", sorted(RUN_JSON_KEYS))
def test_a_missing_run_json_key_is_a_problem_naming_the_key(env, key):
    p = problems_after(env, lambda: drop_json_key(env["run"] / "run.json", key))
    assert has(p, f"run.json {key}"), p


@pytest.mark.parametrize("key,lookalike", [("simulated", 0), ("synthetic_workload", 1), ("hourly_usd", "0.7068"),
                                           ("hourly_usd", True), ("provider", ["gcp"])])
def test_a_value_that_only_looks_equal_is_still_wrong(env, key, lookalike):
    p = problems_after(env, lambda: edit_json(env["run"] / "run.json", **{key: lookalike}))
    assert has(p, f"run.json {key}"), p


def d25() -> str:
    return (ROOT / "docs" / "decisions.md").read_text().split("## D-25")[1].split("\n## ")[0]


def test_instance_type_is_the_one_d25_chose(env):
    assert landvm.INSTANCE_TYPE == "g2-standard-4" and landvm.PROVIDER == "gcp" and landvm.REGION == "us-central1"
    assert landvm.GPU_MODEL == "L4"  # the same GPU as the superseded AWS plan: the simulated-L4 comparison holds
    for text in ("g2-standard-4", "us-central1", "Google Cloud", "0.7068", "Now - I want to use GCP instead of AWS"):
        assert text in d25(), text


def test_the_superseded_aws_session_is_not_the_plan(env):
    """D-25: the owner moved the session to GCP; the AWS go is superseded, so an AWS session is not the plan. It still
    lands (published pass or fail), labelled not passing, with each mismatch named."""
    edit_json(env["run"] / "run.json", provider="aws", instance_type="g6.xlarge", region="us-east-1",
              hourly_usd=0.8048)
    r = land(env)
    assert r.status == "NOT-PASSING" and r.exit_code == 1 and r.dest == failing_dest(env)
    for key, want in (("provider", "'gcp'"), ("instance_type", "'g2-standard-4'"), ("region", "'us-central1"),
                      ("hourly_usd", "'0.7068 (D-25)'")):
        assert has(r.problems, f"run.json {key}=", f"expected {want}"), (key, r.problems)
    assert r.cost["usd"] == 1.06  # costed at the plan's rate; the row names what actually ran
    assert "AWS g6.xlarge us-east-1" in r.row


REQUIRED_FILES = ["comparison.json", "dcgm-first-scrape.prom", "dcgm-labels.json", "dcgm.jsonl", "ibench.log",
                  "phases.jsonl", "run.json", "runbook-check.txt", "train.log"]


def test_the_required_files_are_these():
    assert set(landvm.REQUIRED_RUN_FILES) == set(REQUIRED_FILES) and landvm.REQUIRED_RUN_DIRS == frozenset({"ibench"})


@pytest.mark.parametrize("name", REQUIRED_FILES + ["ibench"])
def test_a_missing_file_is_a_problem_naming_it(env, name):
    def drop():
        p = env["run"] / name
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    p = problems_after(env, drop)
    assert has(p, name, "missing"), p


PHASES = ["idle-start", "train", "idle-gap", "infer-load", "infer", "idle-end"]


def test_the_phases_are_those_05_workloads_writes():
    assert list(landvm.REQUIRED_PHASES) == PHASES
    script = (ROOT / "runbook" / "05-workloads.sh").read_text()
    written = re.findall(r"^idle (idle-[a-z]+)", script, re.MULTILINE) + re.findall(r"^mark ([a-z-]+) ", script, re.MULTILINE)
    assert sorted(written) == sorted(PHASES)


@pytest.mark.parametrize("phase", PHASES)
def test_a_missing_phase_is_a_problem(env, phase):
    def drop():
        f = env["run"] / "phases.jsonl"
        f.write_text("".join(x + "\n" for x in f.read_text().splitlines() if json.loads(x)["phase"] != phase))
    p = problems_after(env, drop)
    assert has(p, "phases.jsonl", phase), p


def test_a_repeated_or_reversed_phase_is_a_problem(env):
    f = env["run"] / "phases.jsonl"
    lines = f.read_text().splitlines()
    p = problems_after(env, lambda: f.write_text("\n".join(lines + [lines[1]]) + "\n"))
    assert has(p, "phases.jsonl", "train", "more than once"), p
    f.write_text("\n".join(lines[:1] + lines[2:3] + lines[1:2] + lines[3:]) + "\n")  # train and idle-gap swapped
    wipe(env)
    r = land(env)
    assert has(r.problems, "phases.jsonl", "order") or has(r.problems, "phases.jsonl", "overlap"), r.problems


def test_a_phase_that_ends_before_it_starts_is_a_problem(env):
    f = env["run"] / "phases.jsonl"
    rows = [json.loads(x) for x in f.read_text().splitlines()]
    rows[1]["end_wall_s"] = rows[1]["start_wall_s"] - 1
    p = problems_after(env, lambda: f.write_text("".join(json.dumps(x) + "\n" for x in rows)))
    assert has(p, "phases.jsonl", "train", "ends before"), p


def rewrite_scrapes(env, fn):
    f = env["run"] / "dcgm.jsonl"
    rows = [json.loads(x) for x in f.read_text().splitlines()]
    f.write_text("".join(json.dumps(fn(r)) + "\n" for r in rows))
    (env["run"] / "comparison.json").write_text(json.dumps(realvm.compare(env["run"])))  # only the break can fail


def test_a_capture_with_a_hole_in_a_job_phase_is_a_problem(env):
    f = env["run"] / "dcgm.jsonl"
    lines = f.read_text().splitlines()

    def hole():
        f.write_text("\n".join(lines[:40] + lines[70:]) + "\n")
        (env["run"] / "comparison.json").write_text(json.dumps(realvm.compare(env["run"])))
    p = problems_after(env, hole)
    assert has(p, "DCGM capture covers 30 of 60 s of the train phase"), p
    assert landvm.MIN_COVERAGE == MIN_COVERAGE


NEW_NAMES = ["DCGM_FI_DEV_GPU_UTIL_RATIO", "DCGM_FI_DEV_FB_USED_BYTES", "DCGM_FI_DEV_FB_FREE_BYTES"]
OLD_NAMES = ["DCGM_FI_DEV_GPU_UTIL", "DCGM_FI_DEV_FB_USED", "DCGM_FI_DEV_FB_FREE"]


def test_the_metric_name_sets_are_these():
    assert list(landvm.RENAMED_METRICS) == NEW_NAMES and list(landvm.OLD_METRICS) == OLD_NAMES
    assert dict(zip(OLD_NAMES, NEW_NAMES)) == dict(zip(landvm.OLD_METRICS, landvm.RENAMED_METRICS))


@pytest.mark.parametrize("name", NEW_NAMES)
def test_a_first_scrape_without_a_renamed_metric_is_a_problem(env, name):
    f = env["run"] / "dcgm-first-scrape.prom"
    p = problems_after(env, lambda: f.write_text("".join(x + "\n" for x in f.read_text().splitlines()
                                                         if not x.startswith(name))))
    assert has(p, "dcgm-first-scrape.prom", name), p


@pytest.mark.parametrize("old,new", list(zip(OLD_NAMES, NEW_NAMES)))
def test_a_first_scrape_in_the_old_units_is_a_problem(env, old, new):
    f = env["run"] / "dcgm-first-scrape.prom"
    p = problems_after(env, lambda: f.write_text(f.read_text() + f'{old}{{gpu="0"}} 5\n'))
    assert has(p, "dcgm-first-scrape.prom", old, "old"), p


@pytest.mark.parametrize("old,new", list(zip(OLD_NAMES, NEW_NAMES)))
def test_scrapes_in_the_old_names_are_a_problem(env, old, new):
    def old_names(row):
        row["values"] = {k.replace(new, old) if k.startswith(new) else k: v for k, v in row["values"].items()}
        return row
    p = problems_after(env, lambda: rewrite_scrapes(env, old_names))
    assert has(p, "dcgm.jsonl", new) or has(p, "dcgm.jsonl", old), p


def test_a_unit_that_is_a_percent_or_a_mebibyte_count_is_a_problem(env):
    def percent(row):
        row["values"] = {k: (v * 100 if k.startswith("DCGM_FI_DEV_GPU_UTIL_RATIO") else v) for k, v in row["values"].items()}
        return row
    p = problems_after(env, lambda: rewrite_scrapes(env, percent))
    assert has(p, "dcgm.jsonl", "GPU_UTIL_RATIO", "0-1"), p
    shutil.rmtree(env["inc"])
    wipe(env)
    env["inc"] = build_incoming(env["tmp"] / "again")
    env["run"] = env["inc"] / RUN

    def mib(row):
        row["values"] = {k: (v / 2**20 if k.startswith("DCGM_FI_DEV_FB_USED_BYTES") else v) for k, v in row["values"].items()}
        return row
    p = problems_after(env, lambda: rewrite_scrapes(env, mib))
    assert has(p, "dcgm.jsonl", "FB_USED_BYTES", "MiB"), p


def test_a_run_json_that_is_not_an_object_is_a_problem(env):
    (env["run"] / "run.json").write_text("[1, 2]")
    r = land(env)
    assert has(r.problems, "run.json", "not a JSON object") and r.status == "NOT-PASSING"


def test_overlapping_phases_are_a_problem(env):
    f = env["run"] / "phases.jsonl"
    rows = [json.loads(x) for x in f.read_text().splitlines()]
    rows[3]["start_wall_s"] = rows[1]["end_wall_s"] - 30  # infer-load starts while train still runs
    p = problems_after(env, lambda: f.write_text("".join(json.dumps(x) + "\n" for x in rows)))
    assert has(p, "phases.jsonl", "overlap"), p


def test_the_coverage_line_is_ninety_percent_of_the_phase(env):
    f = env["run"] / "dcgm.jsonl"
    lines = f.read_text().splitlines()

    def drop(n):  # n scrapes out of the 60 of the train phase (lines 10..69)
        f.write_text("\n".join(lines[:10] + lines[10 + n:]) + "\n")
        (env["run"] / "comparison.json").write_text(json.dumps(realvm.compare(env["run"])))
    drop(6)  # 54 of 60 is exactly 90%
    assert land(env).status == "PASS"
    wipe(env)
    drop(7)
    assert has(land(env).problems, "DCGM capture covers 53 of 60 s of the train phase")


def test_the_job_must_have_run_for_some_time_and_some_steps(env):
    for end in ('{"event": "end", "wall_s": 5.0, "steps": 0}', '{"event": "end", "wall_s": 0, "steps": 9}',
                '{"event": "end", "wall_s": "5", "steps": 9}', '{"event": "start", "wall_s": 5, "steps": 9}',
                '{"event": "end", "wall_s": 5, "steps": "9"}', '{"event": "end", "wall_s": 5, "steps": true}',
                '{"event": "end", "wall_s": true, "steps": 9}'):
        wipe(env)
        (env["run"] / "train.log").write_text(end + "\n")
        assert has(land(env).problems, "train.log", "no end event"), end


def test_other_json_lines_in_the_train_log_are_ignored(env):
    (env["run"] / "train.log").write_text('5\nnull\n[1, 2]\n"text"\n' + TRAIN_LOG)
    assert land(env).status == "PASS"


def test_step0_tolerances_are_one_second_and_one_minute(env):
    def verdict(text):
        wipe(env)
        set_step0(env, text)
        return land(env).problems

    one = block(S0 + 3, S0 + 3 + 239 * 60)
    assert not has(verdict(one.replace(f"USEC={int((S0 + 3 + 239 * 60) * 1e6)}", f"USEC={int((D0 + 1) * 1e6)}")),
                   "after the deadline")
    assert has(verdict(one.replace(f"USEC={int((S0 + 3 + 239 * 60) * 1e6)}", f"USEC={int((D0 + 2) * 1e6)}")),
               "after the deadline")
    assert not has(verdict(block(S0 + 3, S0 + 3 + 239 * 60, deadline=S0 + 3 + 14400 + 60)), "240 min")
    assert has(verdict(block(S0 + 3, S0 + 3 + 239 * 60, deadline=S0 + 3 + 14400 + 61)), "240 min")
    ok_start = block(S0 + 3, S0 + 3 + 239 * 60)
    assert not has(verdict(ok_start), "launch")


def test_the_launch_time_has_a_minute_of_slack_and_no_more(env):
    late = iso(S0 + 3 + 60)  # launch exactly 60 s after step 0 ran
    assert not has(land(env, start=late).problems, "before the launch time")
    wipe(env)
    assert has(land(env, start=iso(S0 + 3 + 61)).problems, "before the launch time")


def test_a_clock_before_the_launch_gives_zero_hours_not_negative(env):
    r = land(env, end=None, now=datetime.fromtimestamp(T0 - 9000, UTC))
    assert r.cost["hours"] == 0 and r.cost["usd"] == 0 and r.cost["row_hours"] == 0


def test_a_now_without_a_time_zone_is_refused(env):
    with pytest.raises(landvm.Refused, match="UTC"):
        land(env, now=datetime(2027, 1, 15, 9, 0))


def test_a_missing_compute_log_and_an_unreadable_cost_cell_do_not_break_the_total(env):
    log = env["root"] / "docs" / "compute-log.md"
    log.write_text(LOG_HEADER + log_row("realvm-gcp-g2-standard-4-20261201T000000Z", "n/a"))
    assert land(env).cost["prior_usd"] == 0
    wipe(env)
    log.unlink()
    assert land(env).cost["total_usd"] == pytest.approx(1.06)


def test_the_gates_file_must_have_the_tests_command(env):
    (env["root"] / "harness" / "gates.tsv").write_text("name\twhen\tcommand\nlint\tboth\tuv run ruff check .\n")
    with pytest.raises(landvm.Refused, match="no `tests` gate"):
        land(env)


def test_a_not_passing_earlier_session_counts_as_an_earlier_session(env):
    other = env["root"] / "results" / "real-vm" / "not-passing" / "realvm-gcp-g2-standard-4-20261201T000000Z"
    other.mkdir(parents=True)
    (other / "run.json").write_text("{}")
    assert any("1 earlier session" in w for w in land(env).warnings)


def test_a_stale_comparison_json_is_a_problem(env):
    (env["run"] / "comparison.json").write_text("{}")
    r = land(env)
    assert has(r.problems, "comparison.json", "differs from a fresh"), r.problems
    wipe(env)
    (env["run"] / "comparison.json").write_text("not json at all")
    assert has(land(env).problems, "comparison.json")


def test_a_comparison_made_from_the_old_names_is_a_problem(env):
    comp = json.loads((env["run"] / "comparison.json").read_text())
    for w in comp["windows"]:
        for m in w["metrics"].values():
            m["real_source"] = m["real_source"].replace("_RATIO", "").replace("_BYTES", "")
    p = problems_after(env, lambda: (env["run"] / "comparison.json").write_text(json.dumps(comp)))
    assert has(p, "comparison.json"), p


CHECKS = ["nvidia-smi", "cuda-samples", "gpu-container", "dcgm-exporter"]


def test_the_runbook_check_names_and_vendor_strings_are_the_runbooks():
    assert list(landvm.RUNBOOK_CHECKS) == CHECKS
    assert landvm.DEVICEQUERY_OK == VENDOR_OUTPUT["deviceQuery"][0] and landvm.VECTORADD_OK == VENDOR_OUTPUT["vectorAdd"][0]
    assert "Test PASSED" not in landvm.VECTORADD_OK
    check = (ROOT / "runbook" / "runbook-check.sh").read_text()
    for name in CHECKS:
        assert f"result PASS {name} " in check
    assert "ALL 4 CHECKS PASSED" == landvm.ALL_PASSED and landvm.ALL_PASSED in check


@pytest.mark.parametrize("name", CHECKS)
def test_a_runbook_check_that_is_missing_or_failed_is_a_problem(env, name):
    f = env["run"] / "runbook-check.txt"
    lines = f.read_text().splitlines()
    p = problems_after(env, lambda: f.write_text("".join(x + "\n" for x in lines if not x.startswith(f"PASS {name}"))))
    assert has(p, "runbook-check.txt", name), p
    f.write_text("".join((x.replace("PASS", "FAIL", 1) if x.startswith(f"PASS {name}") else x) + "\n" for x in lines))
    wipe(env)
    p = land(env).problems
    assert has(p, "runbook-check.txt", f"FAIL {name}"), p


def test_vectoradd_must_print_the_vendors_success_line(env):
    f = env["run"] / "runbook-check.txt"
    good = f.read_text()
    for bad in (good.replace("Unified Memory: CPU and GPU answers match", "Test PASSED"),
                good.replace("vectorAdd: Unified Memory: CPU and GPU answers match",
                             "vectorAdd: Unified Memory: Error - CPU and GPU answers do not match"),
                good.replace("deviceQuery: Result = PASS", "deviceQuery: Result = FAIL")):
        f.write_text(bad)
        p = land(env, root=build_root(env["tmp"] / "x")).problems if False else None
        shutil.rmtree(env["root"] / "results" / "real-vm", ignore_errors=True)
        p = land(env).problems
        assert has(p, "runbook-check.txt", "cuda-samples"), (bad, p)
        shutil.rmtree(env["root"] / "results" / "real-vm", ignore_errors=True)


def test_the_check_must_end_in_all_four_passed_and_name_the_pinned_driver(env):
    f = env["run"] / "runbook-check.txt"
    good = f.read_text()
    f.write_text(good.replace("ALL 4 CHECKS PASSED\n", ""))
    assert has(land(env).problems, "runbook-check.txt", "ALL 4 CHECKS PASSED")
    shutil.rmtree(env["root"] / "results" / "real-vm")
    f.write_text(good.replace("driver 620.70.10", "driver 580.1.1"))
    assert has(land(env).problems, "runbook-check.txt", "driver 580.1.1")


def test_the_synthetic_workloads_must_have_run(env):
    run = env["run"]
    (run / "train.log").write_text('{"event": "progress", "steps": 5}\n')
    assert has(land(env).problems, "train.log", "end")
    shutil.rmtree(env["root"] / "results" / "real-vm")
    (run / "train.log").write_text('{"event": "end", "wall_s": 0, "steps": 0}\n')
    assert has(land(env).problems, "train.log")
    shutil.rmtree(env["root"] / "results" / "real-vm")
    (run / "train.log").write_text(TRAIN_LOG)
    (run / "ibench.log").write_text("")
    assert has(land(env).problems, "ibench.log", "empty")


@pytest.mark.parametrize("edit,why", [
    ({"simulated": True}, "simulated"), ({"simulated": 0}, "simulated"), ({"engine": "mock"}, "engine"), ({"engine_version": "0.1.0"}, "engine_version"),
    ({"model": "other/model"}, "model")])
def test_the_ibench_run_must_be_a_real_vllm_run(env, edit, why):
    raw = next((env["run"] / "ibench" / "raw").iterdir())
    p = problems_after(env, lambda: edit_json(raw / "run.json", **edit))
    assert has(p, "ibench", why), p


def test_the_ibench_run_needs_requests_and_at_least_one_ok(env):
    raw = next((env["run"] / "ibench" / "raw").iterdir())
    (raw / "requests.jsonl").write_text('{"req_id": 1, "ok": false}\n')
    assert has(land(env).problems, "ibench", "no ok request")
    shutil.rmtree(env["root"] / "results" / "real-vm")
    (raw / "requests.jsonl").unlink()
    assert has(land(env).problems, "ibench", "requests.jsonl")
    shutil.rmtree(env["root"] / "results" / "real-vm")
    shutil.rmtree(env["run"] / "ibench" / "raw")
    assert has(land(env).problems, "ibench", "no run")


# ---- the auto-shutdown evidence (step 0) ---------------------------------------------------------------------------

STEP0_KEYS = ["deadline", "now", "USEC", "MODE"]


def test_the_step0_keys_are_these():
    assert list(landvm.STEP0_KEYS) == STEP0_KEYS


def set_step0(env, text):
    (env["inc"] / "step0-safeguard.txt").write_text(text)


@pytest.mark.parametrize("key", STEP0_KEYS)
def test_step0_evidence_missing_a_key_is_a_problem(env, key):
    skip = {"USEC": "USEC", "MODE": "MODE", "now": "now", "deadline": "deadline"}[key]
    p = problems_after(env, lambda: set_step0(env, step0_text(skip=skip)))
    assert has(p, "step0-safeguard.txt"), p


def test_step0_evidence_must_show_a_power_off_not_a_reboot(env):
    p = problems_after(env, lambda: set_step0(env, step0_text(mode="reboot")))
    assert has(p, "step0-safeguard.txt", "MODE=poweroff"), p


def test_step0_evidence_must_schedule_it_by_the_deadline(env):
    late = block(S0 + 3, D0 + 600)  # a schedule after the deadline
    p = problems_after(env, lambda: set_step0(env, late))
    assert has(p, "step0-safeguard.txt", "after the deadline"), p


def test_step0_evidence_deadline_must_be_one_window_not_more(env):
    long = block(S0 + 3, S0 + 3 + 239 * 60, deadline=S0 + 3 + 400 * 60)
    p = problems_after(env, lambda: set_step0(env, long))
    assert has(p, "step0-safeguard.txt", "240 min"), p


def test_step0_evidence_deadline_must_not_move_between_runs(env):
    moved = block(S0 + 3, S0 + 3 + 239 * 60) + block(S0 + 1500, D0 + 1200, deadline=D0 + 1200)
    p = problems_after(env, lambda: set_step0(env, moved))
    assert has(p, "step0-safeguard.txt", "deadline moved"), p


def test_step0_evidence_that_is_garbage_or_empty_is_a_problem(env):
    for text in ("", "all good\n", "deadline=soon\nnow=later\nMODE=poweroff\n"):
        set_step0(env, text)
        assert has(land(env).problems, "step0-safeguard.txt"), text
        shutil.rmtree(env["root"] / "results" / "real-vm")


def test_step0_must_have_run_after_launch_and_before_the_measured_session(env):
    early = block(S0 + 3 - 7200, S0 + 3 + 239 * 60 - 7200, deadline=D0 - 7200)  # 2 h before the launch
    p = problems_after(env, lambda: set_step0(env, early))
    assert has(p, "step0-safeguard.txt", "launch"), p
    shutil.rmtree(env["root"] / "results" / "real-vm" / "not-passing")
    late = block(T0 + 30, T0 + 30 + 239 * 60, deadline=T0 + 30 + 14400)  # armed after the measured session began
    p = land(env, source=_with_step0(env, late)).problems
    assert has(p, "step0-safeguard.txt", "measured"), p


def _with_step0(env, text):
    set_step0(env, text)
    return env["inc"]


def test_a_single_step0_run_is_a_warning_not_a_failure(env):
    set_step0(env, block(S0 + 3, S0 + 3 + 239 * 60))
    r = land(env)
    assert r.status == "PASS" and any("after the reboot" in w for w in r.warnings), r.warnings


# ---- the cloud's own launch record (D-26) ------------------------------------------------------------------------------

def set_launch(env, rec: dict | None = None, text: str | None = None):
    (env["inc"] / "launch-check.yaml").write_text(text if text is not None else launch_yaml(rec))


def sched(**kw):
    return lambda r: r | {"scheduling": r["scheduling"] | kw}


def drop_path(rec: dict, path: str) -> dict:
    rec = json.loads(json.dumps(rec))
    *parents, last = path.split(".")
    d = rec
    for k in parents:
        d = d[k]
    d.pop(last)
    return rec


# field -> (where it sits in gcloud's record, a wrong value, a needle the problem must show)
LAUNCH_CASES = {
    "machineType": ("machineType", lambda r: r | {"machineType": r["machineType"].replace("g2-standard-4", "g2-standard-8")},
                    "'g2-standard-8'"),
    "zone": ("zone", lambda r: r | {"zone": r["zone"].replace("us-central1-a", "us-central1-f")}, "'us-central1-f'"),
    "provisioningModel": ("scheduling.provisioningModel", sched(provisioningModel="SPOT"), "'SPOT'"),
    "instanceTerminationAction": ("scheduling.instanceTerminationAction", sched(instanceTerminationAction="STOP"),
                                  "'STOP'"),
    "maxRunDuration": ("scheduling.maxRunDuration", sched(maxRunDuration={"seconds": "28800"}), "28800"),
    "onHostMaintenance": ("scheduling.onHostMaintenance", sched(onHostMaintenance="MIGRATE"), "'MIGRATE'"),
    "automaticRestart": ("scheduling.automaticRestart", sched(automaticRestart=True), "True"),
    "enableSecureBoot": ("shieldedInstanceConfig.enableSecureBoot",
                         lambda r: r | {"shieldedInstanceConfig": r["shieldedInstanceConfig"] | {"enableSecureBoot": True}},
                         "True"),
    "creationTimestamp": ("creationTimestamp", lambda r: r | {"creationTimestamp": gcloud_time(T0 - 4200 + 600)},
                          "600 s"),
}


def test_the_launch_checks_are_exactly_these():
    assert set(landvm.LAUNCH_CHECKS) == set(LAUNCH_CASES)
    assert landvm.LAUNCH_FILE == "launch-check.yaml" and landvm.LAUNCH_JSON == "launch-check.json"
    assert landvm.LAUNCH_ZONES == ("us-central1-a", "us-central1-b", "us-central1-c")  # the plan's region (D-25)
    assert landvm.LAUNCH_ZONES == landvm.REGIONS["us-central1"].zones
    assert landvm.MAX_RUN_S == 14400 and landvm.LAUNCH_MAX_BYTES == 64 * 1024


@pytest.mark.parametrize("field", sorted(LAUNCH_CASES))
def test_a_launch_record_that_differs_from_the_plan_is_a_problem_naming_the_field(env, field):
    _, edit, needle = LAUNCH_CASES[field]
    p = problems_after(env, lambda: set_launch(env, edit(launch_record())))
    assert has(p, "launch-check.yaml", field, needle), p
    rec = json.loads((failing_dest(env) / "launch-check.json").read_text())  # still landed, reduced, labelled
    assert PROJECT not in json.dumps(rec) and not (failing_dest(env) / "launch-check.yaml").exists()


@pytest.mark.parametrize("field", sorted(LAUNCH_CASES))
def test_a_launch_record_missing_a_field_is_a_problem_naming_it(env, field):
    path, _, _ = LAUNCH_CASES[field]
    p = problems_after(env, lambda: set_launch(env, drop_path(launch_record(), path)))
    assert has(p, "launch-check.yaml", field, "missing"), p


@pytest.mark.parametrize("field,lookalike", [
    ("maxRunDuration", {"seconds": "14400.0"}), ("maxRunDuration", {"seconds": True}), ("maxRunDuration", "4h"),
    ("automaticRestart", "false"), ("automaticRestart", 0), ("instanceTerminationAction", "delete"),
    ("onHostMaintenance", ["TERMINATE"])])
def test_a_launch_value_that_only_looks_right_is_still_wrong(env, field, lookalike):
    rec = launch_record()
    rec["scheduling"] = rec["scheduling"] | {field: lookalike}
    if isinstance(lookalike, list):  # a list is not the plain gcloud yaml this tool reads at all
        p = problems_after(env, lambda: set_launch(env, rec))
        assert has(p, "launch-check.yaml", "list"), p
        return
    p = problems_after(env, lambda: set_launch(env, rec))
    assert has(p, "launch-check.yaml", field), p


def test_secure_boot_missing_with_its_whole_section_is_a_problem(env):
    rec = launch_record()
    rec.pop("shieldedInstanceConfig")
    p = problems_after(env, lambda: set_launch(env, rec))
    assert has(p, "launch-check.yaml", "enableSecureBoot", "missing"), p


@pytest.mark.parametrize("zone", ["us-central1-a", "us-central1-b", "us-central1-c"])
def test_each_l4_zone_of_the_region_passes_when_the_vm_agrees(env, zone):
    base = "https://www.googleapis.com/compute/v1/projects/" + PROJECT
    set_launch(env, launch_record(zone=f"{base}/zones/{zone}",
                                  machineType=f"{base}/zones/{zone}/machineTypes/g2-standard-4"))
    edit_json(env["run"] / "run.json", gce_zone=zone)
    r = land(env)
    assert (r.status, r.problems) == ("PASS", [])
    assert json.loads((passing_dest(env) / "launch-check.json").read_text())["zone"] == zone


def test_the_maximum_run_duration_may_be_a_number_too(env):
    set_launch(env, sched(maxRunDuration={"seconds": 14400})(launch_record()))
    assert land(env).status == "PASS"


def test_the_vm_and_the_launch_record_must_agree_on_the_zone_and_machine_type(env):
    """D-26: run.json's gce_* come from the VM's metadata server; the launch record from the laptop. Both must be the
    one VM."""
    base = "https://www.googleapis.com/compute/v1/projects/" + PROJECT
    set_launch(env, launch_record(zone=f"{base}/zones/us-central1-b"))  # the record says b, the VM says a
    r = land(env)
    assert r.status == "NOT-PASSING" and has(r.problems, "gce_zone", "'us-central1-a'", "launch-check.yaml",
                                              "'us-central1-b'"), r.problems
    wipe(env)
    set_launch(env)
    edit_json(env["run"] / "run.json", gce_machine_type="g2-standard-8")
    r = land(env)
    assert has(r.problems, "gce_machine_type", "launch-check.yaml", "'g2-standard-4'"), r.problems


@pytest.mark.parametrize("offset,ok", [(-61, False), (-60, True), (0, True), (60, True), (61, False)])
def test_start_must_be_the_launch_records_creation_time_within_a_minute(env, offset, ok):
    set_launch(env, launch_record(creationTimestamp=gcloud_time(T0 - 4200 + offset)))
    r = land(env)
    assert has(r.problems, "launch-check.yaml", "creationTimestamp") is not ok, r.problems
    assert (r.status == "PASS") is ok


def test_a_creation_time_without_a_zone_or_not_a_time_is_a_problem(env):
    for bad in ("2027-01-15T07:00:00", "yesterday", "2027-13-40T99:00:00Z"):
        wipe(env)
        set_launch(env, launch_record(creationTimestamp=bad))
        assert has(land(env).problems, "launch-check.yaml", "creationTimestamp"), bad


def test_a_session_without_the_launch_record_lands_as_not_passing(env):
    p = problems_after(env, lambda: (env["inc"] / "launch-check.yaml").unlink())
    assert has(p, "launch-check.yaml", "missing", "README"), p
    assert not (failing_dest(env) / "launch-check.json").exists()


LAUNCH_UNREADABLE = {  # why -> the file's text
    "anchor": "scheduling: &s\n  automaticRestart: false\n",
    "alias": "a: 1\nb: *x\n",
    "tag": "creationTimestamp: !!python/object:os.system 'x'\n",
    "list": "scheduling:\n- automaticRestart: false\n",
    "flow": "scheduling: {automaticRestart: false}\n",
    "block scalar": "status: |\n  RUNNING\n",
    "duplicate": "status: RUNNING\nstatus: STOPPED\n",
    "tab": "scheduling:\n\tautomaticRestart: false\n",
    "indent": "scheduling:\n  automaticRestart: false\n   onHostMaintenance: TERMINATE\n",
    "not a mapping": "just some words\n",
    "empty": "",
    "UTF-8": None,  # bytes below
    "64 KiB": None,
    "too deep": "a:\n  b:\n    c:\n      d:\n        e: 1\n",
    "second document": "status: RUNNING\n---\nstatus: STOPPED\n",
}


@pytest.mark.parametrize("why", sorted(LAUNCH_UNREADABLE))
def test_a_launch_record_that_is_not_plain_gcloud_yaml_is_a_problem_not_a_crash(env, why):
    f = env["inc"] / "launch-check.yaml"
    if why == "UTF-8":
        f.write_bytes(b"status: \xff\xfe RUNNING\n")
    elif why == "64 KiB":
        f.write_text(launch_yaml() + "".join(f"k{i}: {'x' * 60}\n" for i in range(1100)))
    else:
        f.write_text(LAUNCH_UNREADABLE[why])
    r = land(env)
    assert r.status == "NOT-PASSING" and has(r.problems, "launch-check.yaml", why), r.problems
    assert not (failing_dest(env) / "launch-check.json").exists()  # nothing derived from a record it cannot read
    assert not has(r.problems, "cannot be read: "), r.problems  # named, never a crash inside a check


def test_the_parser_reads_what_gcloud_prints(env):
    """gcloud's yaml: an optional document start, quoted int64 strings, 'single' and "double" quotes, comments."""
    text = ("---\n# gcloud compute instances describe gcs-n51\n" + launch_yaml()
            .replace("status: RUNNING", 'status: "RUNNING"  # quoted twice'))
    set_launch(env, text=text)
    r = land(env)
    assert (r.status, r.problems) == ("PASS", [])


def test_the_landed_launch_record_is_identical_on_a_re_run(env):
    land(env)
    first = (passing_dest(env) / "launch-check.json").read_bytes()
    again = land(env)
    assert any("already landed" in n for n in again.notes)
    assert (passing_dest(env) / "launch-check.json").read_bytes() == first
    set_launch(env, launch_record(status="STOPPING"))  # a different launch record is a different landing
    with pytest.raises(landvm.Refused, match="already landed"):
        land(env)


# ---- the region: us-central1 first, then the D-27 fallbacks, each at its own price ------------------------------------

# region -> (listed $/h for g2-standard-4, pd-balanced $/GiB-month, all in $/h, plan $, 4 h cap $): Google's pricing
# pages fetched 2026-12-08 (D-27). Disk = $/GiB-month / 730 h x 100 GiB; IPv4 $0.005/h in every region.
D27_NUMBERS = {
    "us-central1": (0.706832276, 0.10, 0.7255, 1.81, 2.90),
    "us-east4": (0.704517824, 0.11, 0.7246, 1.81, 2.90),
    "us-east1": (0.706832276, 0.10, 0.7255, 1.81, 2.90),
    "us-west1": (0.706832276, 0.10, 0.7255, 1.81, 2.90),
}


def test_the_d27_regions_are_these_in_this_order():
    assert landvm.REGION_ORDER == ("us-central1", "us-east4", "us-east1", "us-west1")
    assert list(landvm.REGIONS) == list(landvm.REGION_ORDER) == list(D27_REGIONS)
    for name, r in landvm.REGIONS.items():
        listed, disk_month, all_in, plan, cap = D27_NUMBERS[name]
        assert (r.hourly_usd, r.zones) == D27_REGIONS[name], name  # the contract test's own copy
        assert r.listed_usd == listed and r.hourly_usd == round(listed, 4) and r.disk_usd_gib_month == disk_month
        assert r.disk_usd_h == round(disk_month / 730 * 100, 4)
        assert round(r.all_in_usd_h, 4) == all_in and r.plan_usd == plan and r.cap_usd == cap, name
        assert r.cap_usd == round(4 * r.all_in_usd_h, 2) and r.plan_usd == round(2.5 * r.all_in_usd_h, 2)
        assert all(z.rsplit("-", 1)[0] == name for z in r.zones), name  # every zone belongs to its region
    p = landvm.REGIONS[landvm.REGION]
    assert (p.hourly_usd, p.disk_usd_h, p.all_in_usd_h, p.plan_usd, p.cap_usd) == (
        landvm.HOURLY_USD, landvm.DISK_USD_H, landvm.ALL_IN_USD_H, landvm.PLAN_USD, landvm.SESSION_CAP_USD)
    # worst case: every listed region's cap, two sessions (a failed one and its repeat) inside the $10
    assert 2 * max(r.cap_usd for r in landvm.REGIONS.values()) <= landvm.REPO_CAP_USD


def in_region(env, region: str, zone: str, *, hourly=None, gce_zone=None, launch_zone=None):
    """Make the fixture a session in `region`: run.json, the VM's own zone and the launch record."""
    base = "https://www.googleapis.com/compute/v1/projects/" + PROJECT
    lz = launch_zone or zone
    edit_json(env["run"] / "run.json", region=region, gce_zone=gce_zone or zone,
              hourly_usd=landvm.REGIONS[region].hourly_usd if hourly is None and region in landvm.REGIONS
              else hourly)
    set_launch(env, launch_record(zone=f"{base}/zones/{lz}", machineType=f"{base}/zones/{lz}/machineTypes/g2-standard-4"))


@pytest.mark.parametrize("region,zone", [(r, z) for r, (_, zones) in D27_REGIONS.items() for z in zones])
def test_every_listed_region_and_zone_lands_at_that_regions_price(env, region, zone):
    in_region(env, region, zone)
    r = land(env)
    assert (r.status, r.problems) == ("PASS", []), (region, zone)
    reg = landvm.REGIONS[region]
    assert r.cost["region"] == region and r.cost["all_in_usd_h"] == reg.all_in_usd_h
    assert r.cost["compute_usd"] == pytest.approx(1.46 * reg.hourly_usd)
    assert r.cost["usd"] == round(1.46 * reg.all_in_usd_h, 2)
    assert f"${reg.hourly_usd}" in r.row and f"GCP g2-standard-4 {region}" in r.row
    out = r.render()
    assert f"${reg.all_in_usd_h:.4f}/h" in out and f"{reg.plan_usd:.2f}" in out and f"{reg.cap_usd:.2f}" in out
    log = env["root"] / "docs" / "compute-log.md"  # and the contract test takes the drafted row as it is
    log.write_text(log.read_text() + r.row + "\n")
    assert real_run_problems(env["root"], passing_dest(env)) == []


def test_us_east4_is_priced_at_its_own_rate_not_the_plans():
    east4, central = landvm.REGIONS["us-east4"], landvm.REGIONS["us-central1"]
    assert east4.hourly_usd == 0.7045 and east4.disk_usd_h == 0.0151 and central.disk_usd_h == 0.0137
    assert round(east4.all_in_usd_h, 4) == 0.7246 != round(central.all_in_usd_h, 4)


@pytest.mark.parametrize("case,setup,needles", [
    ("an unlisted region at its own price", {"region": "us-west4", "zone": "us-west4-a", "hourly": 0.7961},
     [("run.json region=", "us-central1"), ("launch-check.yaml zone", "us-west4-a"), ("run.json gce_zone", "us-west4-a")]),
    ("a listed region at the plan's price", {"region": "us-east4", "zone": "us-east4-a", "hourly": 0.7068},
     [("run.json hourly_usd=0.7068", "0.7045", "us-east4")]),
    ("the plan's region at a fallback's price", {"region": "us-central1", "zone": "us-central1-a", "hourly": 0.7045},
     [("run.json hourly_usd=0.7045", "0.7068", "us-central1")]),
    ("a launch zone outside the chosen region", {"region": "us-east4", "zone": "us-east4-a", "gce_zone": "us-central1-a", "launch_zone": "us-central1-a"},
     [("launch-check.yaml zone", "us-central1-a", "us-east4"), ("run.json gce_zone", "us-central1-a", "us-east4")]),
    ("the VM in another zone of the region than the record", {"region": "us-east4", "zone": "us-east4-a", "gce_zone": "us-east4-c"},
     [("run.json gce_zone='us-east4-c'", "launch-check.yaml", "'us-east4-a'")]),
    ("a zone of the region that offers no G2", {"region": "us-east4", "zone": "us-east4-b"},
     [("launch-check.yaml zone", "us-east4-b"), ("run.json gce_zone", "us-east4-b")]),
    ("a fallback's zone with the plan's region", {"region": "us-central1", "zone": "us-east1-b"},
     [("launch-check.yaml zone", "us-east1-b", "us-central1"), ("run.json gce_zone", "us-east1-b", "us-central1")]),
    ("two fallbacks mixed", {"region": "us-east1", "zone": "us-east1-b", "launch_zone": "us-west1-a", "gce_zone": "us-west1-a"},
     [("launch-check.yaml zone", "us-west1-a", "us-east1"), ("run.json gce_zone", "us-west1-a", "us-east1")]),
    ("a region name that is not text", {"region": "us-east4", "zone": "us-east4-a"}, None),
])
def test_region_price_and_zone_must_agree_with_each_other_and_the_list(env, case, setup, needles):
    if needles is None:  # the region key itself wrong in type: named, never a crash in the price lookup
        in_region(env, **setup)
        edit_json(env["run"] / "run.json", region=["us-east4"])
        p = problems_after(env, lambda: None)
        assert has(p, "run.json region=") and has(p, "run.json hourly_usd") and not has(p, "cannot be read"), p
        return
    in_region(env, **setup)
    p = problems_after(env, lambda: None)
    for n in needles:
        assert has(p, *n), (case, n, p)


def test_an_unlisted_region_is_costed_at_the_launch_zones_region_or_the_plans(env):
    in_region(env, "us-east4", "us-east4-a")
    edit_json(env["run"] / "run.json", region="mars-1")  # the record still shows us-east4: priced there
    r = land(env)
    assert r.status == "NOT-PASSING" and r.cost["region"] == "us-east4"
    wipe(env)
    in_region(env, "us-west4", "us-west4-a", hourly=0.7961)  # nothing listed anywhere: the plan's price, flagged
    r = land(env)
    assert r.cost["region"] == "us-central1" and r.cost["all_in_usd_h"] == landvm.ALL_IN_USD_H


def test_the_readme_documents_the_fallback_regions_and_their_subnets():
    readme = (ROOT / "runbook" / "README.md").read_text()
    flat = " ".join(readme.split())
    launch, s5, s7 = readme_section("Launch"), readme_step(5), readme_step(7)
    for i, (name, r) in enumerate(landvm.REGIONS.items()):
        assert name in flat and f"${r.listed_usd}" in flat and f"{r.hourly_usd}" in flat, name
        if name == landvm.REGION:
            continue
        cmd = (f"gcloud compute networks subnets create gcs-n51-subnet-{name} --network=gcs-n51-net "
               f"--region={name} --range=10.10.{i}.0/24")
        assert cmd in readme, cmd
        assert f"gcloud compute networks subnets delete gcs-n51-subnet-{name} --region={name}" in s7, name
        assert f"GCS_REGION={name} GCS_HOURLY_USD={r.hourly_usd}" in readme, name
    assert "--subnet=$SUBNET" in launch and "SUBNET=gcs-n51-subnet" in launch and "REGION=us-central1" in launch
    assert "gcloud compute networks subnets list --network=gcs-n51-net" in s7
    assert "D-27" in s5 and "D-27" in launch
    assert "https://cloud.google.com/products/compute/pricing/accelerator-optimized" in readme


# B1 (review of a7a0a8a): `regions describe` takes no --filter; flatten the quotas and grep the L4 row instead
QUOTA_CHECK = ('gcloud compute regions describe $REGION --flatten=quotas '
               '--format="csv[no-heading](quotas.metric,quotas.limit,quotas.usage)" | grep \'^NVIDIA_L4_GPUS,\'')
STOP_RETRIES = ("Stop any create retry in another zone or region first; "
                "`gcloud compute instances list --filter=name=gcs-n51` must list nothing before you create.")


def fallback_steps() -> str:
    launch = readme_section("Launch")
    return launch[launch.index("**Fallback region (D-27):**"):launch.index("**The clock:**")]


def test_the_readme_regional_quota_check_is_a_command_gcloud_accepts():
    fb = fallback_steps()
    assert QUOTA_CHECK in fb
    flat = " ".join(fb.split())
    assert "`NVIDIA_L4_GPUS,1.0,0.0`" in flat and "the second field must be at least 1" in flat
    readme = (ROOT / "runbook" / "README.md").read_text().replace("\\\n", " ")  # continuation lines joined
    describes = [ln for ln in readme.splitlines() if re.search(r"\bgcloud\b.*\bdescribe\b", ln)]
    assert len(describes) >= 3  # the quota check, the launch check, project-info
    for ln in describes:
        assert "--filter" not in ln, ln  # gcloud rejects --filter on describe commands


def test_the_readme_fallback_stops_other_create_retries_first():
    """M2 (review of a7a0a8a): a create retry still running elsewhere could make a second paid VM."""
    fb = fallback_steps()
    flat = " ".join(fb.split())
    assert STOP_RETRIES in flat
    assert re.search(r"^0\. Stop any create retry", fb, re.MULTILINE)
    assert flat.index(STOP_RETRIES) < flat.index(QUOTA_CHECK)


def test_the_readme_fallback_minor_fixes_are_in_place(tmp_path):
    fb, launch, s7, s8 = fallback_steps(), readme_section("Launch"), readme_step(7), readme_step(8)
    # m3: the variables are set first, then the quota and subnet commands use $REGION
    subnet = "gcloud compute networks subnets create gcs-n51-subnet-$REGION --network=gcs-n51-net --region=$REGION"
    sets = fb.index("REGION=us-east4")
    assert subnet in fb and sets < fb.index(QUOTA_CHECK) and sets < fb.index(subnet)
    assert "subnets create gcs-n51-subnet-us-" not in fb  # no hard-coded region left in the fallback steps
    # m2: ZONE, VM, REGION and SUBNET go to a file outside $IN, sourced after every new shell
    flat_launch = " ".join(launch.split())
    assert "source ~/gcs-n51-session.env" in flat_launch and "after every new shell" in flat_launch
    assert "$IN/gcs-n51-session.env" not in launch
    writers = [ln for ln in launch.splitlines() if ln.rstrip().endswith("> ~/gcs-n51-session.env")]
    assert len(writers) == 2  # at Launch, and again in a fallback region
    assert launch.index(writers[0].strip()) < launch.index("gcloud compute instances create")
    for w in writers:  # it writes the four values, and sourcing it gives them back
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "ZONE": "us-east4-c", "VM": "gcs-n51",
               "REGION": "us-east4", "SUBNET": "gcs-n51-subnet-us-east4"}
        subprocess.run(["bash", "-c", w], env=env, check=True, timeout=30)
        out = subprocess.run(["bash", "-c", '. ~/gcs-n51-session.env; echo "$ZONE $VM $REGION $SUBNET"'],
                             env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}, capture_output=True, text=True,
                             check=True, timeout=30).stdout
        assert out == "us-east4-c gcs-n51 us-east4 gcs-n51-subnet-us-east4\n", w
    # m1: a fallback subnet is deleted only if it was made
    for name in landvm.REGIONS:
        if name == landvm.REGION:
            continue
        line = next(ln for ln in s7.splitlines() if f"subnets delete gcs-n51-subnet-{name} " in ln)
        assert line.rstrip().endswith("# only if you made it"), line
    # m4: the console way names the fallback region, its zone and its subnet
    console = " ".join(launch[launch.index("The console way (fallback only)"):launch.index("**Check the cap")].split())
    assert "D-27" in console and "gcs-n51-subnet-<region>" in console and "its zone" in console
    # m5: the compute-log row names the region the session ran in
    assert "`GCP g2-standard-4 <region>`" in s8 and "GCP g2-standard-4 us-central1" not in s8


def test_the_untested_gcloud_line_is_a_lesson_and_a_fallback_launch_needs_its_own_go():
    lessons = (ROOT / "docs" / "lessons.md").read_text()
    l18 = " ".join(lessons.split("## L-18")[1].split("\n## ")[0].split())
    for text in ("gcloud", "--filter", "read-only", "untested", "READY", "describe"):
        assert text in l18, text
    state = " ".join((ROOT / "specs" / "N5.1-realvm" / "RUN-STATE.md").read_text().split())
    assert ("fallback-region launch needs the owner's go recorded in the owner's own words, and the orchestrator "
            "records it") in state


def test_the_em_decision_on_fallback_regions_is_recorded():
    d = (ROOT / "docs" / "decisions.md").read_text()
    assert d.index("## D-27") < d.index("## Owner-written decisions")
    d27 = " ".join(d.split("## D-27")[1].split("\n## ")[0].split())
    assert "Decided by:** engineering manager (the orchestrating session" in d27 and "not the owner" in d27
    for name, r in landvm.REGIONS.items():
        assert name in d27 and f"${r.listed_usd}" in d27 and f"${r.cap_usd:.2f}" in d27, name
        for z in r.zones:
            assert z in d27, z
    for text in ("ZONE_RESOURCE_POOL_EXHAUSTED", "2026-12-08", "$10", "fetched 2026-12-08", "-nolanding",
                 "10.10.1.0/24"):
        assert text in d27, text
    spec = " ".join((ROOT / "specs" / "N5.1-realvm" / "spec.md").read_text().split())
    assert "D-27" in spec and all(name in spec for name in landvm.REGIONS)


# ---- timestamps ------------------------------------------------------------------------------------------------------

def test_a_session_that_does_not_contain_its_own_phases_is_a_problem(env):
    p = land(env, start=iso(T0 + 500)).problems  # "launched" after the first phase began
    assert has(p, "start", "before the launch") or has(p, "phase", "before"), p
    shutil.rmtree(env["root"] / "results" / "real-vm")
    p = land(env, end=iso(T0 + 20)).problems  # "terminated" during the first measured phase
    assert has(p, "end", "before"), p


@pytest.mark.parametrize("start,end", [("2027-01-15 07:00", END), ("not a time", END), (START, "2027-01-15T10:00:00"),
                                       (START, "yesterday"), ("", END)])
def test_timestamps_must_be_utc_iso_8601(env, start, end):
    with pytest.raises(landvm.Refused, match="UTC|ISO"):
        land(env, start=start, end=end)
    nothing_landed(env)


def test_the_end_must_be_after_the_start(env):
    with pytest.raises(landvm.Refused, match="not after"):
        land(env, end=START)
    with pytest.raises(landvm.Refused, match="not after"):
        land(env, end=iso(T0 - 5000))
    nothing_landed(env)


def test_offsets_are_converted_to_utc(env):
    plus2 = datetime.fromtimestamp(T0 - 4200, UTC).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    assert land(env, start=plus2).cost["row_hours"] == 1.46


# ---- cost: the plan, the session cap, the repo cap -------------------------------------------------------------------

def hours_end(h: float) -> str:
    return iso(datetime.fromisoformat(START).timestamp() + h * 3600)


def test_the_cost_constants_are_the_decisions():
    assert (landvm.HOURLY_USD, landvm.PLAN_USD, landvm.SESSION_CAP_USD, landvm.REPO_CAP_USD) == (0.7068, 1.81, 2.90, 10.0)
    assert landvm.REPO_CAP_USD == CAP_USD and landvm.DISK_USD_H == 0.0137 and landvm.IPV4_USD_H == 0.005
    readme = (ROOT / "runbook" / "README.md").read_text()
    for text in ("$0.7068/h", "$0.706832276", "$1.81", "$2.90", "$0.0137/h", "$0.005/h", "$0.7255/h", "2026-12-08"):
        assert text in d25(), text
    for text in ("$0.706832276", "0.7068", "$1.81", "$2.90", "$0.0137/h", "$0.005/h", "$10", "fetched 2026-12-08"):
        assert text in readme, text
    assert round(4 * (landvm.HOURLY_USD + landvm.DISK_USD_H + landvm.IPV4_USD_H), 2) == landvm.SESSION_CAP_USD
    assert round(2.5 * (landvm.HOURLY_USD + landvm.DISK_USD_H + landvm.IPV4_USD_H), 2) == landvm.PLAN_USD
    assert round(100 * 0.000136986, 4) == landvm.DISK_USD_H  # pd-balanced, $/GiB-hour in us-central1, x 100 GiB


def test_the_readme_session_is_the_one_the_tool_lands():
    """What step 5 exports is exactly what the landing tool accepts, so a session run from the README can pass."""
    for name, r in landvm.REGIONS.items():  # M1 (review of a7a0a8a): one case block, run here for each D-27 region
        assert step5_exports(name) == {"GCS_PROVIDER": landvm.PROVIDER, "GCS_INSTANCE_TYPE": landvm.INSTANCE_TYPE,
                                       "GCS_REGION": name, "GCS_HOURLY_USD": str(r.hourly_usd)}, name
    assert step5_exports("us-central1")["GCS_HOURLY_USD"] == str(landvm.HOURLY_USD) == "0.7068"
    assert step5_exports("us-east4")["GCS_HOURLY_USD"] == "0.7045"
    assert step5_exports("us-west4") == {} and step5_exports("mars-1") == {}  # not listed: nothing exported
    step5 = readme_step(5)
    assert 'case "$REGION" in' in step5 and "GCS_REGION=us-central1 GCS_HOURLY_USD=0.7068" not in \
        step5.split('case "$REGION" in')[0]  # no literal export ahead of the case block
    flat5 = " ".join(step5.split())
    assert "the values for the region you launched in (D-27); step 5 refuses a region that is not the VM's" in flat5
    assert "The values are the D-25 session" not in flat5
    assert landvm.RUN_DIR_RE.fullmatch(f"realvm-{landvm.PROVIDER}-{landvm.INSTANCE_TYPE}-20270115T074500Z")
    assert f"realvm-{landvm.PROVIDER}-{landvm.INSTANCE_TYPE}-" in readme_step(6)


def step5_exports(region: str) -> dict[str, str]:
    """Run step 5's REGION line and case block in bash with REGION=<region>; return the GCS_ variables it exports."""
    block = readme_step(5).split("```", 2)[1]
    lines = block.splitlines()
    first = next(i for i, ln in enumerate(lines) if ln.startswith("REGION="))
    last = next(i for i, ln in enumerate(lines) if ln.strip() == "esac")
    code = "\n".join([f"REGION={region}", *lines[first + 1:last + 1]])
    out = subprocess.run(["bash", "-c", code + '\nenv | grep "^GCS_" || true'], env={"PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True, check=True, timeout=30).stdout
    return dict(ln.split("=", 1) for ln in out.splitlines())


def launch_command() -> str:
    readme = (ROOT / "runbook" / "README.md").read_text()
    launch = readme[readme.index("## Launch"):readme.index("\n## ", readme.index("## Launch") + 5)]
    cmd = re.search(r"gcloud compute instances create .*?(?=\n\S|\n```)", launch, re.DOTALL).group(0)
    return " ".join(cmd.replace("\\\n", " ").split())


def test_the_readme_launch_command_carries_the_cloud_side_cap_and_the_plan():
    cmd = launch_command()
    assert "ZONE=us-central1-a VM=gcs-n51" in readme_section("Launch")  # what $ZONE and $VM are below
    assert cmd.startswith("gcloud compute instances create $VM ")
    for flag in ("--machine-type=g2-standard-4", "--zone=$ZONE", "--provisioning-model=STANDARD",
                 "--maintenance-policy=TERMINATE", "--no-restart-on-failure", "--max-run-duration=4h",
                 "--instance-termination-action=DELETE", "--image-family=ubuntu-2404-lts-amd64",
                 "--image-project=ubuntu-os-cloud", "--boot-disk-size=100GB", "--boot-disk-type=pd-balanced",
                 "--boot-disk-auto-delete", "--no-service-account", "--no-scopes", "--network=gcs-n51-net"):
        assert flag in cmd, flag
    assert "--shielded-secure-boot" not in cmd and "deeplearning" not in cmd.lower()  # unsigned DKMS module; plain image
    assert landvm.SESSION_CAP_USD == round(4 * landvm.ALL_IN_USD_H, 2)  # the cap is the 4 h the cloud deletes at


def test_the_readme_teardown_deletes_everything_the_launch_made():
    s7 = readme_step(7)
    for cmd in ("gcloud compute instances delete gcs-n51", "--delete-disks=all", "gcloud compute disks list",
                "gcloud compute addresses list", "gcloud compute snapshots list",
                "gcloud compute images list --no-standard-images", "gcloud compute firewall-rules delete gcs-n51-ssh",
                "gcloud compute networks subnets delete gcs-n51-subnet", "gcloud compute networks delete gcs-n51-net",
                # M1: a console launch can attach the default snapshot schedule; its snapshots and policy are billed
                "gcloud compute snapshots delete", "gcloud compute resource-policies list",
                "gcloud compute resource-policies delete", "--region=us-central1",
                # minor 5: the SSH key gcloud put in the project's metadata
                "gcloud compute project-info remove-metadata --keys=ssh-keys"):
        assert cmd in s7, cmd
    assert s7.index("gcloud compute snapshots list") < s7.index("gcloud compute snapshots delete")
    assert s7.index("gcloud compute resource-policies list") < s7.index("gcloud compute resource-policies delete")


def readme_section(title: str) -> str:
    readme = (ROOT / "runbook" / "README.md").read_text()
    start = readme.index(f"## {title}")
    return readme[start:readme.index("\n## ", start + 5)]


def test_the_readme_launch_check_tees_the_record_the_tool_reads():
    """D-26: the launch check saves gcloud's own record of the VM into the incoming folder, and lists what to see."""
    launch = readme_section("Launch")
    check = launch[launch.index("**Check the cap is set**"):]
    cmd = re.search(r"gcloud compute instances describe .*?(?=\n\S|\n```)", check, re.DOTALL).group(0)
    cmd = " ".join(cmd.replace("\\\n", " ").split())
    for field in ("creationTimestamp", "machineType", "zone", "status", "scheduling", "shieldedInstanceConfig",
                  "resourceStatus.scheduling.terminationTimestamp"):
        assert field in cmd, field
    assert cmd.endswith('| tee "$IN/launch-check.yaml"') and "--format=" in cmd and "yaml(" in cmd
    expected = " ".join(check.split())
    for text in ("instanceTerminationAction: DELETE", "seconds: '14400'", "onHostMaintenance: TERMINATE",
                 "automaticRestart: false", "enableSecureBoot: false", "provisioningModel: STANDARD",
                 "g2-standard-4", "us-central1-"):
        assert text in expected, text


def test_the_readme_sets_zone_vm_and_in_once_at_launch_for_steps_6_to_8():
    launch = readme_section("Launch")
    first = launch.index("gcloud compute instances create")
    for var in ("ZONE=us-central1-a", "VM=gcs-n51", 'IN="$(mktemp -d)"'):
        assert var in launch[:first], var
    assert "same shell" in " ".join(launch.split())
    assert "--zone=$ZONE" in launch and "gcloud compute instances create $VM" in launch
    s6, s8 = readme_step(6), readme_step(8)
    assert "$IN" in s6 and "launch-check.yaml" in s6 and 'DIR="$IN"' in s8
    for s in (readme_step(6), readme_step(7), readme_step(8)):
        assert "IN=$(mktemp" not in s and 'IN="$(mktemp' not in s  # never re-made after the launch check filled it


def test_the_readme_launches_with_gcloud_first_and_the_console_takes_no_backups():
    launch = readme_section("Launch")
    assert launch.index("gcloud compute instances create") < launch.index("The console way")
    console = " ".join(launch[launch.index("The console way"):].split())
    assert "Data protection" in console and '"No backups"' in console
    assert "https://cloud.google.com/compute/docs/disks/default-backup" in console and "snapshot" in console


def test_the_readme_small_fixes_are_in_place():
    readme = (ROOT / "runbook" / "README.md").read_text()
    flat = " ".join(readme.split())
    assert "MYIP=$(curl -4 -fsS https://ifconfig.me)" in readme  # an IPv4 for a /32 rule, not an IPv6
    sshs = 0
    for block in readme.split("```")[1::2]:  # every gcloud ssh and scp in a command block, wherever it starts on the line
        for line in block.splitlines():
            for cmd in line.split("&&"):  # each command of a chained line on its own
                if re.search(r"\bgcloud compute (ssh|scp) ", cmd):
                    sshs += 1  # one fixed, short key life (M5, d3f09df); no prompt (m10, 756bd9a review)
                    assert '--ssh-key-expiration="$KEY_EXP"' in cmd and "--ssh-key-expire-after" not in cmd, cmd
                    assert "--quiet" in cmd.split(), cmd
    assert sshs >= 6  # copy (scp, extract, login) and step 6 (list, run folder, step-0 evidence)
    launch = readme_section("Launch")
    assert 'KEY_EXP="$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ)"' in launch
    assert launch.index("KEY_EXP=") < launch.index("> ~/gcs-n51-session.env")
    assert "-i ~/.ssh/google_compute_engine" in readme and "user name gcloud prints" in flat
    assert "Welcome page" in flat and "Activate" in flat
    assert "https://cloud.google.com/compute/docs/regions-zones/gpu-regions-zones" in readme
    assert "compute/docs/gpus/gpu-regions-zones" not in readme
    assert "3 h 30 min" in flat and "step 6 now" in flat
    assert "--termination-time" in flat and "gcloud components update" in readme
    launch = readme_section("Launch")
    assert launch.index("gcloud components update") < launch.index("gcloud compute instances create")
    assert "default-allow-ssh" in flat and "0.0.0.0/0" in flat
    assert "gcloud compute firewall-rules delete default-allow-ssh" in readme  # optional, the owner's choice


def loud(r) -> str:
    return "\n".join(r.warnings)


@pytest.mark.parametrize("hours,usd,over_plan,over_cap", [
    (2.5, 1.81, False, False), (2.52, 1.83, True, False), (4.0, 2.90, True, False), (4.02, 2.92, True, False),
    (4.08, 2.96, True, False), (4.09, 2.97, True, True)])
def test_the_plan_and_the_session_cap_are_each_a_loud_warning_at_their_own_line(env, hours, usd, over_plan, over_cap):
    r = land(env, end=hours_end(hours))
    assert r.cost["row_hours"] == hours and r.cost["usd"] == usd, r.cost
    assert r.status == "PASS" and r.exit_code == 0  # the results are still valid, and still landed
    assert any("OVER THE PLAN" in w for w in r.warnings) is over_plan
    assert any("OVER THE SESSION CAP" in w for w in r.warnings) is over_cap
    assert any("Google Cloud console" in w for w in r.warnings) is over_plan or over_cap
    out = r.render()
    assert (">>> WARNING" in out) is (over_plan or over_cap)
    assert f"{usd:.2f}" in out and "2.90" in out and "1.81" in out and "10.00" in out  # shown against both caps


def test_a_cost_row_is_drafted_even_when_the_session_failed(env):
    edit_json(env["run"] / "run.json", driver_version="1.0")
    r = land(env, end=hours_end(3.0))
    assert r.status == "NOT-PASSING" and r.cost["usd"] == 2.18 and "OVER THE PLAN" in loud(r)
    assert has_row(r.row, RUN) and "NOT PASSING" in r.row


def has_row(row, run_id):
    return bool(compute_log_rows_of(row)) and run_id in row


def test_the_repo_cap_counts_every_session_logged_failed_ones_included(env):
    log = env["root"] / "docs" / "compute-log.md"
    log.write_text(LOG_HEADER + log_row("realvm-gcp-g2-standard-4-20261201T000000Z", 4.5)
                   + log_row("realvm-gcp-g2-standard-4-20261202T000000Z", 4.5)
                   + "| 2026-12-02 | Local laptop | none | 1 | 5.00 | simulated | other-run-r0 |\n"  # not a VM session
                   + "| n/a | GCP | 1x L4 | 1 | 5.00 | not a dated row | realvm-gcp-g2-standard-4-20261203T000000Z |\n"
                   + "| 2026-12-03 | GCP | 1x L4 | 1 | 5.00 | six cells only | realvm-gcp-g2-standard-4-20261203T000000Z |\n"
                   .replace("| 1x L4 | 1 |", "| 1 |"))
    r = land(env)  # 4.5 + 4.5 + 1.06 = 10.06
    assert r.cost["total_usd"] == pytest.approx(10.06) and r.status == "PASS"
    assert any("OVER THE $10 REPO CAP" in w and "contract" in w for w in r.warnings), r.warnings
    assert r.cost["prior_usd"] == pytest.approx(9.0)
    assert landvm.REPO_CAP_USD == 10.0
    log.write_text(LOG_HEADER + log_row("realvm-gcp-g2-standard-4-20261201T000000Z", 4.5)
                   + log_row("realvm-gcp-g2-standard-4-20261202T000000Z", 4.43))  # 9.99
    shutil.rmtree(env["root"] / "results" / "real-vm")
    r = land(env)
    assert r.cost["total_usd"] == pytest.approx(9.99) and not any("REPO CAP" in w for w in r.warnings)


def test_the_repo_cap_is_exclusive_ten_dollars_exactly_is_within_it(env):
    log = env["root"] / "docs" / "compute-log.md"
    log.write_text(LOG_HEADER + log_row("realvm-gcp-g2-standard-4-20261201T000000Z", 8.94))
    r = land(env)
    assert r.cost["total_usd"] == pytest.approx(10.0) and not any("REPO CAP" in w for w in r.warnings)
    wipe(env)
    log.write_text(LOG_HEADER + log_row("realvm-gcp-g2-standard-4-20261201T000000Z", 8.95))
    assert any("REPO CAP" in w for w in land(env).warnings)


def test_a_session_already_in_the_log_is_not_counted_twice(env):
    r = land(env)
    log = env["root"] / "docs" / "compute-log.md"
    log.write_text(log.read_text() + r.row + "\n")
    again = land(env)  # a re-run after the owner appended the row
    assert again.cost["total_usd"] == pytest.approx(1.06) and again.cost["prior_usd"] == 0
    assert again.row is None and any("already has a row" in n for n in again.notes), again.notes
    assert "not drafting a second row" in again.render()


NOLANDING = "realvm-gcp-g2-standard-4-20270110T090000Z-nolanding"  # a paid session that produced no run folder


def test_a_paid_session_that_never_landed_counts_toward_the_repo_cap(env):
    """M2: a session that was paid for but produced no run folder is logged under its launch stamp with -nolanding, and
    every sum counts it (the run-id key is what keeps a row from being counted twice)."""
    assert landvm.NOLANDING_SUFFIX == "-nolanding" and NOLANDING.endswith(landvm.NOLANDING_SUFFIX)
    assert not landvm.RUN_DIR_RE.fullmatch(NOLANDING)  # it can never be mistaken for a run folder
    log = env["root"] / "docs" / "compute-log.md"
    log.write_text(LOG_HEADER + log_row(NOLANDING, 2.90, 4.0))
    r = land(env)
    assert r.cost["prior_usd"] == pytest.approx(2.90) and r.cost["total_usd"] == pytest.approx(3.96)
    wipe(env)
    log.write_text(LOG_HEADER + log_row(NOLANDING, 2.90, 4.0) + log_row(NOLANDING.replace("0110", "0111"), 2.90, 4.0)
                   + log_row("realvm-gcp-g2-standard-4-20270112T090000Z", 2.90, 4.0))
    r = land(env)  # 3 x 2.90 + 1.06 = 9.76: under; one more nolanding session and it is over
    assert r.cost["prior_usd"] == pytest.approx(8.70) and not any("REPO CAP" in w for w in r.warnings)
    wipe(env)
    log.write_text(log.read_text() + log_row(NOLANDING.replace("0110", "0113"), 0.50, 0.69))
    assert any("REPO CAP" in w for w in land(env).warnings)


def test_the_readme_and_spec_say_how_a_session_with_no_landing_is_logged():
    s7, s8 = readme_step(7), readme_step(8)
    spec = " ".join((ROOT / "specs" / "N5.1-realvm" / "spec.md").read_text().split())
    for text in (s7 + s8, spec):
        assert "realvm-gcp-g2-standard-4-<launch UTC stamp>-nolanding" in text
    assert "counted" in " ".join(s8.split()) and "$10" in s8


def test_earlier_sessions_in_results_are_a_warning(env):
    other = env["root"] / "results" / "real-vm" / "realvm-gcp-g2-standard-4-20261201T000000Z"
    other.mkdir(parents=True)
    (other / "run.json").write_text("{}")
    assert any("earlier session" in w and "go" in w for w in land(env).warnings)


# no teardown confirmation: the VM may still be running
def test_no_end_time_is_a_loud_warning_with_a_provisional_cost_and_no_commit_commands(env):
    r = land(env, end=None)
    assert r.status == "PASS" and r.cost["provisional"] is True
    assert any("MAY STILL BE RUNNING" in w and "Google Cloud console" in w for w in r.warnings), r.warnings
    assert r.cost["usd"] == pytest.approx(round(round((NOW.timestamp() - (T0 - 4200)) / 3600, 2) * 0.7255, 2))
    assert "PROVISIONAL" in r.row
    out = r.render()
    assert "MAY STILL BE RUNNING" in out and "terminate" in out.lower()
    assert "git commit" not in out and "node_converge" not in out and "END=" in out
    again = land(env, end=END)  # the same results again, now with the termination time: nothing is overwritten
    assert again.status == "PASS" and again.cost["provisional"] is False and "git commit" in again.render()
    assert tree(passing_dest(env)) == tree(r.dest)


def test_an_end_long_after_the_deadline_is_a_loud_warning(env):
    r = land(env, end=iso(D0 + 1800))
    assert any("past the auto-shutdown deadline" in w and "Google Cloud console" in w for w in r.warnings), r.warnings
    ok = land(env, end=iso(D0 + 300))
    assert not any("past the auto-shutdown deadline" in w for w in ok.warnings)


# ---- the exact next commands; nothing is committed ---------------------------------------------------------------------

def test_the_next_commands_are_exact_and_nothing_is_committed(env):
    before = {p: p.read_bytes() for p in (env["root"] / "docs").rglob("*") if p.is_file()}
    r = land(env)
    out = r.render()
    gates = {ln.split("\t")[0]: ln.split("\t")[2] for ln in (ROOT / "harness" / "gates.tsv").read_text().splitlines()
             if ln and not ln.startswith(("#", "name"))}
    cmds = r.commands
    assert cmds[0].startswith(f"cd '{env['root']}'")
    test_cmd = f"{gates['tests']} tests/test_n51_real_run.py -rs"
    assert test_cmd in cmds and "python3 harness/node_converge.py N5.1" in cmds
    assert cmds.index(test_cmd) < cmds.index("python3 harness/node_converge.py N5.1") < next(
        i for i, c in enumerate(cmds) if c.startswith("git commit"))
    assert f"git add results/real-vm/{RUN} docs/compute-log.md runbook/README.md" in cmds
    assert any(c.startswith("git commit -m ") and RUN in c for c in cmds)
    assert gates["tests"] == "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml -o addopts="
    for c in cmds:
        assert "push" not in c and "tag" not in c and "--no-verify" not in c
    assert "NOT committed" in out and "catalog.tsv" in out and "building" in out
    assert {p: p.read_bytes() for p in (env["root"] / "docs").rglob("*") if p.is_file()} == before  # log + catalog intact
    assert not (env["root"] / ".git").exists()


def test_a_failed_session_prints_no_contract_commands(env):
    edit_json(env["run"] / "run.json", driver_version="1.0")
    r = land(env)
    assert not any("node_converge" in c or "test_n51_real_run" in c for c in r.commands)
    assert "second session needs the owner's go" in r.render()


# ---- never overwrite a session -----------------------------------------------------------------------------------------

def test_a_session_is_never_overwritten(env):
    land(env)
    first = digest(passing_dest(env))
    (env["run"] / "train.log").write_text(TRAIN_LOG + '{"event": "end", "wall_s": 1, "steps": 1}\n')  # another copy
    with pytest.raises(landvm.Refused, match="already landed"):
        land(env)
    assert digest(passing_dest(env)) == first


def test_the_same_results_again_change_nothing(env):
    land(env)
    snap = {p: p.stat().st_mtime_ns for p in passing_dest(env).rglob("*")}
    again = land(env)
    assert again.status == "PASS" and again.row is not None and any("already landed" in n for n in again.notes)
    assert {p: p.stat().st_mtime_ns for p in passing_dest(env).rglob("*")} == snap


def test_a_session_landed_as_failed_is_not_replaced_by_a_passing_copy(env):
    edit_json(env["run"] / "run.json", driver_version="1.0")
    land(env)
    edit_json(env["run"] / "run.json", driver_version=P["GCS_DRIVER_VERSION"])
    with pytest.raises(landvm.Refused, match="already landed as not-passing"):
        land(env)
    assert not passing_dest(env).exists()


def test_a_folder_that_is_in_the_way_is_never_replaced_or_merged(env):
    passing_dest(env).mkdir(parents=True)
    (passing_dest(env) / "mine.txt").write_text("keep")
    with pytest.raises(landvm.Refused, match="already landed"):
        land(env)
    assert tree(passing_dest(env)) == {"mine.txt": b"keep"}
    failing_dest(env).mkdir(parents=True)
    edit_json(env["run"] / "run.json", driver_version="1.0")
    with pytest.raises(landvm.Refused, match="already landed as passing"):
        land(env)


def test_a_second_session_lands_beside_the_first(env):
    land(env)
    second = "realvm-gcp-g2-standard-4-20270116T074500Z"
    inc2 = build_incoming(env["tmp"] / "two")
    (inc2 / RUN).rename(inc2 / second)
    edit_json(inc2 / second / "run.json", run_id=second)
    (inc2 / second / "comparison.json").write_text(json.dumps(realvm.compare(inc2 / second)))
    r = land(env, inc2)
    assert r.status == "PASS" and (env["root"] / "results" / "real-vm" / second).is_dir()


def test_a_failed_copy_leaves_no_half_session(env, monkeypatch):
    calls = []
    real_copy = shutil.copyfile

    def boom(src, dst, *a, **k):
        calls.append(dst)
        if len(calls) == 3:
            raise OSError("disk full")
        return real_copy(src, dst, *a, **k)
    monkeypatch.setattr(landvm.shutil, "copyfile", boom)
    with pytest.raises(OSError):
        land(env)
    base = env["root"] / "results" / "real-vm"
    assert not passing_dest(env).exists() and not list(base.glob(".landing-*"))
    monkeypatch.undo()
    assert land(env).status == "PASS"  # and the next try is not blocked by it


# ---- the command line --------------------------------------------------------------------------------------------------

def test_main_prints_pass_and_exits_zero(env, capsys):
    rc = landvm.main(["--input", str(env["inc"]), "--start", START, "--end", END, "--repo-root", str(env["root"])])
    out = capsys.readouterr().out
    assert rc == 0 and re.search(r"^land-vm: PASS$", out, re.MULTILINE) and RUN in out and "| 1.46 | 1.06 |" in out


def test_main_exit_codes(env, capsys):
    base = ["--start", START, "--end", END, "--repo-root", str(env["root"])]
    edit_json(env["run"] / "run.json", driver_version="1.0")
    assert landvm.main(["--input", str(env["inc"])] + base) == 1
    assert "land-vm: NOT PASSING, 1 problem" in capsys.readouterr().out
    assert landvm.main(["--input", str(env["inc"])] + base) == 1  # the identical re-run of a failed session: same, no refusal
    capsys.readouterr()
    assert landvm.main(["--input", str(env["tmp"] / "nope")] + base) == 2
    err = capsys.readouterr()
    assert "REFUSED" in err.err or "REFUSED" in err.out


def test_main_refuses_a_bad_time_with_exit_two(env, capsys):
    rc = landvm.main(["--input", str(env["inc"]), "--start", "tomorrow", "--repo-root", str(env["root"])])
    assert rc == 2 and "REFUSED" in capsys.readouterr().err


def test_the_make_target_exists_and_passes_its_arguments(tmp_path):
    import subprocess
    out = subprocess.run(["make", "-n", "land-vm", "DIR=/tmp/in dir", "START=2027-01-15T07:00:00Z",
                          "END=2027-01-15T09:00:00Z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert "-m gcs.landvm" in out and "--input \"/tmp/in dir\"" in out and "--start \"2027-01-15T07:00:00Z\"" in out
    assert "--end \"2027-01-15T09:00:00Z\"" in out
    no_end = subprocess.run(["make", "-n", "land-vm", "DIR=x", "START=2027-01-15T07:00:00Z"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout
    assert "--end" not in no_end
    assert "land-vm" in subprocess.run(["make", "help"], cwd=ROOT, capture_output=True, text=True, check=True).stdout


# ---- the input is data: nothing from it is ever run (the module has no way to) ----------------------------------

def test_the_module_cannot_run_or_import_anything_from_its_input():
    src = (ROOT / "src" / "gcs" / "landvm.py").read_text()
    for banned in ("subprocess", "os.system", "os.exec", "os.spawn", "os.popen", "eval(", "exec(", "importlib", "__import__",
                   "pickle", "marshal", "import yaml", "from yaml", "yaml.", "runpy", "shell=", "extractall",
                   "extract(", "tempfile.mktemp", "ctypes", "socket", "urllib"):
        assert banned not in src, banned  # it prints git commands; with no subprocess it cannot run git
    # every import, read from the code itself: the standard library's data modules and gcs.realvm, nothing else. The
    # launch record is read by the module's own small parser, not by a YAML library (D-26).
    import ast
    imported = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert imported == {"__future__", "argparse", "hashlib", "json", "lzma", "os", "re", "shutil", "stat", "sys",
                        "tarfile", "tempfile", "zipfile", "zlib", "dataclasses", "datetime", "itertools", "pathlib",
                        "gcs"}, imported


def test_a_script_in_the_input_is_copied_as_text_and_never_executed(env):
    marker = env["tmp"] / "ran"
    evil = env["run"] / "ibench" / "run_me.py"
    evil.write_text(f"open({str(marker)!r}, 'w').write('x')\n")
    evil.chmod(0o755)
    (env["run"] / "ibench" / "json.py").write_text(f"open({str(marker)!r}, 'w').write('shadow')\n")
    r = land(env)
    assert r.status == "PASS" and not marker.exists()
    landed = passing_dest(env) / "ibench" / "run_me.py"
    assert landed.is_file() and not os.access(landed, os.X_OK)


# ---- the documentation says what the tool does, and a test finds each claim (L-13) -------------------------------------

def readme_step(n: int) -> str:
    readme = (ROOT / "runbook" / "README.md").read_text()
    start = readme.index(f"## Step {n}:")
    return readme[start:readme.index("\n## ", start + 5)]


def test_the_readme_steps_use_the_tool_and_say_what_it_checks():
    s0, s6, s8 = readme_step(0), readme_step(6), readme_step(8)
    assert "step0-safeguard.txt" in s0 and "tee -a" in s0 and "deadline=" in s0 and "now=" in s0
    assert "/run/systemd/shutdown/scheduled" in s0
    assert "step0-safeguard.txt" in s6 and "mktemp -d" in s6
    assert 'results/real-vm/"' not in s6 and "results/real-vm/ " not in s6  # no longer copied straight into results
    assert "make land-vm" in s8 and "START=" in s8 and "END=" in s8 and "not-passing" in s8
    for claim in ("untrusted", "refuses", "never overwrites", "PASS", "not committed"):
        assert claim.lower() in s8.lower(), claim
    # the step-0 command the README gives writes exactly the keys the validator reads
    assert "USEC" in s0 and "MODE=poweroff" in s0  # the lines the scheduled file itself supplies


def test_the_readme_step1_rerun_keeps_the_evidence_file():
    step1 = readme_step(1)
    assert "sudo bash runbook/00-safeguard.sh" in step1.split("sudo reboot", 1)[1]
    assert "step0-safeguard.txt" in step1.split("sudo reboot", 1)[1]


def test_the_em_decision_on_the_launch_record_is_recorded():
    d = (ROOT / "docs" / "decisions.md").read_text()
    assert d.index("## D-26") < d.index("## Owner-written decisions")
    d26 = " ".join(d.split("## D-26")[1].split("\n## ")[0].split())
    assert "Decided by:** engineering manager (the orchestrating session" in d26 and "not the owner" in d26
    for text in ("launch-check.yaml", "launch-check.json", "metadata server", "gce_machine_type", "gce_zone",
                 "NOT PASSING", "project id"):
        assert text in d26, text
    spec = " ".join((ROOT / "specs" / "N5.1-realvm" / "spec.md").read_text().split())
    for f in landvm.LAUNCH_CHECKS:
        assert f in d26 and f in spec, f


def test_the_decision_and_run_state_record_the_tool():
    d = (ROOT / "docs" / "decisions.md").read_text()
    assert "## D-24" in d and "gcs.landvm" in d.split("## D-24")[1]
    rs = (ROOT / "specs" / "N5.1-realvm" / "RUN-STATE.md").read_text()
    assert "landvm" in rs


def test_the_decision_and_spec_state_the_numbers_the_tool_uses():
    d24 = " ".join((ROOT / "docs" / "decisions.md").read_text().split("## D-24")[1].split("\n## ")[0].split())
    spec = " ".join((ROOT / "specs" / "N5.1-realvm" / "spec.md").read_text().split("## Landing the session")[1].split())
    lim = landvm.LIMITS
    assert (lim.max_files, lim.max_depth, lim.max_file_bytes, lim.max_total_bytes, lim.max_archive_bytes) == (
        5000, 8, 128 * 2**20, 256 * 2**20, 256 * 2**20)
    for text in ("5000 entries", "8 levels", "128 MiB a file", "256 MiB in all", "0644", "240 min", "$10", "run git",
                 "not-passing", "LANDING.json", "D-25"):
        assert text in d24, text
    assert round(landvm.ALL_IN_USD_H, 4) == 0.7255
    for text in ("$0.7255/h", "$1.81", "$2.90", "$10", "D-25", "failed and partial", "never counts a session twice",
                 "provisional", "not-passing", "LANDING.json", "never turns the contract test red"):
        assert text in spec, text


# ---- found by the mutation run: one test per survivor that was not equivalent --------------------------------------

def test_both_job_phases_are_covered(env):
    assert landvm.JOB_PHASES == ("train", "infer")
    f = env["run"] / "dcgm.jsonl"
    lines = f.read_text().splitlines()
    f.write_text("\n".join(lines[:100] + lines[120:]) + "\n")  # 20 of the 40 infer-phase seconds (lines 90..129)
    (env["run"] / "comparison.json").write_text(json.dumps(realvm.compare(env["run"])))
    assert has(land(env).problems, "DCGM capture covers 20 of 40 s of the infer phase")


@pytest.mark.parametrize("drop", ["DCGM_FI_DEV_GPU_UTIL_RATIO", "DCGM_FI_DEV_FB_USED_BYTES"])
def test_a_scrape_counts_only_with_both_the_utilisation_and_the_framebuffer_series(env, drop):
    f = env["run"] / "dcgm.jsonl"
    rows = [json.loads(x) for x in f.read_text().splitlines()]
    for r in rows[10:40]:  # half of the train phase
        r["values"] = {k: v for k, v in r["values"].items() if not k.startswith(drop)}
    f.write_text("".join(json.dumps(r) + "\n" for r in rows))
    (env["run"] / "comparison.json").write_text(json.dumps(realvm.compare(env["run"])))
    assert has(land(env).problems, "DCGM capture covers 30 of 60 s of the train phase")


def test_blank_dcgm_values_are_not_numbers_and_not_problems(env):
    def blank(row):
        if row["wall_s"] % 7 < 1:
            row["values"] = {k: (None if k.startswith(("DCGM_FI_DEV_GPU_UTIL_RATIO", "DCGM_FI_DEV_FB_USED_BYTES"))
                                 else v) for k, v in row["values"].items()}
        return row
    rewrite_scrapes(env, blank)
    assert land(env).status == "PASS"


def test_the_unit_checks_have_exact_edges(env):
    def set_util(top):
        def f(row):
            row["values"] = {k: (top if k.startswith("DCGM_FI_DEV_GPU_UTIL_RATIO") and row["wall_s"] % 10 < 1 else v)
                             for k, v in row["values"].items()}
            return row
        return f
    rewrite_scrapes(env, set_util(1.0001))
    r = land(env)
    assert r.status == "PASS", r.problems
    wipe(env)
    rewrite_scrapes(env, set_util(1.0002))
    assert has(land(env).problems, "GPU_UTIL_RATIO", "0-1")
    wipe(env)

    def set_used(value):
        def f(row):
            row["values"] = {k: (value if k.startswith("DCGM_FI_DEV_FB_USED_BYTES") else v) for k, v in row["values"].items()}
            return row
        return f
    rewrite_scrapes(env, set_util(0.3))  # back to a legal ratio
    rewrite_scrapes(env, set_used(64 * 2**20))
    r = land(env)
    assert r.status == "PASS", r.problems
    wipe(env)
    rewrite_scrapes(env, set_used(64 * 2**20 - 1))
    assert has(land(env).problems, "FB_USED_BYTES", "MiB")


def test_phases_have_exact_edges(env):
    f = env["run"] / "phases.jsonl"
    rows = [json.loads(x) for x in f.read_text().splitlines()]

    def write(rows):
        f.write_text("".join(json.dumps(x) + "\n" for x in rows))
        (env["run"] / "comparison.json").write_text(json.dumps(realvm.compare(env["run"])))
    nxt = json.loads(json.dumps(rows))
    nxt[2]["start_wall_s"] = nxt[1]["end_wall_s"] - 1  # idle-gap begins one second early: the clock's rounding
    write(nxt)
    assert not has(land(env).problems, "overlap")
    wipe(env)
    nxt[2]["start_wall_s"] = nxt[1]["end_wall_s"] - 2
    write(nxt)
    assert has(land(env).problems, "overlap")
    wipe(env)
    zero = json.loads(json.dumps(rows))
    zero[0]["end_wall_s"] = zero[0]["start_wall_s"]  # idle-start of no length
    write(zero)
    assert has(land(env).problems, "phases.jsonl", "'idle-start'", "ends before")


def test_blank_lines_in_the_jsonl_files_are_ignored(env):
    f = env["run"] / "phases.jsonl"
    f.write_text("\n" + f.read_text().replace("\n", "\n\n"))
    assert land(env).status == "PASS"


def test_an_empty_runbook_check_is_a_problem_not_a_crash(env):
    (env["run"] / "runbook-check.txt").write_text("")
    p = land(env).problems
    assert has(p, "does not end with") and not has(p, "cannot be read"), p


@pytest.mark.parametrize("key", sorted(RUN_JSON_KEYS))
def test_a_run_json_value_of_the_wrong_type_is_a_problem_naming_the_key(env, key):
    p = problems_after(env, lambda: edit_json(env["run"] / "run.json", **{key: 12345}))
    assert has(p, f"run.json {key}"), p


def test_the_ibench_raw_folder_may_hold_other_things(env):
    raw = env["run"] / "ibench" / "raw"
    (raw / "stray.txt").write_text("x")
    (raw / "empty-folder").mkdir()
    assert land(env).status == "PASS"


def test_step0_evidence_may_start_with_other_lines_and_the_first_value_of_a_key_counts(env):
    set_step0(env, "now=1\nMODE=reboot\nUSEC=5\n" + step0_text())
    assert land(env).status == "PASS"
    wipe(env)
    two = step0_text().replace("MODE=poweroff\n", "MODE=poweroff\nMODE=reboot\n", 1)
    set_step0(env, two)
    assert land(env).status == "PASS"


def test_the_last_step0_run_may_be_at_the_very_start_of_the_measured_session(env):
    set_step0(env, block(S0 + 3, S0 + 3 + 239 * 60, deadline=D0) + block(T0, D0, deadline=D0))
    assert not has(land(env).problems, "measured")
    wipe(env)
    set_step0(env, block(S0 + 3, S0 + 3 + 239 * 60, deadline=D0) + block(T0 + 1, D0, deadline=D0))
    assert has(land(env).problems, "measured")


def test_the_session_edges_have_a_minute_of_slack(env):
    first, last = T0, T0 + 140
    r = land(env, start=iso(first + 60))
    assert not has(r.problems, "first phase began")
    wipe(env)
    assert has(land(env, start=iso(first + 61)).problems, "first phase began")
    wipe(env)
    assert not has(land(env, end=iso(last - 60)).problems, "termination time")
    wipe(env)
    assert has(land(env, end=iso(last - 61)).problems, "termination time")


def test_a_deadline_overrun_of_ten_minutes_is_tolerated_and_more_is_not(env):
    assert not any("past the auto-shutdown" in w for w in land(env, end=iso(D0 + 600)).warnings)
    wipe(env)
    assert any("past the auto-shutdown" in w for w in land(env, end=iso(D0 + 601)).warnings)


def test_times_must_be_text_that_is_a_real_time(env):
    for bad in (12345, None, "2027-13-45T25:61:00Z", "2027-02-30T10:00:00Z"):
        with pytest.raises(landvm.Refused, match="ISO 8601"):
            land(env, start=bad)
    assert land(env, end="").cost["provisional"] is True  # an empty END (make passes none) is "no end"


def test_the_row_falls_back_to_the_d25_values_for_missing_fields(env):
    for key in ("provider", "instance_type", "region", "gpu_name"):
        drop_json_key(env["run"] / "run.json", key)
    r = land(env)
    assert r.status == "NOT-PASSING"
    cells = [c.strip() for c in r.row.strip().strip("|").split("|")]
    assert cells[1] == "GCP g2-standard-4 us-central1" and cells[2] == "1x unknown"


def test_the_output_says_which_verdict_and_which_kind_of_cost(env):
    ok = land(env).render()
    assert "labelled" not in ok and "cost (final):" in ok
    wipe(env)
    prov = land(env, end=None).render()
    assert "cost (so far, NOT final):" in prov
    wipe(env)
    edit_json(env["run"] / "run.json", driver_version="1.0")
    bad = land(env).render()
    assert "(labelled NOT-PASSING" in bad and "NOT PASSING, 1 problem:" in bad


def test_no_commands_are_offered_before_the_end_time_is_known_or_after_a_failure(env):
    r = land(env, end=None)
    assert r.commands == [] and r.end is None and r.start == START
    wipe(env)
    r = land(env)
    assert r.commands and r.end == END
    wipe(env)
    edit_json(env["run"] / "run.json", driver_version="1.0")
    assert land(env).commands == []


def test_a_gates_file_with_a_short_tests_line_is_skipped_not_a_crash(env):
    (env["root"] / "harness" / "gates.tsv").write_text(
        "name\twhen\tcommand\ntests\tboth\nlint\tboth\tuv run ruff check .\ntests\tboth\tmy test command\n")
    assert land(env).commands[1] == "my test command tests/test_n51_real_run.py -rs"


def test_a_landing_that_is_a_symlink_or_a_file_is_never_taken_for_the_same_session(env):
    land(env)
    real = env["root"] / "results" / "real-vm" / "elsewhere"
    passing_dest(env).rename(real)
    passing_dest(env).symlink_to(real, target_is_directory=True)
    with pytest.raises(landvm.Refused, match="already landed"):
        land(env)
    passing_dest(env).unlink()
    passing_dest(env).write_text("a file")
    with pytest.raises(landvm.Refused, match="already landed"):
        land(env)


def test_a_file_that_looks_like_a_run_folder_is_not_one(env):
    shutil.rmtree(env["run"])
    (env["inc"] / RUN).write_text("not a folder")
    with pytest.raises(landvm.Refused, match="exactly one"):
        land(env)


def test_root_entries_and_trailing_slashes_in_archives_are_ignored(env):
    members = [("./", tarfile.DIRTYPE, b""), (".", tarfile.DIRTYPE, b""), ("./", tarfile.DIRTYPE, b"")]
    for p in sorted(env["inc"].rglob("*")):
        rel = "./" + p.relative_to(env["inc"]).as_posix()
        members.append((rel + "/" if p.is_dir() else rel, tarfile.DIRTYPE if p.is_dir() else REG,
                        b"" if p.is_dir() else p.read_bytes()))
    assert land(env, tar_with(env["tmp"] / "roots.tar", members)).status == "PASS"


def test_names_that_differ_only_in_case_or_clash_as_file_and_folder_are_refused(env):
    for members, why in (
            ([(f"{RUN}/ibench/x", REG, b"1"), (f"{RUN}/ibench", REG, b"2")], "duplicate"),  # a file over a folder
            ([(f"{RUN}/ibench", REG, b"2"), (f"{RUN}/ibench/", tarfile.DIRTYPE, b"")], "duplicate"),  # folder over a file
            ([(f"{RUN}/ibench/", tarfile.DIRTYPE, b""), (f"{RUN}/IBENCH/", tarfile.DIRTYPE, b"")], "duplicate"),
            ([(f"{RUN}/ibench/", tarfile.DIRTYPE, b""), (f"{RUN}/ibench/", tarfile.DIRTYPE, b"")], "duplicate")):
        with pytest.raises(landvm.Refused, match=why):
            land(env, tar_with(env["tmp"] / "clash.tar", members))
    arc = tar_with(env["tmp"] / "implicit.tar", [(f"{RUN}/ibench/x", REG, b"1"), (f"{RUN}/ibench/", tarfile.DIRTYPE, b"")])
    assert land(env, arc).status == "NOT-PASSING"  # a folder listed after its contents is fine (the rest is missing)


def sizes(inc: Path) -> list[int]:
    return [p.stat().st_size for p in inc.rglob("*") if p.is_file()]


def test_every_limit_is_inclusive_one_past_it_is_refused(env):
    inc = env["inc"]
    entries = len(list(inc.rglob("*")))
    exact = {"max_file_bytes": max(sizes(inc)), "max_total_bytes": sum(sizes(inc)), "max_files": entries, "max_depth": 5}
    for field, value in exact.items():
        assert land(env, limits=small_limits(**{field: value})).status == "PASS", field
        wipe(env)
        why = {"max_file_bytes": "exceeds the limit", "max_total_bytes": "total size", "max_files": "too many files",
               "max_depth": "too deep"}[field]
        with pytest.raises(landvm.Refused, match=why):
            land(env, limits=small_limits(**{field: value - 1}))
    arc = make_archive(inc, env["tmp"] / "edge.tgz", "tgz", "names")
    assert land(env, arc, limits=small_limits(max_archive_bytes=arc.stat().st_size)).status == "PASS"
    wipe(env)
    with pytest.raises(landvm.Refused, match="archive"):
        land(env, arc, limits=small_limits(max_archive_bytes=arc.stat().st_size - 1))


def test_a_zip_may_list_the_root_folder_as_dot_slash(env):
    with zipfile.ZipFile(env["tmp"] / "dot.zip", "w") as z:
        z.writestr(zipfile.ZipInfo("./"), b"")
        for p in sorted(env["inc"].rglob("*")):
            rel = "./" + p.relative_to(env["inc"]).as_posix()
            z.writestr(zipfile.ZipInfo(rel + "/") if p.is_dir() else zipfile.ZipInfo(rel), b"" if p.is_dir() else p.read_bytes())
    assert land(env, env["tmp"] / "dot.zip").status == "PASS"


def test_the_row_names_what_actually_ran_even_when_it_is_not_the_plan(env):
    edit_json(env["run"] / "run.json", provider="aws", instance_type="g6.xlarge", region="us-east-1",
              gpu_name="NVIDIA L4 x")
    cells = [c.strip() for c in land(env).row.strip().strip("|").split("|")]
    assert cells[1] == "AWS g6.xlarge us-east-1" and cells[2] == "1x NVIDIA L4 x"


def test_no_readme_or_runbook_line_uses_a_bare_var_colon_word_zsh_reads_as_a_modifier():
    # zsh (the macOS default shell) reads `$VM:gcs...` as `$VM` with the `:g`/`:s` modifier; braces are needed.
    import re
    bad = []
    for path in [ROOT / "runbook" / "README.md", *sorted((ROOT / "runbook").glob("*.sh"))]:
        for i, ln in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"\$[A-Za-z_][A-Za-z_0-9]*:[A-Za-z]", ln):
                bad.append(f"{path.name}:{i}")
    assert not bad, bad
    readme = (ROOT / "runbook" / "README.md").read_text()
    for target in ('"${VM}:gcs-src.tgz"', '"${VM}:gcs/results/real-vm/$RUN"', '"${VM}:step0-safeguard.txt"'):
        assert target in readme, target


def test_the_fallback_step_sets_vm_and_saves_range_and_step0_checks_processes_and_operations(tmp_path):
    fb = fallback_steps()
    flat = " ".join(fb.split())
    assert "VM=gcs-n51 REGION=us-east4 ZONE=us-east4-a RANGE=10.10.1.0/24" in fb
    writer = next(ln for ln in fb.splitlines() if ln.rstrip().endswith("> ~/gcs-n51-session.env"))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "ZONE": "us-east4-a", "VM": "gcs-n51",
           "REGION": "us-east4", "SUBNET": "gcs-n51-subnet-us-east4", "RANGE": "10.10.1.0/24"}
    subprocess.run(["bash", "-c", writer], env=env, check=True, timeout=30)
    out = subprocess.run(["bash", "-c", '. ~/gcs-n51-session.env; echo "$VM $RANGE"'],
                         env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}, capture_output=True, text=True,
                         check=True, timeout=30).stdout
    assert out == "gcs-n51 10.10.1.0/24\n"
    assert 'pgrep -fl "compute instances [c]reate"' in flat  # never matches its own command line (d3f09df review)
    assert 'gcloud compute operations list --filter="operationType=insert AND status!=DONE"' in flat
    assert "does not cancel an insert already sent to the server" in flat
    assert "it is the session: do not launch a fallback" in flat
