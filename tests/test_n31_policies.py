"""N3.1: what each policy turns a trace job into, the vendor pins, the policy manifests, and the checks that no
policy state survives between repeats (D-20, D-21)."""
import hashlib
import json
import re
from pathlib import Path

import pytest
import yaml

from gcs import cluster, policies, replay, traces
from gcs.traces import TraceJob

ROOT = Path(__file__).resolve().parents[1]
TRACE = traces.read_trace(ROOT / "traces" / "synthetic-v1-seed42")


def tj(job_id, kind, gpus_per_pod, gang, team="research-a", priority=100, duration=600.0):
    queue = {"train": "training", "infer": "inference", "exp": "experiments"}[kind]
    return TraceJob(job_id=job_id, kind=kind, team=team, queue=queue, priority=priority, gpus_per_pod=gpus_per_pod,
                    gang_size=gang, submit_s=0.0, duration_s=duration, service_ms=200.0 if kind == "infer" else None,
                    source="synthetic", source_ref=None, synthetic=True, simulated=True)


def objects(policy, job):
    return policies.job_objects(policy, job, run_id="run-1", namespace="ns-1", speedup=30, trace_id="t",
                                synthetic=True)


def job_of(objs):
    [j] = [o for o in objs if o["kind"] == "Job"]
    return j


GANG = tj("j002-train", "train", 4, 2)


def test_every_policy_is_known_and_unknown_ones_are_refused():
    assert policies.POLICY_NAMES == ("default", "gang", "pack", "spread", "timeslice", "quota-preempt")
    assert replay.POLICIES == policies.POLICY_NAMES
    with pytest.raises(ValueError, match="policy"):
        policies.get("kai")


def test_default_policy_objects_are_the_n21_job_unchanged():
    objs = objects("default", GANG)
    assert objs == [replay.job_manifest(GANG, run_id="run-1", namespace="ns-1", speedup=30, trace_id="t",
                                        synthetic=True)]
    assert policies.namespace_objects("default", "ns-1") == []


def test_gang_policy_makes_a_podgroup_per_job_before_the_job():
    objs = objects("gang", GANG)
    assert [o["kind"] for o in objs] == ["PodGroup", "Job"], "the PodGroup exists before its pods"
    pg = objs[0]
    assert pg["apiVersion"] == "scheduling.volcano.sh/v1beta1"
    assert pg["metadata"] == {"name": "j002-train", "namespace": "ns-1", "labels": pg["metadata"]["labels"]}
    assert pg["metadata"]["labels"]["gcs.run-id"] == "run-1"
    assert pg["spec"] == {"minMember": 2, "minResources": {"nvidia.com/gpu": "8"}, "queue": "default"}
    pod = objs[1]["spec"]["template"]
    assert pod["spec"]["schedulerName"] == "volcano"
    assert pod["metadata"]["annotations"]["scheduling.k8s.io/group-name"] == "j002-train"
    assert "priorityClassName" not in pod["spec"], "gang changes gang semantics only, not priority"


@pytest.mark.parametrize(("policy", "scheduler"), [("pack", "gcs-pack"), ("spread", "gcs-spread")])
def test_pack_and_spread_use_the_second_schedulers_profiles(policy, scheduler):
    objs = objects(policy, GANG)
    assert [o["kind"] for o in objs] == ["Job"]
    spec = objs[0]["spec"]["template"]["spec"]
    assert spec["schedulerName"] == scheduler and "priorityClassName" not in spec
    assert spec["containers"][0]["command"] == ["sleep", "20.000"]


