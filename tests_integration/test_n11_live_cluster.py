"""N1.1 integration: needs the live kind cluster from `make cluster`. Run with `make test-integration`.

Not collected by the normal suite (D-3). Without the cluster every test here fails; nothing is skipped.
"""
import json
import os
import subprocess
import time
import urllib.parse
import uuid

import pytest

from gcs.cluster import DEFAULT_CLUSTER, sim_nodes

CLUSTER = os.environ.get("GCS_CLUSTER", DEFAULT_CLUSTER)  # `make test-integration CLUSTER=...` sets it
CONTEXT = f"kind-{CLUSTER}"
SIM_NODES = sim_nodes(CLUSTER)
PAUSE = "registry.k8s.io/pause:3.10"
BY_GPUS = {n.name: n.gpus for n in SIM_NODES}
BIG = next(n.name for n in SIM_NODES if n.gpus == 8)
SMALL = sorted(n.name for n in SIM_NODES if n.gpus == 4)


def kubectl(*args, stdin=None, check=True):
    p = subprocess.run(["kubectl", "--context", CONTEXT, *args], check=False, input=stdin, capture_output=True, text=True,
                       timeout=120)
    if check and p.returncode != 0:
        raise AssertionError(f"kubectl {' '.join(args)} failed: {p.stderr.strip()}")
    return p.stdout


def get_json(*args):
    return json.loads(kubectl(*args, "-o", "json"))


def proxy(service, port, path):
    """GET through the API server's service proxy: no port-forward needed."""
    return kubectl("get", "--raw", f"/api/v1/namespaces/monitoring/services/{service}:{port}/proxy{path}")


def wait(fn, timeout=120, every=2.0, what="condition"):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise AssertionError(f"timed out after {timeout}s waiting for {what} (last: {last!r})")


@pytest.fixture
def ns():
    name = f"gcs-it-{uuid.uuid4().hex[:6]}"
    kubectl("create", "namespace", name)
    yield name
    kubectl("delete", "namespace", name, "--wait=true", "--timeout=120s", check=False)


