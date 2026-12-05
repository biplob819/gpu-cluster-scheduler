"""N1.1: monitoring manifests (Prometheus, Grafana, simulated exporter) and where the integration tests live."""
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MON = ROOT / "cluster" / "monitoring"


def docs(name):
    return [d for d in yaml.safe_load_all((MON / name).read_text()) if d]


def find(name, kind, obj_name):
    hits = [d for d in docs(name) if d["kind"] == kind and d["metadata"]["name"] == obj_name]
    assert len(hits) == 1, (name, kind, obj_name)
    return hits[0]


def test_every_manifest_is_in_the_monitoring_namespace_and_images_are_pinned():
    files = sorted(p.name for p in MON.glob("*.yaml"))
    assert files == ["grafana.yaml", "namespace.yaml", "prometheus.yaml", "simgpu-exporter.yaml"]
    images = []
    for f in files:
        for d in docs(f):
            if d["kind"] in ("Namespace", "ClusterRole", "ClusterRoleBinding"):
                continue
            assert d["metadata"].get("namespace") == "monitoring", (f, d["kind"], d["metadata"]["name"])
            if d["kind"] == "Deployment":
                images += [c["image"] for c in d["spec"]["template"]["spec"]["containers"]]
    assert len(images) == 3
    for img in images:
        assert re.fullmatch(r"[\w./-]+:[\w.-]+", img) and not img.endswith(":latest"), img


def test_prometheus_scrapes_the_simulated_exporter():
    prom_cfg = yaml.safe_load(find("prometheus.yaml", "ConfigMap", "prometheus-config")["data"]["prometheus.yml"])
    jobs = {j["job_name"]: j for j in prom_cfg["scrape_configs"]}
    targets = [t for sc in jobs["simgpu-exporter"]["static_configs"] for t in sc["targets"]]
    assert targets == ["simgpu-exporter.monitoring.svc:9400"]
    assert all("labels" not in sc for sc in jobs["simgpu-exporter"]["static_configs"]), \
        "a target label named like a sample label renames it to exported_<name> on scrape"
    svc = find("simgpu-exporter.yaml", "Service", "simgpu-exporter")
    assert [p["port"] for p in svc["spec"]["ports"]] == [9400]
    dep = find("simgpu-exporter.yaml", "Deployment", "simgpu-exporter")
    labels = dep["spec"]["template"]["metadata"]["labels"]
    assert svc["spec"]["selector"].items() <= labels.items()
    assert dep["spec"]["selector"]["matchLabels"].items() <= labels.items()
    c = dep["spec"]["template"]["spec"]["containers"][0]
    assert c["command"] == ["python", "/app/simgpu.py", "serve", "--port", "9400"]
    assert [p["containerPort"] for p in c["ports"]] == [9400]
    make = (ROOT / "Makefile").read_text()
    assert "create configmap simgpu-code --from-file=simgpu.py=src/gcs/simgpu.py" in make, \
        "the exporter must run the repo's tested module, not a copy"
    vols = dep["spec"]["template"]["spec"]["volumes"]
    assert vols == [{"name": "code", "configMap": {"name": "simgpu-code"}}]


def test_exporter_rbac_is_read_only():
    """Exactly what the exporter needs (it lists nodes and pods) and nothing that writes."""
    role = find("simgpu-exporter.yaml", "ClusterRole", "simgpu-exporter")
    assert role["rules"] == [{"apiGroups": [""], "resources": ["nodes", "pods"], "verbs": ["get", "list", "watch"]}]
    dep = find("simgpu-exporter.yaml", "Deployment", "simgpu-exporter")["spec"]["template"]["spec"]
    assert dep["serviceAccountName"] == "simgpu-exporter", "without it the pod runs as default and cannot list"
    sa = find("simgpu-exporter.yaml", "ServiceAccount", "simgpu-exporter")
    assert sa["metadata"]["namespace"] == "monitoring"
    binding = find("simgpu-exporter.yaml", "ClusterRoleBinding", "simgpu-exporter")
    assert binding["roleRef"]["name"] == "simgpu-exporter"
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "simgpu-exporter", "namespace": "monitoring"}]