def test_timeslice_shares_only_one_gpu_single_pod_experiments_and_slows_them():
    small = tj("j001-exp", "exp", 1, 1, priority=10)
    c = job_of(objects("timeslice", small))["spec"]["template"]["spec"]["containers"][0]
    assert c["resources"]["limits"] == {"nvidia.com/gpu.shared": "1", "memory": "16Mi"}
    assert c["command"] == ["sleep", f"{600 * 1.6 / 30:.3f}"], "D-21: 2 replicas x 0.8 demand = 1.6x"
    assert policies.TIMESLICE_SLOWDOWN == policies.TIMESLICE_REPLICAS * int(replay.SIM_UTIL["exp"]) / 100 == 1.6
    for job in (tj("j002-exp", "exp", 2, 1, priority=10), tj("j003-infer", "infer", 1, 1, "product", 1000),
                tj("j005-train", "train", 1, 2)):
        c = job_of(objects("timeslice", job))["spec"]["template"]["spec"]["containers"][0]
        assert "nvidia.com/gpu.shared" not in c["resources"]["limits"], job.job_id
        assert c["command"] == ["sleep", "20.000"]
    assert sum(policies.shares_gpu(policies.get("timeslice"), j) for j in TRACE.jobs) == 9


def test_timeslice_advertises_two_replicas_per_gpu_on_one_l4_node():
    want = policies.expected_resources("timeslice", "gcs")
    assert want == {"gcs-worker": {"nvidia.com/gpu": 4}, "gcs-worker2": {"nvidia.com/gpu": 0, "nvidia.com/gpu.shared": 8},
                    "gcs-worker3": {"nvidia.com/gpu": 8}}
    assert policies.expected_resources("gang", "gcs") == {n.name: {"nvidia.com/gpu": n.gpus} for n in cluster.SIM_NODES}
    assert policies.shared_nodes("timeslice", "gcs") == {"gcs-worker2": 2}
    assert policies.shared_nodes("default", "gcs") == {}
    assert policies.parse_shared(policies.shared_text({"gcs-worker2": 2})) == {"gcs-worker2": 2}


