"""N1.1: the kind cluster and its simulated GPU nodes, generated from one table (gcs.cluster.GPU_MIX)."""
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from gcs import cluster, simgpu

ROOT = Path(__file__).resolve().parents[1]


class FakeKube:
    """Stands in for subprocess.run and the node listing: records every command, serves node status."""

    def __init__(self, nodes, allocatable=True):
        self.calls = []
        self.nodes = nodes
        self.allocatable = allocatable
        self.patched = {}

    def run(self, cmd, **kw):
        self.calls.append((list(cmd), kw))
        if "patch" in cmd:
            self.patched[cmd[cmd.index("node") + 1]] = json.loads(cmd[cmd.index("-p") + 1])[0]["value"]
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def get_nodes(self, name=cluster.DEFAULT_CLUSTER):
        return {"items": [{"metadata": {"name": n.name}, "status": {
            "capacity": {simgpu.GPU_RESOURCE: self.patched[n.name]} if n.name in self.patched else {},
            "allocatable": ({simgpu.GPU_RESOURCE: self.patched[n.name]}
                            if self.allocatable and n.name in self.patched else {})}} for n in self.nodes]}


class FakeClock:
    """Stands in for the time module in gcs.cluster: sleep advances monotonic instead of waiting."""

    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


def make_targets():
    """Makefile rules as {target: (prerequisites, [recipe lines])}."""
    rules, cur = {}, None
    for line in (ROOT / "Makefile").read_text().splitlines():
        if line.startswith("\t") and cur:
            rules[cur][1].append(line.strip())
        elif ":" in line and not line.startswith(("#", ".", " ")) and ":=" not in line and "?=" not in line:
            cur, deps = line.split(":", 1)
            rules[cur] = (deps.split(), [])
        else:
            cur = None
    return rules


def test_nodes_advertise_the_simulated_gpu_mix(monkeypatch):
    """Contract: kind creates the workers the patches name, each labelled with its simulated model; `make cluster`
    runs `patch-gpus`, and `patch-gpus` really issues one status patch per worker advertising exactly its GPU
    count as nvidia.com/gpu (what the scheduler reads)."""
    cfg = yaml.safe_load(cluster.to_yaml(cluster.kind_config()))
    assert cfg["kind"] == "Cluster" and cfg["apiVersion"] == "kind.x-k8s.io/v1alpha4" and cfg["name"] == "gcs"
    roles = [n["role"] for n in cfg["nodes"]]
    assert roles == ["control-plane", "worker", "worker", "worker"]
    workers = cfg["nodes"][1:]
    # kind names workers <cluster>-worker, <cluster>-worker2, ... in config order
    kind_names = ["gcs-worker" if i == 1 else f"gcs-worker{i}" for i in range(1, len(workers) + 1)]
    assert [n.name for n in cluster.SIM_NODES] == kind_names
    assert sorted(n.gpus for n in cluster.SIM_NODES) == [4, 4, 8]
    for spec, w in zip(cluster.SIM_NODES, workers, strict=True):
        labels = w["labels"]
        assert labels[simgpu.SIM_LABEL] == "true"
        assert labels["nvidia.com/gpu.product"] == spec.model and spec.model.startswith("simulated-")
        assert labels["nvidia.com/gpu.memory"] == str(spec.memory_mib)
        assert labels["nvidia.com/gpu.count"] == str(spec.gpus)
    # the CLI entry point `make gpus` calls really patches every worker's status
    fake = FakeKube(cluster.SIM_NODES)
    monkeypatch.setattr(cluster.subprocess, "run", fake.run)
    monkeypatch.setattr(cluster, "get_nodes", fake.get_nodes)
    monkeypatch.setattr(cluster, "time", FakeClock())  # a broken patch fails at once, not after the 90 s wait
    assert cluster.main(["patch-gpus", "--cluster", "gcs"]) == 0
    patches = [(c, kw) for c, kw in fake.calls if "patch" in c]
    assert [c for c, _ in patches] == [
        ["kubectl", "--context", "kind-gcs", "patch", "node", n.name, "--subresource=status", "--type=json", "-p",
         json.dumps([{"op": "add", "path": "/status/capacity/nvidia.com~1gpu", "value": str(n.gpus)}])]
        for n in cluster.SIM_NODES]
    assert all(kw.get("check") is True for _, kw in patches), "a failed patch must stop make cluster"
    rules = make_targets()
    assert rules["cluster"][0] == ["docker-info", "kind-up", "gpus", "images", "monitoring"]
    assert rules["gpus"][1] == ["$(PY) -m gcs.cluster patch-gpus --cluster $(CLUSTER)"]
    # the exporter reads back the same nodes from what the cluster advertises
    as_api = {"items": [{"metadata": {"name": w.name, "labels": cluster.node_labels(w)},
                         "status": {"capacity": {"nvidia.com/gpu": str(w.gpus)}}} for w in cluster.SIM_NODES]}
    assert [(n.name, n.gpus, n.model, n.memory_mib) for n in simgpu.sim_nodes(as_api)] == \
        [(w.name, w.gpus, w.model, w.memory_mib) for w in cluster.SIM_NODES]


