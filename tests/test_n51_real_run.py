"""N5.1: the paid real-VM run is committed with its DCGM capture, runbook-check output, comparison and compute-log row.

The contract proof skips, visibly, only while no real-VM run is committed. `proofs-run` fails any skipped proof, so
N5.1 cannot converge until the owner's paid run lands (as inference-bench's IB-02). Without the skip, an
always-failing test would block the pre-push gate.
"""
import json
import re
from pathlib import Path

import pytest
from test_n51_realvm import make_run, used, util

from gcs import realvm

ROOT = Path(__file__).resolve().parents[1]
CAP_USD = 10.0  # this repo's paid GPU cap (PRD "Compute"; workspace CLAUDE.md)
JOB_PHASES = ("train", "infer")
COST_TOLERANCE = 0.05  # disk (about $0.0137/h) and external IPv4 ($0.005/h) on top of the instance price (D-25)
MIN_COVERAGE = 0.9  # ok scrapes per job phase, as a share of its seconds (1 Hz capture)
# D-27: the regions a session may run in, in order, each with ITS g2-standard-4 price ($/h, used as 4 dp) and the
# zones that offer g2-standard-4 there. Kept equal to gcs.landvm.REGIONS by tests/test_n51_land.py.
D27_REGIONS = {
    "us-central1": (0.7068, ("us-central1-a", "us-central1-b", "us-central1-c")),
    "us-east4": (0.7045, ("us-east4-a", "us-east4-c")),
    "us-east1": (0.7068, ("us-east1-b", "us-east1-c", "us-east1-d")),
    "us-west1": (0.7068, ("us-west1-a", "us-west1-b", "us-west1-c")),
}


def pins() -> dict[str, str]:
    out = {}
    for line in (ROOT / "runbook" / "versions.env").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k] = v
    return out


def compute_log_rows(root: Path) -> list[list[str]]:
    rows = []
    for line in (root / "docs" / "compute-log.md").read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 7 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[0]):
            rows.append(cells)
    return rows


def real_runs(root: Path) -> list[Path]:
    base = root / "results" / "real-vm"
    return sorted(p for p in base.glob("realvm-*") if (p / "run.json").is_file()) if base.is_dir() else []