def test_quota_preempt_queues_the_job_with_its_team_priority_and_re_runs_victims():
    for job, pc in ((GANG, "gcs-training"), (tj("j003-infer", "infer", 1, 1, "product", 1000), "gcs-inference"),
                    (tj("j001-exp", "exp", 1, 1, "research-b", 10), "gcs-experiments")):
        j = job_of(objects("quota-preempt", job))
        assert j["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] == f"lq-{job.team}"
        assert j["spec"]["suspend"] is True, "Kueue unsuspends the Job when it admits it"
        assert j["spec"]["backoffLimit"] == 0
        assert j["spec"]["podFailurePolicy"] == {
            "rules": [{"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]}]}
        assert j["spec"]["template"]["spec"]["priorityClassName"] == pc
        assert "schedulerName" not in j["spec"]["template"]["spec"]
    ns = policies.namespace_objects("quota-preempt", "ns-1")
    assert [(o["kind"], o["metadata"]["name"], o["spec"]["clusterQueue"]) for o in ns] == [
        ("LocalQueue", "lq-product", "cq-product"), ("LocalQueue", "lq-research-a", "cq-research-a"),
        ("LocalQueue", "lq-research-b", "cq-research-b")]
    assert all(o["metadata"]["namespace"] == "ns-1" and o["apiVersion"] == "kueue.x-k8s.io/v1beta2" for o in ns)


def manifest_docs(path):
    return [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]


def test_quotas_are_the_teams_shares_of_requested_gpu_hours():
    assert policies.quota_shares(TRACE, 16) == {"product": 4, "research-a": 6, "research-b": 6}
    assert policies.KUEUE_QUOTAS == policies.quota_shares(TRACE, 16)
    cqs = {d["metadata"]["name"]: d for d in manifest_docs("cluster/policies/quota-preempt/queues.yaml")
           if d["kind"] == "ClusterQueue"}
    assert set(cqs) == {f"cq-{t}" for t in policies.KUEUE_QUOTAS}
    for team, gpus in policies.KUEUE_QUOTAS.items():
        cq = cqs[f"cq-{team}"]["spec"]
        assert cq["cohortName"] == "gcs"
        [rg] = cq["resourceGroups"]
        res = {r["name"]: r["nominalQuota"] for r in rg["flavors"][0]["resources"]}
        assert res["nvidia.com/gpu"] == gpus and "borrowingLimit" not in json.dumps(rg)
        assert cq["preemption"]["withinClusterQueue"] == "LowerPriority"
        assert cq["preemption"]["reclaimWithinCohort"] == "Any"
        borrow = cq["preemption"].get("borrowWithinCohort")
        assert borrow == ({"policy": "LowerPriority", "maxPriorityThreshold": 100} if team == "product" else None)
    pcs = {d["metadata"]["name"]: d["value"] for d in manifest_docs("cluster/policies/quota-preempt/queues.yaml")
           if d["kind"] == "PriorityClass"}
    assert pcs == {name: prio for prio, name in policies.PRIORITY_CLASS.items()}
    assert {j.priority for j in TRACE.jobs} == set(policies.PRIORITY_CLASS)


def test_vendor_manifests_are_the_released_files_pinned_by_sha256_with_tagged_images():
    assert set(policies.VENDOR) == {"volcano", "kueue"}
    for v in policies.VENDOR.values():
        data = (ROOT / v.path).read_bytes()
        assert hashlib.sha256(data).hexdigest() == v.sha256, v.path
        assert v.version in v.url and v.version in v.path
        assert v.url.startswith(("https://github.com/kubernetes-sigs/kueue/releases/download/",
                                 "https://raw.githubusercontent.com/volcano-sh/volcano/"))
        images = set(re.findall(r"image:[ \t]+(\S+)", data.decode()))
        assert images, v.path
        for img in images:
            assert img.endswith(":" + v.version), f"{img} is not pinned to {v.version}"
    assert policies.vendor_images("gang") == sorted({"docker.io/volcanosh/vc-webhook-manager:v1.16.1",
                                                     "docker.io/volcanosh/vc-controller-manager:v1.16.1",
                                                     "docker.io/volcanosh/vc-scheduler:v1.16.1"})
    assert policies.vendor_images("quota-preempt") == ["registry.k8s.io/kueue/kueue:v0.20.9"]


def test_a_vendor_file_that_differs_from_its_pin_is_refused(tmp_path):
    v = policies.VENDOR["kueue"]
    bad = tmp_path / v.path
    bad.parent.mkdir(parents=True)
    bad.write_bytes((ROOT / v.path).read_bytes() + b"# edited\n")
    with pytest.raises(policies.PolicyError, match="sha256"):
        policies.check_vendor("quota-preempt", root=tmp_path)
    policies.check_vendor("quota-preempt", root=ROOT)


def test_the_gang_scheduler_config_is_the_vendors_minus_drf_and_binpack():
    vendor = (ROOT / policies.VENDOR["volcano"].path).read_text()
    [cm] = [d for d in yaml.safe_load_all(vendor) if d and d.get("kind") == "ConfigMap"
            and d["metadata"]["name"] == "volcano-scheduler-configmap"]
    [ours] = manifest_docs("cluster/policies/gang/scheduler-configmap.yaml")
    assert ours["metadata"] == {"name": "volcano-scheduler-configmap", "namespace": "volcano-system"}
    v = yaml.safe_load(cm["data"]["volcano-scheduler.conf"])
    o = yaml.safe_load(ours["data"]["volcano-scheduler.conf"])
    assert o["actions"] == v["actions"]
    for vt, ot in zip(v["tiers"], o["tiers"], strict=True):
        assert ot["plugins"] == [p for p in vt["plugins"] if p["name"] not in ("drf", "binpack")]
    assert "--schedule-period=1s" in vendor, "the vendor's period, which install replaces"
    assert policies.VOLCANO_SCHEDULE_PERIOD == "--schedule-period=100ms"
    args = ["--logtostderr", "--schedule-period=1s", "-v=3"]
    assert policies.replace_arg(args, "--schedule-period=", "--schedule-period=100ms") == \
        ["--logtostderr", "--schedule-period=100ms", "-v=3"]
    with pytest.raises(policies.PolicyError):
        policies.replace_arg(["-v=3"], "--schedule-period=", "--schedule-period=100ms")


def test_the_second_scheduler_scores_on_gpus_alone_with_the_clusters_own_image():
    docs = manifest_docs("cluster/policies/pack-spread/gcs-scheduler.yaml")
    [cm] = [d for d in docs if d["kind"] == "ConfigMap"]
    cfg = yaml.safe_load(cm["data"]["config.yaml"])
    assert cfg["apiVersion"] == "kubescheduler.config.k8s.io/v1" and cfg["leaderElection"]["leaderElect"] is False
    profiles = {p["schedulerName"]: p for p in cfg["profiles"]}
    assert set(profiles) == {"gcs-pack", "gcs-spread"}
    for name, strategy in (("gcs-pack", "MostAllocated"), ("gcs-spread", "LeastAllocated")):
        p = profiles[name]
        assert p["plugins"]["score"] == {"disabled": [{"name": "*"}], "enabled": [{"name": "NodeResourcesFit", "weight": 1}]}
        [pc] = p["pluginConfig"]
        assert pc["name"] == "NodeResourcesFit"
        assert pc["args"]["scoringStrategy"] == {"type": strategy, "resources": [{"name": "nvidia.com/gpu", "weight": 1}]}
    [dep] = [d for d in docs if d["kind"] == "Deployment"]
    [c] = dep["spec"]["template"]["spec"]["containers"]
    assert c["image"] == f"registry.k8s.io/kube-scheduler:{policies.KUBE_VERSION}"
    assert policies.KUBE_VERSION == "v1.37.0", "the image kindest/node v1.37.0 preloads on every node"
    assert c["imagePullPolicy"] == "Never"


GOOD = {"podgroups": 0, "workloads": 0,
        "volcano_queues": [{"name": "default", "status": {"allocated": {"cpu": "0", "memory": "0"}, "state": "Open"}}],
        "cluster_queues": [{"name": f"cq-{t}", "status": {"admittedWorkloads": 0, "reservingWorkloads": 0,
                                                          "pendingWorkloads": 0,
                                                          "flavorsUsage": [{"name": "sim-gpu", "resources": [
                                                              {"name": "nvidia.com/gpu", "total": "0"}]}]}}
                           for t in policies.KUEUE_QUOTAS]}


def test_a_clean_state_passes_every_policys_reset_check():
    for p in policies.POLICY_NAMES:
        assert policies.reset_problems(p, GOOD) == [], p


@pytest.mark.parametrize(("policy", "change", "words"), [
    ("gang", {"podgroups": 1}, "PodGroup"),
    ("gang", {"podgroups": None}, "Volcano"),
    ("gang", {"volcano_queues": [{"name": "default", "status": {"running": 1, "allocated": {"cpu": "0"}}}]}, "running"),
    ("gang", {"volcano_queues": [{"name": "default", "status": {"pending": 2}}]}, "pending"),
    ("gang", {"volcano_queues": [{"name": "default", "status": {"inqueue": 1}}]}, "inqueue"),
    ("gang", {"volcano_queues": [{"name": "default", "status": {"unknown": 1}}]}, "unknown"),
    ("gang", {"volcano_queues": [{"name": "default", "status": {"allocated": {"nvidia.com/gpu": "2"}}}]}, "allocated"),
    ("quota-preempt", {"workloads": 3}, "Workload"),
    ("quota-preempt", {"workloads": None}, "Kueue"),
    ("quota-preempt", {"cluster_queues": GOOD["cluster_queues"][:2]}, "cq-research-b"),
    ("quota-preempt", {"cluster_queues": [{"name": "cq-product", "status": {"admittedWorkloads": 1}},
                                          *GOOD["cluster_queues"][1:]]}, "admittedWorkloads"),
    ("quota-preempt", {"cluster_queues": [{"name": "cq-product", "status": {"reservingWorkloads": 1}},
                                          *GOOD["cluster_queues"][1:]]}, "reservingWorkloads"),
    ("quota-preempt", {"cluster_queues": [{"name": "cq-product", "status": {"pendingWorkloads": 1}},
                                          *GOOD["cluster_queues"][1:]]}, "pendingWorkloads"),
    ("quota-preempt", {"cluster_queues": [{"name": "cq-product", "status": {"flavorsUsage": [
        {"name": "sim-gpu", "resources": [{"name": "nvidia.com/gpu", "total": "2"}]}]}},
        *GOOD["cluster_queues"][1:]]}, "usage"),
])
def test_each_leftover_state_is_refused(policy, change, words):
    problems = policies.reset_problems(policy, {**GOOD, **change})
    assert problems and any(words in p for p in problems), problems


def test_restarts_name_the_policy_controllers():
    assert policies.get("gang").restart == (("volcano-system", "volcano-scheduler"),
                                            ("volcano-system", "volcano-controllers"))
    assert policies.get("quota-preempt").restart == (("kueue-system", "kueue-controller-manager"),)
    assert policies.get("pack").restart == policies.get("spread").restart == (("kube-system", "gcs-scheduler"),)
    assert policies.get("default").restart == policies.get("timeslice").restart == ()
    assert policies.get("quota-preempt").requeues and policies.get("quota-preempt").workloads
    assert not any(policies.get(p).requeues for p in ("default", "gang", "pack", "spread", "timeslice"))


def test_install_commands_check_the_pin_apply_the_vendor_then_the_policy(monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)

        class R:
            returncode = 0
            stdout = json.dumps({"spec": {"template": {"spec": {"containers": [
                {"args": ["--logtostderr", "--schedule-period=1s", "-v=3"]}]}}}})
        return R()

    policies.install("gang", "gcs", run=run, pull=False)
    flat = [" ".join(c) for c in calls]
    assert all(c[:3] == ["kubectl", "--context", "kind-gcs"] for c in calls if c[0] == "kubectl")
    apply_vendor = next(i for i, c in enumerate(flat) if "volcano-development-v1.16.1.yaml" in c)
    apply_cfg = next(i for i, c in enumerate(flat) if "gang/scheduler-configmap.yaml" in c)
    patch = next(i for i, c in enumerate(flat) if "patch deployment volcano-scheduler" in c and "100ms" in c)
    assert apply_vendor < apply_cfg < patch
    assert "--server-side" in calls[apply_vendor]
    assert any("IfNotPresent" in c and "volcano-admission" in c for c in flat)
    calls.clear()
    policies.install("timeslice", "gcs", run=run, pull=False)
    [patch] = [c for c in calls if "patch" in c]
    body = json.loads(patch[patch.index("-p") + 1])
    assert body == [{"op": "add", "path": "/status/capacity/nvidia.com~1gpu", "value": "0"},
                    {"op": "add", "path": "/status/capacity/nvidia.com~1gpu.shared", "value": "8"}]
    assert "gcs-worker2" in patch and "--subresource=status" in patch
    calls.clear()
    policies.install("default", "gcs", run=run, pull=False)
    assert calls == []


def test_the_client_reads_policy_state_and_advertised_resources():
    from gcs import kube
    lists = {"podgroups": {"items": [{}, {}]}, "workloads": None,
             "volcano_queues": {"items": [{"metadata": {"name": "default"}, "status": {"running": 1}}]},
             "cluster_queues": None}
    assert kube.state_from_lists(lists) == {"podgroups": 2, "workloads": None,
                                            "volcano_queues": [{"name": "default", "status": {"running": 1}}],
                                            "cluster_queues": None}
    nodes = {"items": [
        {"metadata": {"name": "gcs-control-plane"}, "status": {"capacity": {"cpu": "4"}}},
        {"metadata": {"name": "gcs-worker2"}, "status": {"capacity": {"nvidia.com/gpu": "0",
                                                                      "nvidia.com/gpu.shared": "8"}}},
        {"metadata": {"name": "gcs-worker3"}, "status": {"capacity": {"nvidia.com/gpu": "8"}}}]}
    assert policies.resources_from_nodes(nodes) == {"gcs-worker2": {"nvidia.com/gpu": 0, "nvidia.com/gpu.shared": 8},
                                                    "gcs-worker3": {"nvidia.com/gpu": 8}}
    pods = {"items": [
        {"spec": {"nodeName": "gcs-worker2", "containers": [{"resources": {"limits": {"nvidia.com/gpu.shared": "1"}}}]},
         "status": {"phase": "Running"}},
        {"spec": {"nodeName": "gcs-worker3", "containers": [{"resources": {"limits": {"nvidia.com/gpu": "2"}}}]},
         "status": {"phase": "Succeeded"}}]}
    assert kube.allocated_from_pods(pods) == 1, "a held slice counts; a finished pod does not"
    assert kube.OBJECT_PATHS[("scheduling.volcano.sh/v1beta1", "PodGroup")].format(ns="n") == \
        "/apis/scheduling.volcano.sh/v1beta1/namespaces/n/podgroups"


def test_quota_install_waits_for_the_kueue_webhook_and_retries_nothing_else():
    """Smoke finding: the Kueue deployment reported ready while its webhook still refused connections, and the
    queue apply failed. Install now dry-runs the queues until the webhook answers (bounded), then applies once."""
    import subprocess as sp
    calls, refusals = [], {"left": 2}

    def run(cmd, **kw):
        calls.append(cmd)
        if "--dry-run=server" in cmd and refusals["left"]:
            refusals["left"] -= 1
            raise sp.CalledProcessError(1, cmd, stderr='failed calling webhook "mclusterqueue.kb.io": connect: '
                                                       'connection refused')
        return sp.CompletedProcess(cmd, 0, stdout="", stderr="")

    policies.install("quota-preempt", "gcs", run=run, pull=False, sleep=lambda s: None)
    queues = [c for c in calls if c[-1].endswith("quota-preempt/queues.yaml")]
    assert ["--dry-run=server" in c for c in queues] == [True, True, True, False], "3 dry-runs, then one apply"

    def run_bad(cmd, **kw):
        if "--dry-run=server" in cmd:
            raise sp.CalledProcessError(1, cmd, stderr="admission webhook denied the request: spec.cohortName")
        return sp.CompletedProcess(cmd, 0, stdout="", stderr="")

    with pytest.raises(sp.CalledProcessError):
        policies.install("quota-preempt", "gcs", run=run_bad, pull=False, sleep=lambda s: None)

    def run_never(cmd, **kw):
        if "--dry-run=server" in cmd:
            raise sp.CalledProcessError(1, cmd, stderr="dial tcp 10.96.70.211:443: connect: connection refused")
        return sp.CompletedProcess(cmd, 0, stdout="", stderr="")

    with pytest.raises(policies.PolicyError, match="webhook"):
        policies.install("quota-preempt", "gcs", run=run_never, pull=False, sleep=lambda s: None)


def test_quota_shares_round_by_largest_remainder():
    """Mutation follow-up (L-2): exact shares 5.5 / 5.5 / 5.0 of 16. Plain rounding gives 6 + 6 + 5 = 17 GPUs;
    largest remainder keeps the total at 16 (the tie goes to the first team by name)."""
    from types import SimpleNamespace as NS
    jobs = [NS(team="a", gpus_req=1, duration_s=5.5), NS(team="b", gpus_req=1, duration_s=5.5),
            NS(team="c", gpus_req=1, duration_s=5.0)]
    assert policies.quota_shares(NS(jobs=jobs), 16) == {"a": 6, "b": 5, "c": 5}


def test_policy_live_tests_live_outside_the_default_suite():
    """D-3: the SMOKE live test has its own folder and Make target, so `make test-integration` is unchanged."""
    it = ROOT / "tests_integration_policies"
    assert sorted(p.name for p in it.glob("test_*.py")) == ["test_n31_policies_live.py"]
    assert not any(p.name == "conftest.py" for p in it.rglob("*"))
    text = (it / "test_n31_policies_live.py").read_text()
    assert not re.search(r"pytest\.(skip|importorskip|xfail)|mark\.(skip|skipif|xfail)", text)
    assert '"smoke"' in text and "--results" in text and "tmp_path" in text, "smoke only, into a temp folder"
    make = (ROOT / "Makefile").read_text()
    assert ("test-integration-policy:\n\tGCS_CLUSTER=$(CLUSTER) GCS_POLICY=$(P) PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv "
            "run pytest -q -c pyproject.toml -o addopts= tests_integration_policies") in make
    assert "policy:\n\t$(PY) -m gcs.policies install --policy $(P) --cluster $(CLUSTER)" in make