def make_pod(ns, name, gpus, *, annotations=None, node=None):
    spec = {"containers": [{"name": "main", "image": PAUSE, "resources": {
        "requests": {"cpu": "10m", "memory": "16Mi"},
        "limits": {"nvidia.com/gpu": str(gpus), "memory": "16Mi"}}}],
        "terminationGracePeriodSeconds": 0}
    if node:
        spec["nodeSelector"] = {"kubernetes.io/hostname": node}
    body = {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": name, "namespace": ns, "annotations": annotations or {}}, "spec": spec}
    kubectl("apply", "-f", "-", stdin=json.dumps(body))


def node_of(ns, name):
    return get_json("-n", ns, "get", "pod", name).get("spec", {}).get("nodeName")


def unschedulable_reason(ns, name):
    pod = get_json("-n", ns, "get", "pod", name)
    if pod["spec"].get("nodeName"):
        return None
    conds = [c for c in pod["status"].get("conditions", []) if c["type"] == "PodScheduled"]
    if conds and conds[0]["status"] == "False" and conds[0].get("reason") == "Unschedulable":
        return conds[0].get("message", "")
    return None


def test_workers_advertise_simulated_gpus():
    nodes = {n["metadata"]["name"]: n for n in get_json("get", "nodes")["items"]}
    for spec in SIM_NODES:
        n = nodes[spec.name]
        assert n["status"]["capacity"]["nvidia.com/gpu"] == str(spec.gpus)
        assert n["status"]["allocatable"]["nvidia.com/gpu"] == str(spec.gpus)
        assert n["metadata"]["labels"]["nvidia.com/gpu.product"] == spec.model
        assert n["metadata"]["labels"]["gcs.simulated/gpu"] == "true"
    others = [name for name in nodes if name not in BY_GPUS]
    assert others == [f"{CLUSTER}-control-plane"]
    assert "nvidia.com/gpu" not in nodes[f"{CLUSTER}-control-plane"]["status"]["capacity"]


def test_gpu_pods_schedule_only_where_capacity_exists(ns):
    make_pod(ns, "eight", 8)
    assert wait(lambda: node_of(ns, "eight"), what="the 8-GPU pod to bind") == BIG
    for name in ("four-a", "four-b"):
        make_pod(ns, name, 4)
    placed = sorted(wait(lambda n=n: node_of(ns, n), what=f"{n} to bind") for n in ("four-a", "four-b"))
    assert placed == SMALL, "each 4-GPU pod needs a whole 4-GPU node once the 8-GPU node is full"
    make_pod(ns, "five", 5)
    make_pod(ns, "sixteen", 16)
    for name in ("five", "sixteen"):
        msg = wait(lambda n=name: unschedulable_reason(ns, n), what=f"{name} to be reported unschedulable")
        assert "Insufficient nvidia.com/gpu" in msg, msg
    time.sleep(5)
    assert node_of(ns, "five") is None and node_of(ns, "sixteen") is None
    print(f"pending as expected: five, sixteen; reason: {msg}")
    kubectl("-n", ns, "delete", "pod", "eight", "--wait=true", "--timeout=60s")
    assert wait(lambda: node_of(ns, "five"), what="five to bind once 8 GPUs free up") == BIG
    assert node_of(ns, "sixteen") is None, "no node has 16 GPUs"
    print(f"placements: eight->{BIG} (then deleted), four-a/four-b->{placed}, five->{BIG}, sixteen pending")


def metric_lines(name):
    return [ln for ln in proxy("simgpu-exporter", 9400, "/metrics").splitlines() if ln.startswith(name + "{")]


def test_exporter_metrics_follow_which_pods_hold_which_gpus(ns):
    make_pod(ns, "holder", 2, node=BIG,
             annotations={"gcs.simulated/gpu-util-percent": "77", "gcs.simulated/gpu-mem-mib": "1000"})
    assert wait(lambda: node_of(ns, "holder"), what="holder to bind") == BIG

    def held():
        lines = [ln for ln in metric_lines("gcs_simulated_dcgm_fi_dev_gpu_util")
                 if f'Hostname="{BIG}"' in ln and 'pod="holder"' in ln]
        return lines if len(lines) == 2 else None

    lines = wait(held, what="the exporter to report holder's GPUs")
    assert all(ln.endswith(" 77") and 'simulated="true"' in ln for ln in lines), lines
    fb = [ln for ln in metric_lines("gcs_simulated_dcgm_fi_dev_fb_used") if 'pod="holder"' in ln]
    assert len(fb) == 2 and all(ln.endswith(" 1000") for ln in fb), fb
    util = metric_lines("gcs_simulated_dcgm_fi_dev_gpu_util")
    assert len(util) == sum(BY_GPUS.values())
    assert all('simulated="true"' in ln for ln in util)
    print("\n".join(lines))
    kubectl("-n", ns, "delete", "pod", "holder", "--wait=true", "--timeout=60s")
    wait(lambda: not any('pod="holder"' in ln for ln in metric_lines("gcs_simulated_dcgm_fi_dev_gpu_util")),
         what="the GPUs to be released")


def gpus_held_by(pod):
    return sorted(ln.split('gpu="', 1)[1].split('"', 1)[0] for ln in metric_lines("gcs_simulated_dcgm_fi_dev_gpu_util")
                  if f'pod="{pod}"' in ln)


def test_gpu_indices_stay_with_their_pod_when_an_older_pod_goes(ns):
    """A running pod's simulated GPUs never move: deleting an older pod on the same node frees only its GPUs."""
    make_pod(ns, "older", 2, node=BIG)
    assert wait(lambda: node_of(ns, "older"), what="older to bind") == BIG
    wait(lambda: len(gpus_held_by("older")) == 2, what="the exporter to see older")
    make_pod(ns, "younger", 2, node=BIG)
    assert wait(lambda: node_of(ns, "younger"), what="younger to bind") == BIG
    before = wait(lambda: (g := gpus_held_by("younger")) and len(g) == 2 and g, what="the exporter to see younger")
    assert set(before).isdisjoint(gpus_held_by("older"))
    kubectl("-n", ns, "delete", "pod", "older", "--wait=true", "--timeout=60s")
    wait(lambda: not gpus_held_by("older"), what="older's GPUs to be released")
    after = gpus_held_by("younger")
    assert after == before, f"younger's GPUs moved from {before} to {after}"
    print(f"younger kept GPUs {after} on {BIG} after older was deleted")


def test_prometheus_scrapes_the_simulated_exporter():
    q = urllib.parse.quote('gcs_simulated_dcgm_fi_dev_gpu_util{simulated="true"}')

    def series():
        out = json.loads(proxy("prometheus", 9090, f"/api/v1/query?query={q}"))
        res = out["data"]["result"]
        return res if len(res) == sum(BY_GPUS.values()) else None

    res = wait(series, timeout=180, every=5, what="Prometheus to hold one series per simulated GPU")
    assert {r["metric"]["Hostname"] for r in res} == set(BY_GPUS)
    assert all(not any(k.startswith("exported_") for k in r["metric"]) for r in res), "a label clashed on scrape"
    targets = json.loads(proxy("prometheus", 9090, "/api/v1/targets"))["data"]["activeTargets"]
    exporter = [t for t in targets if t["labels"]["job"] == "simgpu-exporter"]
    assert [t["health"] for t in exporter] == ["up"], exporter
    print(f"prometheus: {len(res)} simulated GPU series, exporter target up")


def test_grafana_serves_the_simulated_dashboard():
    health = json.loads(wait(lambda: proxy("grafana", 3000, "/api/health"), what="grafana health"))
    assert health["database"] == "ok"
    found = json.loads(proxy("grafana", 3000, "/api/search?query=Simulated"))
    assert [d["uid"] for d in found] == ["gcs-simulated-gpus"], found
    dash = json.loads(proxy("grafana", 3000, "/api/dashboards/uid/gcs-simulated-gpus"))["dashboard"]
    assert "Simulated" in dash["title"]
    print(f"grafana {health.get('version')}: dashboard {dash['title']!r}, {len(dash['panels'])} panels")