def test_grafana_dashboard_shows_only_simulated_metrics():
    dash = json.loads((MON / "dashboards" / "simulated-gpus.json").read_text())
    assert "Simulated" in dash["title"] and "simulated" in dash["tags"]
    ds = yaml.safe_load(find("grafana.yaml", "ConfigMap", "grafana-datasources")["data"]["datasources.yaml"])
    (prom,) = ds["datasources"]
    assert prom["url"] == "http://prometheus.monitoring.svc:9090"
    exprs = []
    for panel in dash["panels"]:
        assert "simulated" in panel["title"].lower(), panel["title"]
        assert panel["datasource"]["uid"] == prom["uid"]
        exprs += [t["expr"] for t in panel["targets"]]
    assert exprs and all("gcs_simulated_" in e and 'simulated="true"' in e for e in exprs), exprs
    grafana = find("grafana.yaml", "Deployment", "grafana")["spec"]["template"]["spec"]
    env = {e["name"]: e.get("value") for e in grafana["containers"][0]["env"]}
    assert env["GF_AUTH_ANONYMOUS_ENABLED"] == "true" and env["GF_AUTH_ANONYMOUS_ORG_ROLE"] == "Viewer"
    assert not any("PASSWORD" in k for k in env), "no credentials in manifests"
    assert {"name": "dashboards", "configMap": {"name": "grafana-dashboards"}} in grafana["volumes"]


def test_integration_tests_live_outside_the_default_suite():
    """D-3: the live-cluster tests are never collected (so never silently skipped) by the normal suite."""
    cfg = (ROOT / "pyproject.toml").read_text().split("[tool.pytest.ini_options]", 1)[1].split("\n[", 1)[0]
    assert 'testpaths = ["tests"]' in cfg
    it = ROOT / "tests_integration"
    files = sorted(p.name for p in it.glob("test_*.py"))
    assert files == ["test_n11_live_cluster.py", "test_n21_replay_live.py"]
    assert not any(p.name == "conftest.py" for p in it.rglob("*"))
    for name in files:
        text = (it / name).read_text()
        assert not re.search(r"pytest\.(skip|importorskip|xfail)|mark\.(skip|skipif|xfail)", text), \
            f"{name}: a missing cluster must fail, not skip"
    make = (ROOT / "Makefile").read_text()
    assert ("test-integration:\n\tGCS_CLUSTER=$(CLUSTER) PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q "
            "-c pyproject.toml -o addopts= tests_integration") in make


def mounts(container):
    return {m["name"]: m["mountPath"] for m in container["volumeMounts"]}


def test_prometheus_and_grafana_read_their_config_from_where_it_is_mounted():
    prom = find("prometheus.yaml", "Deployment", "prometheus")["spec"]["template"]["spec"]
    pc = prom["containers"][0]
    cfg_arg = [a for a in pc["args"] if a.startswith("--config.file=")]
    vol = {v["name"]: v for v in prom["volumes"]}
    key = next(iter(find("prometheus.yaml", "ConfigMap", "prometheus-config")["data"]))
    assert vol["config"]["configMap"]["name"] == "prometheus-config"
    assert cfg_arg == [f"--config.file={mounts(pc)['config']}/{key}"] == ["--config.file=/etc/prometheus/prometheus.yml"]
    assert "--storage.tsdb.path=/prometheus" in pc["args"] and mounts(pc)["data"] == "/prometheus"

    graf = find("grafana.yaml", "Deployment", "grafana")["spec"]["template"]["spec"]
    gm = mounts(graf["containers"][0])
    assert gm == {"datasources": "/etc/grafana/provisioning/datasources",
                  "provider": "/etc/grafana/provisioning/dashboards",
                  "dashboards": "/var/lib/grafana/dashboards"}
    gvol = {v["name"]: v["configMap"]["name"] for v in graf["volumes"]}
    assert gvol == {"datasources": "grafana-datasources", "provider": "grafana-dashboard-provider",
                    "dashboards": "grafana-dashboards"}
    provider = yaml.safe_load(find("grafana.yaml", "ConfigMap", "grafana-dashboard-provider")["data"]["provider.yaml"])
    (prov,) = provider["providers"]
    assert prov["type"] == "file" and prov["options"]["path"] == gm["dashboards"]
    make = (ROOT / "Makefile").read_text()
    assert "create configmap grafana-dashboards --from-file=cluster/monitoring/dashboards" in make
