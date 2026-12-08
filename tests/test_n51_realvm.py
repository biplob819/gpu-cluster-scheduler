"""N5.1: `gcs.realvm`: Prometheus parsing on NVIDIA's public sample output, the simulated <-> real metric map, the
DCGM capture loop, and the real-vs-simulated comparison on hand-made captures (no GPU)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from gcs import realvm, simgpu

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "dcgm"
MIG = FIX / "nvidia-docs-mig-sample.prom"
QUICK = FIX / "nvidia-docs-quickstart-sample.prom"
COUNTERS = ROOT / "runbook" / "dcgm" / "default-counters-4.10.0.csv"
L4_MIB = 23034


# ---- the committed samples are labelled and attributed ---------------------------------------------------------

def test_the_nvidia_samples_are_attributed_and_labelled_not_measured():
    for f in (MIG, QUICK):
        head = f.read_text().splitlines()[0]
        assert head.startswith("# SAMPLE, NOT MEASURED.")
        assert "https://docs.nvidia.com/datacenter/cloud-native/gpu-telemetry/latest/dcgm-exporter.html" in f.read_text()
    assert "https://github.com/NVIDIA/dcgm-exporter/blob/4.10.0/etc/default-counters.csv" in COUNTERS.read_text()


# ---- parser ------------------------------------------------------------------------------------------------------

def test_parser_reads_nvidias_sample_output():
    """GC-05 logical proof (part 1): NVIDIA's public sample parses to the exact names, labels and values, the DCGM
    blank reads as missing, and the sample maps onto the simulated exporter's metrics in its units."""
    s = realvm.parse_prom(MIG.read_text())
    assert len(s) == 17
    by = {x.name: x for x in s}
    assert by["DCGM_FI_DEV_FB_USED"].value == 4845
    assert by["DCGM_FI_DEV_FB_FREE"].value == 35690
    assert by["DCGM_FI_DEV_POWER_USAGE"].value == pytest.approx(409.692)
    assert by["DCGM_FI_PROF_GR_ENGINE_ACTIVE"].value == pytest.approx(0.99563)
    assert by["DCGM_FI_DEV_SM_CLOCK"].labels == {"gpu": "0", "UUID": "GPU-34319582-d595-d1c7-d1d2-179bcfa61660",
                                                 "device": "nvidia0", "Hostname": "ub20-a100-k8s"}
    q = realvm.parse_prom(QUICK.read_text())  # "gpu="0", UUID=..." (a space after the comma)
    assert [x.name for x in q] == ["DCGM_FI_DEV_SM_CLOCK", "DCGM_FI_DEV_MEM_CLOCK", "DCGM_FI_DEV_MEMORY_TEMP"]
    assert q[0].labels == {"gpu": "0", "UUID": "GPU-604ac76c-d9cf-fef3-62e9-d92044ab6e52"} and q[0].value == 139
    assert q[2].value is None  # 9223372036854775794: DCGM's "not supported" blank, never a temperature
    sim = realvm.to_sim_units(s)
    assert sim == {("gcs_simulated_dcgm_fi_dev_fb_used", "0"): 4845.0,
                   ("gcs_simulated_dcgm_fi_dev_fb_free", "0"): 35690.0}  # no GPU_UTIL in this (MIG) sample


@pytest.mark.parametrize("bad", ['DCGM_FI_DEV_GPU_UTIL{gpu="0"', 'DCGM_FI_DEV_GPU_UTIL{gpu="0"} abc',
                                 'DCGM_FI_DEV_GPU_UTIL{gpu=0} 1', "9bad 1", 'X{gpu="0"} 1 2 3'])
def test_parser_refuses_malformed_lines(bad):
    with pytest.raises(ValueError, match="line 2"):
        realvm.parse_prom("# HELP x y\n" + bad + "\n")


