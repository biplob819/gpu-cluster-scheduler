"""N1.1: the simulated DCGM-style exporter. GPU assignment, metric values and the "simulated" labelling."""
import random
import re
import threading
import urllib.request

import pytest

from gcs import simgpu

LINE = re.compile(r'^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)\{(?P<labels>.*)\} (?P<value>-?[0-9.e+]+)$')
LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


def node(name, gpus, *, simulated=True, model="simulated-L4", mem=23034):
    labels = {"nvidia.com/gpu.product": model, "nvidia.com/gpu.memory": str(mem)}
    if simulated:
        labels[simgpu.SIM_LABEL] = "true"
    return {"metadata": {"name": name, "labels": labels},
            "status": {"capacity": {"cpu": "4", simgpu.GPU_RESOURCE: str(gpus)},
                       "allocatable": {"cpu": "4", simgpu.GPU_RESOURCE: str(gpus)}}}


def pod(name, gpus, node_name=None, *, created="2026-12-05T10:00:00Z", phase="Running", ns="default",
        annotations=None, init_gpus=None, request_only=False, uid=None):
    res = {simgpu.GPU_RESOURCE: str(gpus)}
    resources = {"requests": res} if request_only else {"limits": res}
    spec = {"containers": [{"name": "main", "resources": resources}]}
    if init_gpus is not None:
        spec["initContainers"] = [{"name": "init", "resources": {"limits": {simgpu.GPU_RESOURCE: str(init_gpus)}}}]
    if node_name:
        spec["nodeName"] = node_name
    return {"metadata": {"name": name, "namespace": ns, "creationTimestamp": created, "uid": uid or f"uid-{ns}-{name}",
                         "annotations": annotations or {}},
            "spec": spec, "status": {"phase": phase}}


def parse(text):
    """Parse exposition text into (name, labels, value) samples; HELP/TYPE lines are checked separately."""
    out = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = LINE.match(line)
        assert m, f"not a valid sample line: {line!r}"
        out.append((m["name"], dict(LABEL.findall(m["labels"])), float(m["value"])))
    return out


def value(samples, name, **labels):
    hits = [v for n, lab, v in samples if n == name and all(lab.get(k) == x for k, x in labels.items())]
    assert len(hits) == 1, (name, labels, hits)
    return hits[0]


def test_gpus_are_assigned_from_the_pods_bound_to_each_node():
    nodes = simgpu.sim_nodes({"items": [node("n1", 4), node("n2", 8, model="simulated-A100-SXM4-80GB", mem=81920)]})
    pods = {"items": [
        pod("b", 1, "n1", created="2026-12-05T10:00:02Z", annotations={simgpu.UTIL_ANNOTATION: "40"}),
        pod("a", 2, "n1", created="2026-12-05T10:00:01Z",
            annotations={simgpu.UTIL_ANNOTATION: "75", simgpu.MEM_ANNOTATION: "1000"}),
        pod("unbound", 4),
        pod("done", 8, "n2", phase="Succeeded"),
        pod("e", 3, "n2", created="2026-12-05T10:00:03Z"),
        pod("cpu-only", 0, "n2"),
    ]}
    claims = simgpu.pod_claims(pods)
    held = {n: [c.name if c else None for c in slots] for n, slots in simgpu.assign(nodes, claims).items()}
    assert held == {"n1": ["a", "a", "b", None], "n2": ["e", "e", "e"] + [None] * 5}

    s = parse(simgpu.render(simgpu.samples(nodes, claims)))
    util, used, free = (f"gcs_simulated_dcgm_fi_dev_{m}" for m in ("gpu_util", "fb_used", "fb_free"))
    assert value(s, util, Hostname="n1", gpu="0") == 75 and value(s, util, Hostname="n1", gpu="1") == 75
    assert value(s, util, Hostname="n1", gpu="2") == 40 and value(s, util, Hostname="n1", gpu="3") == 0
    assert value(s, used, Hostname="n1", gpu="0") == 1000 and value(s, free, Hostname="n1", gpu="0") == 23034 - 1000
    assert value(s, used, Hostname="n1", gpu="2") == 23034 // 2  # default: half the GPU's memory
    assert value(s, used, Hostname="n1", gpu="3") == 0 and value(s, free, Hostname="n1", gpu="3") == 23034
    assert value(s, util, Hostname="n2", gpu="2") == simgpu.DEFAULT_UTIL
    assert all(value(s, util, Hostname="n2", gpu=str(i)) == 0 for i in range(3, 8))
    assert value(s, "gcs_simulated_gpu_allocated", Hostname="n1", gpu="2") == 1
    assert value(s, "gcs_simulated_gpu_allocated", Hostname="n2", gpu="7") == 0
    assert {lab["pod"] for n, lab, v in s if n == util and lab["Hostname"] == "n1"} == {"a", "b", ""}
    assert len([1 for n, _, _ in s if n == util]) == 12  # one series per simulated GPU

    # GPUs stick to their pod across scrapes: deleting an older pod never moves a running one
    alloc = simgpu.Allocator()
    alloc.assign(nodes, claims)
    rest = [c for c in claims if c.name != "a"]
    assert names(alloc.assign(nodes, rest))["n1"] == [None, None, "b", None]
    # and a late-binding older pod takes free GPUs instead of displacing younger ones
    late = simgpu.pod_claims({"items": [pod("old", 2, "n1", created="2026-12-05T09:00:00Z")]})
    assert names(alloc.assign(nodes, rest + late))["n1"] == ["old", "old", "b", None]


