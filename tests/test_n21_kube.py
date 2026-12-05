"""N2.1: the kubectl-proxy client and the Make targets that drive a replay."""
import json
import subprocess
import threading
import time
from pathlib import Path

from gcs import kube, replay

ROOT = Path(__file__).resolve().parents[1]


def test_the_proxy_is_pinned_to_the_cluster_context():
    assert kube.proxy_command("foo") == ["kubectl", "--context", "kind-foo", "proxy", "--port=0"]
    assert kube.parse_proxy_port("Starting to serve on 127.0.0.1:50591\n") == 50591


def test_capacities_and_allocated_gpus_come_from_the_api_objects():
    nodes = {"items": [
        {"metadata": {"name": "gcs-worker", "labels": {"gcs.simulated/gpu": "true"}},
         "status": {"capacity": {"nvidia.com/gpu": "4"}}},
        {"metadata": {"name": "gcs-control-plane", "labels": {}}, "status": {"capacity": {}}}]}
    assert kube.capacities_from_nodes(nodes) == {"gcs-worker": 4}

    def p(phase, node, gpus):
        return {"spec": {**({"nodeName": node} if node else {}),
                         "containers": [{"resources": {"limits": {"nvidia.com/gpu": str(gpus)}}}]},
                "status": {"phase": phase}}

    pods = {"items": [p("Running", "gcs-worker", 2), p("Pending", "gcs-worker", 1), p("Pending", None, 4),
                      p("Succeeded", "gcs-worker", 4), p("Failed", "gcs-worker", 4)]}
    assert kube.allocated_from_pods(pods) == 3, "bound, unfinished pods hold GPUs; pending and finished do not"


def test_make_replay_passes_the_cluster_name_and_image(tmp_path):
    out = subprocess.run(["make", "-n", "trace", "images", "replay", "report", "CLUSTER=foo", "SPEEDUP=45",
                          "REPEATS=2", "POLICY=default", "TRACE=synthetic-v1-seed42"], cwd=ROOT, check=True,
                         capture_output=True, text=True).stdout
    assert "-m gcs.traces generate --seed 42 --out traces/synthetic-v1-seed42" in out
    assert "kind get nodes --name foo" in out and f"crictl pull {replay.IMAGE}" in out
    assert ("-m gcs.replay run --trace traces/synthetic-v1-seed42 --policy default --speedup 45 --repeats 2 "
            "--cluster foo --results results") in out
    assert "-m gcs.collect report --results results --traces traces" in out


def test_watch_stamps_each_event_when_it_is_read_and_resumes_from_its_resource_version(monkeypatch):
    """Event times are the moment each line is read (API timestamps are 1 s, x speedup); bookmarks are not
    events; a cut stream resumes from the last resourceVersion."""
    lines = [{"type": "ADDED", "object": {"metadata": {"name": "p", "resourceVersion": "5"}}},
             {"type": "BOOKMARK", "object": {"metadata": {"resourceVersion": "6"}}},
             {"type": "MODIFIED", "object": {"metadata": {"name": "p", "resourceVersion": "7"}}}]
    stamps, urls, release = [], [], threading.Event()

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            for ev in lines:
                time.sleep(0.05)
                stamps.append(time.monotonic())
                yield (json.dumps(ev) + "\n").encode()

    def urlopen(url, *args, **kwargs):
        urls.append(url)
        if len(urls) == 1:
            return Stream()
        release.wait(5)
        raise OSError("closed")

    monkeypatch.setattr(kube.urllib.request, "urlopen", urlopen)
    api = kube.KubeCluster("x")
    api.base = "http://127.0.0.1:1"
    api.start_watch("ns", "gcs.run-id=r")
    got = []
    end = time.monotonic() + 5
    while (len(got) < 2 or len(urls) < 2) and time.monotonic() < end:
        got += api.poll(time.monotonic() + 0.1)
    api.stop_watch()
    release.set()
    assert [e["type"] for _, e in got] == ["ADDED", "MODIFIED"]
    for (t, _), read_at in zip(got, [stamps[0], stamps[2]], strict=True):
        assert 0 <= t - read_at < 0.02, f"stamped {t - read_at:.3f} s after the line was read"
    assert "/api/v1/namespaces/ns/pods?" in urls[0] and "labelSelector=gcs.run-id%3Dr" in urls[0]
    assert "resourceVersion" not in urls[0] and "resourceVersion=7" in urls[1]