def test_parser_handles_escapes_timestamps_and_special_values():
    s = realvm.parse_prom('m{a="x\\"y",b="1\\\\2",c="l\\nm"} 1.5e3 1700000000000\nn +Inf\no NaN\n')
    assert s[0].labels == {"a": 'x"y', "b": "1\\2", "c": "l\nm"} and s[0].value == 1500.0
    assert s[1].value == float("inf") and s[2].value != s[2].value  # NaN
    assert realvm.parse_prom("\n# just a comment\n") == []


def test_dcgm_blank_threshold_is_the_int64_blank():
    assert realvm.DCGM_BLANK_MIN == 0x7FFFFFFFFFFFFFF0
    s = realvm.parse_prom(f"a 9223372036854775791\nb {0x7FFFFFFFFFFFFFF0}\nc 9223372036854775807\n")
    assert s[0].value == float(9223372036854775791) and s[1].value is None and s[2].value is None
    assert realvm.parse_prom("d 9.3e18\ne 1.5e18\n")[0].value is None  # a blank written as a float
    assert realvm.parse_prom("e 1.5e18\n")[0].value == 1.5e18


# ---- metric map ---------------------------------------------------------------------------------------------------

def new_names(util_ratio=0.5, used_bytes=1024 * 2**20, free_bytes=2048 * 2**20, gpu="0"):
    lab = f'gpu="{gpu}",UUID="GPU-x",modelName="NVIDIA L4",Hostname="h"'
    return (f"DCGM_FI_DEV_GPU_UTIL_RATIO{{{lab}}} {util_ratio}\nDCGM_FI_DEV_FB_USED_BYTES{{{lab}}} {used_bytes}\n"
            f"DCGM_FI_DEV_FB_FREE_BYTES{{{lab}}} {free_bytes}\nDCGM_FI_DEV_SM_CLOCK_HERTZ{{{lab}}} 1.2e9\n")


def test_both_exporter_naming_schemes_convert_to_the_simulators_units():
    new = realvm.to_sim_units(realvm.parse_prom(new_names(0.93, 3 * 2**30, 5 * 2**30)))
    assert new == {("gcs_simulated_dcgm_fi_dev_gpu_util", "0"): pytest.approx(93.0),
                   ("gcs_simulated_dcgm_fi_dev_fb_used", "0"): 3072.0,
                   ("gcs_simulated_dcgm_fi_dev_fb_free", "0"): 5120.0}
    old = realvm.to_sim_units(realvm.parse_prom('DCGM_FI_DEV_GPU_UTIL{gpu="1"} 93\nDCGM_FI_DEV_FB_USED{gpu="1"} 3072\n'
                                                'DCGM_FI_DEV_FB_FREE{gpu="1"} 5120\n'))
    assert old == {("gcs_simulated_dcgm_fi_dev_gpu_util", "1"): 93.0,
                   ("gcs_simulated_dcgm_fi_dev_fb_used", "1"): 3072.0,
                   ("gcs_simulated_dcgm_fi_dev_fb_free", "1"): 5120.0}
    # both present (a pod-labelled exporter repeats old names): the new name wins, never a sum
    both = realvm.to_sim_units(realvm.parse_prom(new_names(0.5) + 'DCGM_FI_DEV_GPU_UTIL{gpu="0"} 7\n'))
    assert both[("gcs_simulated_dcgm_fi_dev_gpu_util", "0")] == 50.0
    # a blank is dropped, not read as 0
    blank = realvm.to_sim_units(realvm.parse_prom(f'DCGM_FI_DEV_GPU_UTIL_RATIO{{gpu="0"}} {2**63 - 2}\n'))
    assert blank == {}


def test_map_covers_every_simulated_metric_and_says_which_have_no_real_counterpart():
    sim_names = set(simgpu.HELP)
    assert set(realvm.METRIC_MAP) | set(realvm.NO_REAL_COUNTERPART) == sim_names
    assert not set(realvm.METRIC_MAP) & set(realvm.NO_REAL_COUNTERPART)
    assert set(realvm.NO_REAL_COUNTERPART) == {"gcs_simulated_gpu_allocated", "gcs_simulated_exporter_scrape_ok"}
    for sources in realvm.METRIC_MAP.values():
        assert len(sources) == 2  # one name per exporter naming scheme