def real_run_problems(root: Path, run: Path) -> list[str]:
    """Everything a committed real-VM run must carry before GC-05 can be green."""
    p = pins()
    problems = []
    meta = json.loads((run / "run.json").read_text())
    if meta.get("simulated") is not False:
        problems.append("run.json must say simulated: false")
    if meta.get("synthetic_workload") is not True:
        problems.append("run.json must say synthetic_workload: true (the jobs are synthetic load)")
    if meta.get("run_id") != run.name:
        problems.append("run_id differs from the folder name")
    for key, want in (("driver_version", p["GCS_DRIVER_VERSION"]), ("exporter_digest", p["GCS_DCGM_EXPORTER_DIGEST"]),
                      ("container_toolkit_version", p["GCS_NCT_VERSION"].split("-")[0])):
        if str(meta.get(key)) != want:
            problems.append(f"run.json {key}={meta.get(key)!r}, the runbook pins {want!r}")
    if f"release {p['GCS_CUDA_RELEASE']}" not in str(meta.get("cuda_version", "")):
        problems.append("run.json cuda_version is not the pinned toolkit release")
    for key in ("provider", "instance_type", "region", "gpu_name"):
        if not meta.get(key):
            problems.append(f"run.json lacks {key}")
    if not isinstance(meta.get("hourly_usd"), (int, float)) or meta["hourly_usd"] <= 0:
        problems.append("run.json lacks a positive hourly_usd")
    phases = {json.loads(x)["phase"]: json.loads(x) for x in (run / "phases.jsonl").read_text().splitlines() if x}
    scrapes = [json.loads(x) for x in (run / "dcgm.jsonl").read_text().splitlines() if x]
    for name in JOB_PHASES:
        ph = phases.get(name)
        if ph is None:
            problems.append(f"no {name} phase")
            continue
        secs = ph["end_wall_s"] - ph["start_wall_s"]
        ok = [s for s in scrapes if s["ok"] and ph["start_wall_s"] <= s["wall_s"] < ph["end_wall_s"]
              and any("GPU_UTIL" in k for k in s["values"]) and any("FB_USED" in k for k in s["values"])]
        if secs <= 0 or len(ok) < MIN_COVERAGE * secs:
            problems.append(f"DCGM capture covers {len(ok)} of {secs:.0f} s of the {name} phase")
    check = run / "runbook-check.txt"
    if not check.is_file() or "ALL 4 CHECKS PASSED" not in check.read_text():
        problems.append("runbook-check.txt missing or not all checks passed")
    comp = run / "comparison.json"
    if not comp.is_file():
        problems.append("comparison.json missing")
    else:
        try:
            if json.loads(comp.read_text()) != json.loads(json.dumps(realvm.compare(run))):
                problems.append("comparison.json differs from a fresh `python -m gcs.realvm compare`")
        except ValueError as exc:
            problems.append(f"comparison failed: {exc}")
    launch = run / "launch-check.json"  # D-26: the cloud's own launch record, reduced by the landing tool
    if not launch.is_file():
        problems.append("launch-check.json missing (the cloud's launch record; D-26)")
    else:
        try:
            rec = json.loads(launch.read_text())
        except ValueError:
            rec = None
        if not isinstance(rec, dict) or rec.get("machine_type") != meta.get("instance_type") \
                or rec.get("instance_termination_action") != "DELETE" or rec.get("max_run_duration_s") != 14400:
            problems.append("launch-check.json does not show this instance type launched with the 4 h DELETE cap")
        elif meta.get("region") in D27_REGIONS and rec.get("zone") not in D27_REGIONS[meta["region"]][1]:
            problems.append(f"launch-check.json zone {rec.get('zone')!r} is not a D-27 zone of region "
                            f"{meta['region']!r}")
    region = meta.get("region")  # D-27: one of the listed regions, at that region's price
    if region not in D27_REGIONS:
        problems.append(f"run.json region {region!r} is not a D-27 region ({', '.join(D27_REGIONS)})")
    elif meta.get("hourly_usd") != D27_REGIONS[region][0]:
        problems.append(f"run.json hourly_usd {meta.get('hourly_usd')!r} is not {region}'s D-27 price "
                        f"{D27_REGIONS[region][0]}")
    rows = [r for r in compute_log_rows(root) if run.name in r[6]]
    if not rows:
        problems.append("docs/compute-log.md has no row naming the run")
    for r in rows:  # the logged cost is the hours at the price paid; disk and IP add about 3% (D-25)
        try:
            hours, cost = float(r[3]), float(r[4])
        except ValueError:
            problems.append(f"compute-log hours {r[3]!r} or cost {r[4]!r} is not a number")
            continue
        expected = hours * float(meta.get("hourly_usd") or 0)
        if abs(cost - expected) > max(0.05, COST_TOLERANCE * expected):
            problems.append(f"compute-log cost {cost:.2f} is not hours x hourly_usd ({hours} x {meta.get('hourly_usd')}"
                            f" = {expected:.2f}, within {COST_TOLERANCE:.0%})")
    paid = 0.0
    for r in compute_log_rows(root):
        if "realvm-" in r[6]:
            try:
                paid += float(r[4])
            except ValueError:
                problems.append(f"compute-log cost {r[4]!r} is not a number")
    if paid > CAP_USD:
        problems.append(f"real-VM sessions cost {paid:.2f} USD, over the {CAP_USD:.0f} USD cap")
    return problems


def test_real_vm_run_is_committed_with_dcgm_metrics_and_its_comparison():
    """GC-05 contract proof."""
    runs = real_runs(ROOT)
    if not runs:
        pytest.skip("waiting for the owner's paid VM run: no results/real-vm/realvm-*/run.json committed yet")
    for run in runs:
        assert real_run_problems(ROOT, run) == [], run.name


# ---- the checks above, on a hand-made committed run (they must be able to fail) ---------------------------------