def names(slots):
    return {n: [c.name if c else None for c in v] for n, v in slots.items()}


def test_deleting_an_older_pod_does_not_move_a_running_pod():
    nodes = simgpu.sim_nodes({"items": [node("n1", 4)]})
    a = pod("a", 2, "n1", created="2026-12-05T10:00:01Z")
    b = pod("b", 1, "n1", created="2026-12-05T10:00:02Z")
    alloc = simgpu.Allocator()
    assert names(alloc.assign(nodes, simgpu.pod_claims({"items": [a, b]})))["n1"] == ["a", "a", "b", None]
    assert names(alloc.assign(nodes, simgpu.pod_claims({"items": [b]})))["n1"] == [None, None, "b", None]
    c = pod("c", 3, "n1", created="2026-12-05T10:00:03Z")
    assert names(alloc.assign(nodes, simgpu.pod_claims({"items": [b, c]})))["n1"] == ["c", "c", "b", "c"]
    b["status"]["phase"] = "Succeeded"  # finished pods release their GPUs
    assert names(alloc.assign(nodes, simgpu.pod_claims({"items": [b, c]})))["n1"] == ["c", "c", None, "c"]
    assert alloc.held_uids() == {"uid-default-c"}


def test_an_older_pod_binding_late_does_not_displace_younger_pods():
    nodes = simgpu.sim_nodes({"items": [node("n1", 4)]})
    young = pod("young", 2, "n1", created="2026-12-05T10:00:05Z")
    old_unbound = pod("old", 2, None, created="2026-12-05T10:00:01Z")
    alloc = simgpu.Allocator()
    assert names(alloc.assign(nodes, simgpu.pod_claims({"items": [young, old_unbound]})))["n1"] == \
        ["young", "young", None, None]
    old_bound = pod("old", 2, "n1", created="2026-12-05T10:00:01Z")
    assert names(alloc.assign(nodes, simgpu.pod_claims({"items": [young, old_bound]})))["n1"] == \
        ["young", "young", "old", "old"]


def test_a_recreated_pod_with_the_same_name_is_a_new_claim():
    nodes = simgpu.sim_nodes({"items": [node("n1", 4)]})
    alloc = simgpu.Allocator()
    first = [pod("x", 1, "n1", uid="u1", created="2026-12-05T10:00:01Z"),
             pod("y", 1, "n1", uid="u2", created="2026-12-05T10:00:02Z")]
    assert names(alloc.assign(nodes, simgpu.pod_claims({"items": first})))["n1"] == ["x", "y", None, None]
    again = [pod("x", 2, "n1", uid="u3", created="2026-12-05T10:00:09Z"), first[1]]
    assert names(alloc.assign(nodes, simgpu.pod_claims({"items": again})))["n1"] == ["x", "y", "x", None]