def test_every_default_metric_of_the_pinned_exporter_is_classified():
    """Each live row of the 4.10.0 default counters is either mapped onto a simulated metric or listed real-only."""
    fields = [ln.split(",")[0].strip() for ln in COUNTERS.read_text().splitlines()
              if ln.strip() and not ln.lstrip().startswith("#")]
    metric_fields = [f for f in fields if f != "DCGM_FI_SYSTEM_DRIVER_VERSION"]  # a label, not a metric
    assert len(metric_fields) == 26  # 27 live rows, one of them the driver-version label
    c = realvm.classify(metric_fields)
    assert set(c["mapped"]) == {"DCGM_FI_DEV_GPU_UTIL_RATIO", "DCGM_FI_DEV_FB_USED_BYTES", "DCGM_FI_DEV_FB_FREE_BYTES"}
    assert set(c["mapped"]) | set(c["real_only"]) == set(metric_fields)
    assert "DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO" in c["real_only"]
    assert "DCGM_FI_DEV_FB_CAPACITY_BYTES" in c["real_only"]


def test_label_sets_are_compared_with_the_simulators():
    sim = realvm.simulated_label_names()
    assert sim == {"simulated", "Hostname", "gpu", "UUID", "modelName", "namespace", "pod"}
    real = {"gpu", "UUID", "pci_bus_id", "device", "modelName", "Hostname", "DCGM_FI_SYSTEM_DRIVER_VERSION"}
    out = realvm.label_comparison(real)
    assert out == {"shared": ["Hostname", "UUID", "gpu", "modelName"], "simulated_only": ["namespace", "pod", "simulated"],
                   "real_only": ["DCGM_FI_SYSTEM_DRIVER_VERSION", "device", "pci_bus_id"], "aliases": {}}
    # exporter >= 4.8.3 names it `hostname` (dcgm-exporter 4.10.0 internal/pkg/metriclabels/labels.go)
    new = realvm.label_comparison(real - {"Hostname"} | {"hostname"})
    assert new["shared"] == ["Hostname", "UUID", "gpu", "modelName"] and "hostname" not in new["real_only"]
    assert new["aliases"] == {"hostname": "Hostname"}


# ---- the simulator's prediction ----------------------------------------------------------------------------------