def committed_tree(tmp_path) -> tuple[Path, Path]:
    p = pins()
    root = tmp_path / "repo"
    (root / "results" / "real-vm").mkdir(parents=True)
    (root / "docs").mkdir()
    run = make_run(root / "results" / "real-vm", util, used)
    # stretch the phases so the 1 Hz hand-made capture is exactly the phase length
    meta = {"run_id": run.name, "simulated": False, "synthetic_workload": True, "provider": "gcp",
            "instance_type": "g2-standard-4", "region": "us-central1", "gpu_name": "NVIDIA L4", "hourly_usd": 0.7068,
            "driver_version": p["GCS_DRIVER_VERSION"], "exporter_digest": p["GCS_DCGM_EXPORTER_DIGEST"],
            "container_toolkit_version": p["GCS_NCT_VERSION"].split("-")[0],
            "cuda_version": f"Cuda compilation tools, release {p['GCS_CUDA_RELEASE']}, V13.5.79"}
    (run / "run.json").write_text(json.dumps(meta))
    (run / "runbook-check.txt").write_text("PASS nvidia-smi\nPASS cuda-samples\nPASS gpu-container\n"
                                           "PASS dcgm-exporter\nALL 4 CHECKS PASSED\n")
    (run / "comparison.json").write_text(json.dumps(realvm.compare(run)))
    (run / "launch-check.json").write_text(json.dumps({"machine_type": "g2-standard-4", "zone": "us-central1-a",
                                                        "instance_termination_action": "DELETE",
                                                        "max_run_duration_s": 14400}))
    (root / "docs" / "compute-log.md").write_text(
        "| Date | Provider | GPU | Hours | Cost (USD) | What ran | Run IDs |\n| --- | --- | --- | --- | --- | --- | --- |\n"
        f"| 2026-12-07 | GCP g2-standard-4 us-central1 | 1x L4 | 2.5 | 1.81 | N5.1 runbook | {run.name} |\n")
    return root, run