def test_the_server_keeps_assignments_between_scrapes():
    api = FakeApi({"items": [node("n1", 4)]}, {"items": [pod("a", 2, "n1", created="2026-12-05T10:00:01Z"),
                                                       pod("b", 2, "n1", created="2026-12-05T10:00:02Z")]})
    httpd = simgpu.make_server(api, "127.0.0.1", 0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/metrics"
    try:
        def gpus_of(p):
            with urllib.request.urlopen(url, timeout=5) as r:
                s = parse(r.read().decode())
            return sorted(lab["gpu"] for n, lab, _ in s if n == "gcs_simulated_dcgm_fi_dev_gpu_util" and lab["pod"] == p)
        assert gpus_of("b") == ["2", "3"]
        api.data["/api/v1/pods"]["items"].pop(0)  # the older pod is deleted
        assert gpus_of("b") == ["2", "3"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_finished_and_unbound_pods_hold_no_gpus():
    nodes = simgpu.sim_nodes({"items": [node("n1", 4)]})
    pods = {"items": [pod("f", 4, "n1", phase="Failed"), pod("s", 4, "n1", phase="Succeeded"), pod("u", 4)]}
    assert simgpu.assign(nodes, simgpu.pod_claims(pods)) == {"n1": [None] * 4}
    pending_bound = {"items": [pod("p", 2, "n1", phase="Pending")]}  # bound, image still pulling: GPUs are held
    assert [c and c.name for c in simgpu.assign(nodes, simgpu.pod_claims(pending_bound))["n1"]] == ["p", "p", None, None]


def test_a_pod_that_does_not_fit_gets_no_partial_gpus():
    nodes = simgpu.sim_nodes({"items": [node("n1", 4)]})
    pods = {"items": [pod("a", 3, "n1", created="2026-12-05T10:00:01Z"), pod("b", 2, "n1", created="2026-12-05T10:00:02Z")]}
    assert [c and c.name for c in simgpu.assign(nodes, simgpu.pod_claims(pods))["n1"]] == ["a", "a", "a", None]


def test_assignment_order_is_deterministic():
    nodes = simgpu.sim_nodes({"items": [node("n1", 8)]})
    items = [pod(f"p{i}", 1 + i % 2, "n1", created=f"2026-12-05T10:00:0{i % 3}Z", ns=f"ns{i % 2}") for i in range(5)]
    first = simgpu.render(simgpu.samples(nodes, simgpu.pod_claims({"items": items})))
    for seed in range(5):
        random.Random(seed).shuffle(items)
        assert simgpu.render(simgpu.samples(nodes, simgpu.pod_claims({"items": items}))) == first


def test_pod_gpu_count_reads_limits_requests_and_init_containers():
    assert simgpu.pod_gpus(pod("x", 3)) == 3
    assert simgpu.pod_gpus(pod("x", 2, request_only=True)) == 2
    assert simgpu.pod_gpus(pod("x", 1, init_gpus=4)) == 4  # effective request is max(sum of containers, any init)
    assert simgpu.pod_gpus(pod("x", 4, init_gpus=1)) == 4
    two = pod("x", 1)
    two["spec"]["containers"].append({"name": "side", "resources": {"limits": {simgpu.GPU_RESOURCE: "2"}}})
    assert simgpu.pod_gpus(two) == 3
    assert simgpu.pod_gpus({"spec": {"containers": [{"name": "c"}]}}) == 0


def _init(gpus, sidecar=False):
    c = {"name": f"i{gpus}", "resources": {"limits": {simgpu.GPU_RESOURCE: str(gpus)}}}
    if sidecar:
        c["restartPolicy"] = "Always"
    return c


@pytest.mark.parametrize(("inits", "main", "want"), [
    ([_init(1, sidecar=True)], 2, 3),                    # a sidecar runs alongside the main containers
    ([_init(1, sidecar=True), _init(4)], 2, 5),          # a regular init after a sidecar runs next to it
    ([_init(4), _init(1, sidecar=True)], 2, 4),          # a regular init before the sidecar runs alone
    ([_init(2, sidecar=True), _init(1, sidecar=True)], 1, 4),
    ([_init(3)], 1, 3),
])
def test_sidecar_init_containers_count_like_the_scheduler(inits, main, want):
    p = pod("x", main)
    p["spec"]["initContainers"] = inits
    assert simgpu.pod_gpus(p) == want


def test_annotations_are_clamped_and_defaulted():
    nodes = simgpu.sim_nodes({"items": [node("n1", 3, mem=1000)]})
    pods = {"items": [
        pod("hi", 1, "n1", created="2026-12-05T10:00:01Z",
            annotations={simgpu.UTIL_ANNOTATION: "250", simgpu.MEM_ANNOTATION: "99999"}),
        pod("lo", 1, "n1", created="2026-12-05T10:00:02Z",
            annotations={simgpu.UTIL_ANNOTATION: "-5", simgpu.MEM_ANNOTATION: "-1"}),
        pod("junk", 1, "n1", created="2026-12-05T10:00:03Z",
            annotations={simgpu.UTIL_ANNOTATION: "busy", simgpu.MEM_ANNOTATION: "lots"}),
    ]}
    s = parse(simgpu.render(simgpu.samples(nodes, simgpu.pod_claims(pods))))
    util, used = "gcs_simulated_dcgm_fi_dev_gpu_util", "gcs_simulated_dcgm_fi_dev_fb_used"
    assert [value(s, util, gpu=str(i)) for i in range(3)] == [100, 0, simgpu.DEFAULT_UTIL]
    assert [value(s, used, gpu=str(i)) for i in range(3)] == [1000, 0, 500]


def test_every_simulated_output_says_simulated():
    """Safety: no metric could be mistaken for a measured one, and a real GPU node is never reported as simulated."""
    real = node("real-gpu-node", 2, simulated=False, model="NVIDIA-L4")
    nodes = simgpu.sim_nodes({"items": [node("n1", 2), real]})
    assert [n.name for n in nodes] == ["n1"]
    text = simgpu.render(simgpu.samples(nodes, simgpu.pod_claims({"items": [pod("a", 1, "n1"), pod("r", 2, "real-gpu-node")]})))
    text += simgpu.render([simgpu.scrape_ok_sample(True)])
    samples = parse(text)
    assert samples
    for name, labels, _ in samples:
        assert name.startswith("gcs_simulated_"), name
        assert labels.get("simulated") == "true", (name, labels)
        assert labels.get("Hostname", "n1") == "n1", "a node not labelled simulated leaked into the metrics"
        assert labels.get("modelName", "simulated").startswith("simulated"), labels
    names = {n for n, _, _ in samples}
    helps = [ln for ln in text.splitlines() if ln.startswith("# HELP ")]
    assert {h.split()[2] for h in helps} == names
    assert all("SIMULATED" in h for h in helps), helps


def test_render_escapes_label_values():
    s = simgpu.Sample("gcs_simulated_x", {"simulated": "true", "pod": 'a"b\\c\nd'}, 1)
    line = next(ln for ln in simgpu.render([s]).splitlines() if not ln.startswith("#"))
    assert line == 'gcs_simulated_x{simulated="true",pod="a\\"b\\\\c\\nd"} 1'


class FakeApi:
    def __init__(self, nodes, pods, fail=False):
        self.data = {"/api/v1/nodes": nodes, "/api/v1/pods": pods}
        self.fail = fail

    def get(self, path):
        if self.fail:
            raise OSError("api down")
        return self.data[path]


def test_collect_reports_a_failed_scrape_instead_of_stale_numbers():
    bad = parse(simgpu.collect(FakeApi({}, {}, fail=True)))
    assert bad == [("gcs_simulated_exporter_scrape_ok", {"simulated": "true"}, 0.0)]
    good = parse(simgpu.collect(FakeApi({"items": [node("n1", 1)]}, {"items": []})))
    assert ("gcs_simulated_exporter_scrape_ok", {"simulated": "true"}, 1.0) in good
    assert value(good, "gcs_simulated_dcgm_fi_dev_gpu_util", Hostname="n1", gpu="0") == 0


@pytest.fixture
def server():
    api = FakeApi({"items": [node("n1", 2)]}, {"items": [pod("a", 1, "n1", annotations={simgpu.UTIL_ANNOTATION: "66"})]})
    httpd = simgpu.make_server(api, "127.0.0.1", 0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_http_server_serves_metrics_and_health(server):
    with urllib.request.urlopen(f"{server}/metrics", timeout=5) as r:
        assert r.status == 200 and r.headers["Content-Type"].startswith("text/plain; version=0.0.4")
        s = parse(r.read().decode())
    assert value(s, "gcs_simulated_dcgm_fi_dev_gpu_util", Hostname="n1", gpu="0") == 66
    with urllib.request.urlopen(f"{server}/healthz", timeout=5) as r:
        assert r.status == 200
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{server}/nope", timeout=5)
    assert e.value.code == 404
