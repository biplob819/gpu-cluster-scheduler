"""N1.1: the kind cluster and its simulated GPU nodes, generated from one table (gcs.cluster.SIM_NODES)."""
import json
from pathlib import Path

import pytest
import yaml

from gcs import cluster, simgpu

ROOT = Path(__file__).resolve().parents[1]


def test_nodes_advertise_the_simulated_gpu_mix():
    """Contract: kind creates the workers the patches name, each labelled with its simulated model, and the
    status patch advertises exactly its GPU count as nvidia.com/gpu (what the scheduler reads)."""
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
        cmd = cluster.patch_command(spec)
        assert cmd[:3] == ["kubectl", "--context", "kind-gcs"]
        assert cmd[3:6] == ["patch", "node", spec.name] and "--subresource=status" in cmd and "--type=json" in cmd
        patch = json.loads(cmd[cmd.index("-p") + 1])
        assert patch == [{"op": "add", "path": "/status/capacity/nvidia.com~1gpu", "value": str(spec.gpus)}]
    # the exporter reads back the same nodes from what the cluster advertises
    as_api = {"items": [{"metadata": {"name": w.name, "labels": cluster.node_labels(w)},
                         "status": {"capacity": {"nvidia.com/gpu": str(w.gpus)}}} for w in cluster.SIM_NODES]}
    assert [(n.name, n.gpus, n.model, n.memory_mib) for n in simgpu.sim_nodes(as_api)] == \
        [(w.name, w.gpus, w.model, w.memory_mib) for w in cluster.SIM_NODES]


def test_committed_kind_yaml_matches_the_generator():
    assert (ROOT / "cluster" / "kind.yaml").read_text() == cluster.kind_yaml(), \
        "cluster/kind.yaml drifted: run `uv run python -m gcs.cluster kind-config > cluster/kind.yaml`"


def test_every_kubectl_call_names_the_gcs_context():
    """Safety: the tooling can never act on whatever cluster happens to be the current kubectl context."""
    assert cluster.kubectl("get", "nodes")[:3] == ["kubectl", "--context", "kind-gcs"]
    make = (ROOT / "Makefile").read_text().splitlines()
    assert "KUBECTL := kubectl --context $(KCTX)" in make and "KCTX := kind-$(CLUSTER)" in make
    assert "CLUSTER := gcs" in make
    raw = [ln for ln in make if "kubectl" in ln and not ln.startswith(("KUBECTL :=", "#"))]
    assert raw == [], f"call kubectl through $(KUBECTL) only: {raw}"
    it = (ROOT / "tests_integration" / "test_n11_live_cluster.py").read_text()
    assert 'CONTEXT = "kind-gcs"' in it and it.count('"kubectl"') == 1


def test_wait_for_gpus_requires_capacity_and_allocatable(monkeypatch):
    seen = {"gcs-worker": ("4", "4"), "gcs-worker2": ("4", None), "gcs-worker3": ("8", "8")}

    def fake_nodes():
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