def test_the_real_run_checks_pass_on_a_complete_run_and_fail_on_each_gap(tmp_path):
    root, run = committed_tree(tmp_path)
    assert real_run_problems(root, run) == []
    log = root / "docs" / "compute-log.md"
    good_log = log.read_text()

    def broken(edit, expect: str) -> bool:
        """Apply one break, keep comparison.json in step with the capture (so only the break can fail), restore."""
        saved = {f: f.read_text() for f in run.iterdir()} | {log: log.read_text()}
        edit()
        out = real_run_problems(root, run)
        for f, text in saved.items():
            f.write_text(text)
        return any(expect in p for p in out)

    meta = json.loads((run / "run.json").read_text())

    def set_meta(**kw):
        return lambda: (run / "run.json").write_text(json.dumps(meta | kw))
    assert broken(set_meta(simulated=True), "simulated: false")
    assert broken(set_meta(synthetic_workload=False), "synthetic_workload")
    assert broken(set_meta(driver_version="580.196.11"), "driver_version")
    assert broken(set_meta(exporter_digest="sha256:0"), "exporter_digest")
    assert broken(set_meta(container_toolkit_version="1.19.0"), "container_toolkit_version")
    assert broken(set_meta(cuda_version="release 13.4"), "cuda_version")
    assert broken(set_meta(hourly_usd=0), "hourly_usd")
    assert broken(set_meta(provider=""), "lacks provider")
    assert broken(lambda: (run / "runbook-check.txt").write_text("FAIL dcgm-exporter\n"), "runbook-check.txt")
    assert broken(lambda: (run / "comparison.json").unlink(), "comparison.json missing")
    assert broken(lambda: (run / "comparison.json").write_text("{}"), "differs from a fresh")
    assert broken(lambda: log.write_text(good_log.replace(run.name, "another-run")), "no row naming the run")
    assert broken(lambda: log.write_text(good_log.replace("| 1.81 |", "| 10.50 |")), "over the 10 USD cap")
    assert broken(lambda: log.write_text(good_log.replace("| 1.81 |", "| about 2 |")), "is not a number")
    # M2: a paid session with no run folder is logged as <launch stamp>-nolanding, and the cap counts it
    nolanding = "| 2026-12-08 | GCP g2-standard-4 us-central1 | 1x L4 | 4.0 | 8.20 | no landing | " \
                "realvm-gcp-g2-standard-4-20261208T090000Z-nolanding |\n"
    assert broken(lambda: log.write_text(good_log + nolanding), "over the 10 USD cap")
    assert not broken(lambda: log.write_text(good_log + nolanding.replace("8.20", "8.19")), "over the 10 USD cap")
    assert broken(lambda: (run / "launch-check.json").unlink(), "launch-check.json missing")
    for bad in ({"machine_type": "g2-standard-8", "instance_termination_action": "DELETE", "max_run_duration_s": 14400},
                {"machine_type": "g2-standard-4", "instance_termination_action": "STOP", "max_run_duration_s": 14400},
                {"machine_type": "g2-standard-4", "instance_termination_action": "DELETE", "max_run_duration_s": 28800}):
        assert broken(lambda b=bad: (run / "launch-check.json").write_text(json.dumps(b)), "4 h DELETE cap"), bad
    assert broken(lambda: (run / "launch-check.json").write_text("not json"), "4 h DELETE cap")
    # D-27: a listed region at its own price, its launch zone in that region
    launch = json.loads((run / "launch-check.json").read_text())
    assert broken(set_meta(region="us-west4", hourly_usd=0.7961), "not a D-27 region")
    assert broken(set_meta(region="us-east4"), "not us-east4's D-27 price 0.7045")  # central's price, east4's region
    assert broken(set_meta(hourly_usd=0.7045), "not us-central1's D-27 price 0.7068")
    assert broken(lambda: (run / "launch-check.json").write_text(json.dumps(launch | {"zone": "us-east4-a"})),
                  "is not a D-27 zone of region 'us-central1'")

    assert broken(lambda: log.write_text(good_log.replace("| 2.5 | 1.81 |", "| 2.5 | 1.20 |")),
                  "not hours x hourly_usd")
    assert broken(lambda: log.write_text(good_log.replace("| 2.5 | 1.81 |", "| 3.5 | 1.81 |")),
                  "not hours x hourly_usd")
    assert broken(lambda: log.write_text(good_log.replace("| 2.5 | 1.81 |", "| two | 1.81 |")), "is not a number")

    # a capture with a hole: drop half the train phase's scrapes, with comparison.json recomputed to match
    lines = (run / "dcgm.jsonl").read_text().splitlines()

    def hole():
        (run / "dcgm.jsonl").write_text("\n".join(lines[:40] + lines[70:]) + "\n")
        (run / "comparison.json").write_text(json.dumps(realvm.compare(run)))
    assert broken(hole, "DCGM capture covers 30 of 60 s of the train phase")
    assert broken(lambda: (run / "phases.jsonl").write_text(
        "".join(x + "\n" for x in (run / "phases.jsonl").read_text().splitlines() if '"infer"' not in x)),
        "no infer phase")
    assert real_run_problems(root, run) == []  # restored


@pytest.mark.parametrize("region", sorted(D27_REGIONS))
def test_the_contract_accepts_every_d27_region_at_its_own_price(tmp_path, region):
    root, run = committed_tree(tmp_path)
    hourly, zones = D27_REGIONS[region]
    meta = json.loads((run / "run.json").read_text())
    (run / "run.json").write_text(json.dumps(meta | {"region": region, "hourly_usd": hourly}))
    for zone in zones:
        rec = json.loads((run / "launch-check.json").read_text())
        (run / "launch-check.json").write_text(json.dumps(rec | {"zone": zone}))
        assert real_run_problems(root, run) == [], (region, zone)


def test_the_contract_proof_skips_only_while_no_run_is_committed(tmp_path):
    root, run = committed_tree(tmp_path)
    assert real_runs(root) == [run]
    (run / "run.json").unlink()
    assert real_runs(root) == []
    assert real_runs(tmp_path / "nothing") == []