def test_patch_gpus_fails_when_the_kubelet_never_reports_allocatable(monkeypatch, capsys):
    fake = FakeKube(cluster.SIM_NODES, allocatable=False)
    monkeypatch.setattr(cluster.subprocess, "run", fake.run)
    monkeypatch.setattr(cluster, "get_nodes", fake.get_nodes)
    monkeypatch.setattr(cluster.time, "sleep", lambda s: None)
    assert cluster.patch_gpus("gcs", timeout=0) == 1
    assert "allocatable=None" in capsys.readouterr().err


def test_committed_kind_yaml_matches_the_generator():
    assert (ROOT / "cluster" / "kind.yaml").read_text() == cluster.kind_yaml(), \
        "cluster/kind.yaml drifted: run `uv run python -m gcs.cluster kind-config > cluster/kind.yaml`"


def test_cluster_name_flows_from_the_makefile_to_every_command(monkeypatch):
    """One source for the cluster name: CLUSTER= reaches kind, kubectl and patch-gpus, and node names follow it."""
    out = subprocess.run(["make", "-n", "cluster", "test-integration", "clean-cluster", "CLUSTER=foo"], cwd=ROOT,
                         check=True, capture_output=True, text=True).stdout
    assert "kind create cluster --name foo --config cluster/kind.yaml" in out
    assert "-m gcs.cluster patch-gpus --cluster foo" in out
    assert "kubectl --context kind-foo apply" in out and "GCS_CLUSTER=foo " in out
    assert "kind delete cluster --name foo" in out
    assert "gcs" not in out.replace("gcs.cluster", "").replace("src/gcs/", ""), out
    fake = FakeKube(cluster.sim_nodes("foo"))
    monkeypatch.setattr(cluster.subprocess, "run", fake.run)
    monkeypatch.setattr(cluster, "get_nodes", fake.get_nodes)
    assert cluster.main(["patch-gpus", "--cluster", "foo"]) == 0
    assert [c[:6] for c, _ in fake.calls] == [["kubectl", "--context", "kind-foo", "patch", "node", n]
                                              for n in ("foo-worker", "foo-worker2", "foo-worker3")]


def test_every_kubectl_call_names_the_cluster_context():
    """Safety: the tooling can never act on whatever cluster happens to be the current kubectl context."""
    assert cluster.kubectl("get", "nodes")[:3] == ["kubectl", "--context", "kind-gcs"]
    assert cluster.kubectl("get", "nodes", cluster="x")[:3] == ["kubectl", "--context", "kind-x"]
    make = (ROOT / "Makefile").read_text().splitlines()
    assert "KUBECTL := kubectl --context $(KCTX)" in make and "KCTX := kind-$(CLUSTER)" in make
    assert "CLUSTER ?= gcs" in make
    raw = [ln for ln in make if "kubectl" in ln and not ln.startswith(("KUBECTL :=", "#"))]
    assert raw == [], f"call kubectl through $(KUBECTL) only: {raw}"
    it = (ROOT / "tests_integration" / "test_n11_live_cluster.py").read_text()
    assert 'CONTEXT = f"kind-{CLUSTER}"' in it and it.count('"kubectl"') == 1


def test_wait_for_gpus_requires_capacity_and_allocatable(monkeypatch):
    seen = {"gcs-worker": ("4", "4"), "gcs-worker2": ("4", None), "gcs-worker3": ("8", "8")}

    def fake_nodes(name="gcs"):
        return {"items": [{"metadata": {"name": n}, "status": {
            "capacity": {"nvidia.com/gpu": c}, "allocatable": ({"nvidia.com/gpu": a} if a else {})}}
            for n, (c, a) in seen.items()]}

    monkeypatch.setattr(cluster, "get_nodes", fake_nodes)
    assert cluster.missing_gpus(cluster.SIM_NODES) == ["gcs-worker2: capacity=4 allocatable=None, want 4"]
    seen["gcs-worker2"] = ("4", "4")
    assert cluster.missing_gpus(cluster.SIM_NODES) == []
    seen["gcs-worker3"] = ("4", "4")
    assert cluster.missing_gpus(cluster.SIM_NODES) == ["gcs-worker3: capacity=4 allocatable=4, want 8"]


@pytest.mark.parametrize("obj", [
    {"a": "true", "b": 3, "c": ["x: y", {"d": "it's"}], "e": {"f": "", "g": True}},
    {"nodes": [{"role": "control-plane"}, {"role": "worker", "labels": {"k.io/x": "1"}}]},
])
def test_yaml_emitter_round_trips(obj):
    assert yaml.safe_load(cluster.to_yaml(obj)) == obj