def test_prediction_comes_from_the_simulated_exporter_itself():
    held = realvm.predict("NVIDIA L4", L4_MIB, holding=True)
    assert held == {"gcs_simulated_dcgm_fi_dev_gpu_util": simgpu.DEFAULT_UTIL,
                    "gcs_simulated_dcgm_fi_dev_fb_used": L4_MIB // 2,
                    "gcs_simulated_dcgm_fi_dev_fb_free": L4_MIB - L4_MIB // 2, "gcs_simulated_gpu_allocated": 1}
    free = realvm.predict("NVIDIA L4", L4_MIB, holding=False)
    assert free == {"gcs_simulated_dcgm_fi_dev_gpu_util": 0, "gcs_simulated_dcgm_fi_dev_fb_used": 0,
                    "gcs_simulated_dcgm_fi_dev_fb_free": L4_MIB, "gcs_simulated_gpu_allocated": 0}


# ---- capture -----------------------------------------------------------------------------------------------------

@pytest.fixture
def exporter():
    """A local HTTP server standing in for dcgm-exporter: serves new-name metrics, then fails once, then serves."""
    state = {"n": 0}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            state["n"] += 1
            if state["n"] == 2:
                self.send_error(503)
                return
            body = new_names(util_ratio=state["n"] / 10).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/metrics"
    srv.shutdown()


def test_capture_writes_one_line_per_scrape_and_keeps_failures(exporter, tmp_path):
    clock = iter(1000.0 + i for i in range(100))
    n = realvm.capture(exporter, tmp_path, interval_s=0.0, max_scrapes=4, clock=lambda: next(clock),
                       sleep=lambda s: None)
    assert n == 4
    lines = [json.loads(x) for x in (tmp_path / "dcgm.jsonl").read_text().splitlines()]
    assert [x["ok"] for x in lines] == [True, False, True, True]
    assert lines[1]["values"] == {} and "503" in lines[1]["error"]
    assert lines[0]["wall_s"] == 1000.0
    assert lines[2]["values"]['DCGM_FI_DEV_GPU_UTIL_RATIO{gpu="0"}'] == pytest.approx(0.3)
    labels = json.loads((tmp_path / "dcgm-labels.json").read_text())
    assert labels['DCGM_FI_DEV_FB_USED_BYTES{gpu="0"}'] == {"gpu": "0", "UUID": "GPU-x", "modelName": "NVIDIA L4",
                                                             "Hostname": "h"}
    assert (tmp_path / "dcgm-first-scrape.prom").read_text() == new_names(util_ratio=0.1)


def test_capture_stops_when_the_stop_file_appears(exporter, tmp_path):
    stop = tmp_path / "stop"
    seen = []

    def sleep(_):
        seen.append(1)
        if len(seen) == 3:
            stop.write_text("")
    n = realvm.capture(exporter, tmp_path, interval_s=0.0, stop_file=stop, sleep=sleep)
    assert n == 3


# ---- comparison --------------------------------------------------------------------------------------------------

PHASES = [("idle-start", 0, 10), ("train", 10, 70), ("idle-gap", 70, 80), ("infer-load", 80, 90),
          ("infer", 90, 130), ("idle-end", 130, 140)]


def make_run(tmp_path, util_for, used_mib_for, *, gpu_total=L4_MIB, fail_at=()) -> Path:
    """A hand-made capture: one scrape per second over PHASES, values chosen per phase by the test."""
    run = tmp_path / "realvm-test-g2-standard-4-20261207T000000Z"
    run.mkdir()
    t0 = 1_800_000_000.0
    with (run / "phases.jsonl").open("w") as f:
        for name, a, b in PHASES:
            f.write(json.dumps({"phase": name, "start_wall_s": t0 + a, "end_wall_s": t0 + b}) + "\n")
    with (run / "dcgm.jsonl").open("w") as f:
        for t in range(140):
            phase = next(p for p, a, b in PHASES if a <= t < b)
            if t in fail_at:
                f.write(json.dumps({"wall_s": t0 + t + 0.5, "ok": False, "values": {}, "error": "HTTP 503"}) + "\n")
                continue
            used = used_mib_for(phase, t)
            vals = {'DCGM_FI_DEV_GPU_UTIL_RATIO{gpu="0"}': util_for(phase, t) / 100,
                    'DCGM_FI_DEV_FB_USED_BYTES{gpu="0"}': used * 2**20,
                    'DCGM_FI_DEV_FB_FREE_BYTES{gpu="0"}': (gpu_total - 300 - used) * 2**20,
                    'DCGM_FI_DEV_FB_CAPACITY_BYTES{gpu="0"}': gpu_total * 2**20,
                    'DCGM_FI_DEV_BOARD_POWER_WATTS{gpu="0"}': 30.0}
            f.write(json.dumps({"wall_s": t0 + t + 0.5, "ok": True, "values": vals}) + "\n")
    lab = {"gpu": "0", "UUID": "GPU-x", "modelName": "NVIDIA L4", "hostname": "ip-10-0-0-1", "device": "nvidia0",
           "pci_bus_id": "00000000:31:00.0", "DCGM_FI_SYSTEM_DRIVER_VERSION": "620.70.10"}
    names = ["DCGM_FI_DEV_GPU_UTIL_RATIO", "DCGM_FI_DEV_FB_USED_BYTES", "DCGM_FI_DEV_FB_FREE_BYTES",
             "DCGM_FI_DEV_FB_CAPACITY_BYTES", "DCGM_FI_DEV_BOARD_POWER_WATTS"]
    (run / "dcgm-labels.json").write_text(json.dumps({f'{n}{{gpu="0"}}': lab for n in names}))
    (run / "run.json").write_text(json.dumps({"run_id": run.name, "simulated": False}))
    return run


def util(phase, t):
    return {"train": 98, "infer-load": 5, "infer": 60}.get(phase, 0)


def used(phase, t):
    return {"train": 4000, "infer-load": 9000, "infer": 20000}.get(phase, 400)


def test_comparison_on_a_hand_made_capture(tmp_path):
    """GC-05 logical proof (part 2): per window, the real series' statistics beside the simulator's prediction."""
    out = realvm.compare(make_run(tmp_path, util, used))
    assert out["simulated"] is False and out["prediction_simulated"] is True and out["descriptive"] is True
    assert out["threshold"] is None
    assert out["gpu"] == {"modelName": "NVIDIA L4", "capacity_mib": L4_MIB}
    w = {x["window"]: x for x in out["windows"]}
    assert list(w) == ["idle-start", "train-whole", "train-steady", "idle-gap", "infer-whole", "infer-steady",
                       "idle-end"]
    tw = w["train-whole"]
    assert tw["holding"] is True and tw["n_scrapes"] == 60
    u = tw["metrics"]["gcs_simulated_dcgm_fi_dev_gpu_util"]
    assert u["real"]["mean"] == pytest.approx(98.0) and u["simulated"] == 90
    assert u["real_minus_simulated"] == pytest.approx(8.0)
    assert u["share_within_tolerance"] == 1.0 and u["tolerance"] == 10
    assert u["real_source"] == "DCGM_FI_DEV_GPU_UTIL_RATIO"
    m = tw["metrics"]["gcs_simulated_dcgm_fi_dev_fb_used"]
    assert m["simulated"] == L4_MIB // 2 and m["real"]["mean"] == 4000.0
    assert m["real_minus_simulated"] == 4000 - L4_MIB // 2
    assert m["share_within_tolerance"] == 0.0 and m["tolerance"] == pytest.approx(L4_MIB * 0.10)
    assert w["train-steady"]["n_scrapes"] == 30  # after the first 30 s of the job
    iw = w["infer-whole"]  # infer-load + infer: the vLLM container holds the GPU from its start
    assert iw["n_scrapes"] == 50 and iw["phases"] == ["infer-load", "infer"]
    assert iw["metrics"]["gcs_simulated_dcgm_fi_dev_gpu_util"]["real"]["mean"] == pytest.approx((10 * 5 + 40 * 60) / 50)
    assert w["infer-steady"]["phases"] == ["infer"] and w["infer-steady"]["n_scrapes"] == 40
    idle = w["idle-start"]
    assert idle["holding"] is False and idle["metrics"]["gcs_simulated_dcgm_fi_dev_gpu_util"]["simulated"] == 0
    assert idle["metrics"]["gcs_simulated_dcgm_fi_dev_fb_used"]["real_minus_simulated"] == 400  # driver/context
    assert idle["gpu_allocated"]["simulated"] == 0 and "no DCGM counterpart" in idle["gpu_allocated"]["real"]
    assert out["labels"]["shared"] == ["Hostname", "UUID", "gpu", "modelName"]
    assert out["labels"]["aliases"] == {"hostname": "Hostname"}
    assert "DCGM_FI_DEV_BOARD_POWER_WATTS" in out["real_only"]
    assert out["scrapes"] == {"total": 140, "ok": 140, "failed": 0}


def test_comparison_counts_failed_scrapes_and_never_fills_them(tmp_path):
    out = realvm.compare(make_run(tmp_path, util, used, fail_at={15, 16, 17}))
    assert out["scrapes"] == {"total": 140, "ok": 137, "failed": 3}
    tw = next(x for x in out["windows"] if x["window"] == "train-whole")
    assert tw["n_scrapes"] == 57 and tw["n_failed"] == 3
    assert tw["metrics"]["gcs_simulated_dcgm_fi_dev_gpu_util"]["real"]["n"] == 57


def test_capacity_falls_back_to_used_plus_free_plus_reserved(tmp_path):
    run = make_run(tmp_path, util, used)
    lines = [json.loads(x) for x in (run / "dcgm.jsonl").read_text().splitlines()]
    for x in lines:
        x["values"].pop('DCGM_FI_DEV_FB_CAPACITY_BYTES{gpu="0"}')
        x["values"]['DCGM_FI_DEV_FB_RESERVED_BYTES{gpu="0"}'] = 300 * 2**20
    (run / "dcgm.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    assert realvm.compare(run)["gpu"]["capacity_mib"] == L4_MIB


def test_comparison_refuses_a_run_it_cannot_judge(tmp_path):
    run = make_run(tmp_path, util, used)
    phases = (run / "phases.jsonl").read_text().splitlines()
    (run / "phases.jsonl").write_text("\n".join(p for p in phases if '"train"' not in p) + "\n")
    with pytest.raises(ValueError, match="train"):
        realvm.compare(run)
    (tmp_path / "b").mkdir()
    run2 = make_run(tmp_path / "b", util, used)
    (run2 / "run.json").write_text(json.dumps({"run_id": run2.name, "simulated": True}))
    with pytest.raises(ValueError, match="simulated"):
        realvm.compare(run2)
    (tmp_path / "c").mkdir()
    run3 = make_run(tmp_path / "c", util, used)
    lines = [json.loads(x) for x in (run3 / "dcgm.jsonl").read_text().splitlines()]
    for x in lines:
        x["values"] = {k: v for k, v in x["values"].items() if "GPU_UTIL" not in k}
    (run3 / "dcgm.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    with pytest.raises(ValueError, match="utilisation"):
        realvm.compare(run3)


def test_compare_cli_writes_and_checks_comparison_json(tmp_path):
    run = make_run(tmp_path, util, used)
    assert realvm.main(["compare", "--run", str(run)]) == 0
    written = json.loads((run / "comparison.json").read_text())
    assert written == json.loads(json.dumps(realvm.compare(run)))
    assert realvm.main(["compare", "--run", str(run), "--check"]) == 0
    written["windows"][1]["metrics"]["gcs_simulated_dcgm_fi_dev_gpu_util"]["simulated"] = 50
    (run / "comparison.json").write_text(json.dumps(written))
    assert realvm.main(["compare", "--run", str(run), "--check"]) == 1


def test_runinfo_writes_run_json_marked_real_with_synthetic_load(tmp_path):
    assert realvm.main(["runinfo", "--out", str(tmp_path / "r"), "run_id=realvm-x", "hourly_usd=0.7068",
                        "gpu_name=NVIDIA L4", "simulated=true"]) == 0
    meta = json.loads((tmp_path / "r" / "run.json").read_text())
    assert meta == {"run_id": "realvm-x", "hourly_usd": 0.7068, "gpu_name": "NVIDIA L4", "simulated": False,
                    "synthetic_workload": True}  # a pair can never make the run simulated
    with pytest.raises(ValueError):
        realvm.runinfo(tmp_path, ["no-equals-sign"])


def test_the_training_job_is_valid_python_with_a_seconds_flag():
    import ast
    src = (ROOT / "runbook" / "workloads" / "train_synthetic.py").read_text()
    tree = ast.parse(src)
    assert '"--seconds"' in src and "synthetic" in ast.get_docstring(tree).lower()
