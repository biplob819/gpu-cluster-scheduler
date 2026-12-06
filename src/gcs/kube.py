"""A small Kubernetes client for the replayer: `kubectl --context kind-<cluster> proxy` plus plain HTTP.

The proxy is pinned to the kind cluster's context (like every kubectl call in this repo), listens on 127.0.0.1
only, and lets the replayer create Jobs in milliseconds and watch pods as newline-delimited JSON. Watch events are
stamped with `time.monotonic()` the moment they are read, because API timestamps have one-second resolution, which
time compression would multiply by the speedup.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Self

from gcs.cluster import DEFAULT_CLUSTER, kubectl
from gcs.simgpu import FINISHED, sim_nodes


def proxy_command(cluster: str = DEFAULT_CLUSTER) -> list[str]:
    return kubectl("proxy", "--port=0", cluster=cluster)


def parse_proxy_port(line: str) -> int:
    """`Starting to serve on 127.0.0.1:50591` -> 50591."""
    if "127.0.0.1:" not in line:
        raise RuntimeError(f"kubectl proxy did not start: {line.strip()!r}")
    return int(line.strip().rsplit(":", 1)[1])


def capacities_from_nodes(node_list: dict) -> dict[str, int]:
    """Simulated GPUs per node, read back from what the nodes advertise."""
    return {n.name: n.gpus for n in sim_nodes(node_list) if n.gpus > 0}


def allocated_from_pods(pod_list: dict) -> int:
    """GPUs (or time-sliced replicas, N3.1) held by bound pods that have not finished (what the scheduler counts
    as used)."""
    from gcs.collect import pod_units

    return sum(pod_units(p) for p in pod_list.get("items", [])
               if p.get("spec", {}).get("nodeName") and p.get("status", {}).get("phase") not in FINISHED)


# API paths of the objects the N3.1 policies create (D-20).
OBJECT_PATHS = {
    ("scheduling.volcano.sh/v1beta1", "PodGroup"): "/apis/scheduling.volcano.sh/v1beta1/namespaces/{ns}/podgroups",
    ("kueue.x-k8s.io/v1beta2", "LocalQueue"): "/apis/kueue.x-k8s.io/v1beta2/namespaces/{ns}/localqueues",
}
STATE_PATHS = {
    "podgroups": "/apis/scheduling.volcano.sh/v1beta1/podgroups",
    "workloads": "/apis/kueue.x-k8s.io/v1beta2/workloads",
    "volcano_queues": "/apis/scheduling.volcano.sh/v1beta1/queues",
    "cluster_queues": "/apis/kueue.x-k8s.io/v1beta2/clusterqueues",
}
WORKLOADS_PATH = "/apis/kueue.x-k8s.io/v1beta2/namespaces/{ns}/workloads"


def state_from_lists(lists: dict[str, dict | None]) -> dict:
    """policy_state() from the raw list responses (None = the API is not installed)."""
    def items(k):
        return None if lists.get(k) is None else lists[k].get("items", [])

    out: dict = {}
    for k in ("podgroups", "workloads"):
        out[k] = None if items(k) is None else len(items(k))
    for k in ("volcano_queues", "cluster_queues"):
        out[k] = None if items(k) is None else [{"name": i["metadata"]["name"], "status": i.get("status") or {}}
                                                  for i in items(k)]
    return out


class KubeCluster:
    """The replayer's view of a kind cluster. Use as a context manager so the proxy always stops."""

    def __init__(self, cluster: str = DEFAULT_CLUSTER):
        self.cluster = cluster
        self._proc: subprocess.Popen | None = None
        self.base = ""
        self._q: queue.Queue | None = None
        self._stop: threading.Event | None = None

    def __enter__(self) -> Self:
        self._proc = subprocess.Popen(proxy_command(self.cluster), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True)
        self.base = f"http://127.0.0.1:{parse_proxy_port(self._proc.stdout.readline())}"
        return self

    def __exit__(self, *exc) -> None:
        self.stop_watch()
        if self._proc:
            self._proc.terminate()
            self._proc.wait(timeout=10)

    # --- plain requests ---
    def _req(self, method: str, path: str, body: dict | None = None, timeout: float = 30) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def now(self) -> float:
        return time.monotonic()

    def create_namespace(self, name: str, labels: dict[str, str]) -> None:
        self._req("POST", "/api/v1/namespaces",
                  {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name, "labels": labels}})

    def delete_namespace(self, name: str, timeout: float = 300) -> None:
        """Delete and wait until it is gone, so the next repeat starts on an empty cluster."""
        try:
            self._req("DELETE", f"/api/v1/namespaces/{name}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                self._req("GET", f"/api/v1/namespaces/{name}")
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return
                raise
            time.sleep(1)
        raise TimeoutError(f"namespace {name} still exists after {timeout}s")

    def create_job(self, namespace: str, body: dict) -> None:
        self._req("POST", f"/apis/batch/v1/namespaces/{namespace}/jobs", body)

    def create_object(self, namespace: str, body: dict) -> None:
        """A policy object (PodGroup, LocalQueue) in the run's namespace."""
        path = OBJECT_PATHS[(body["apiVersion"], body["kind"])].format(ns=namespace)
        self._req("POST", path, body)

    def node_resources(self) -> dict[str, dict[str, int]]:
        from gcs.policies import resources_from_nodes

        return resources_from_nodes(self._req("GET", "/api/v1/nodes"))

    def policy_state(self) -> dict:
        lists: dict[str, dict | None] = {}
        for k, path in STATE_PATHS.items():
            try:
                lists[k] = self._req("GET", path)
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
                lists[k] = None
        return state_from_lists(lists)

    def restart(self, policy) -> None:
        """Restart the policy's controllers and wait for them, so no in-memory state survives a repeat (D-20).
        For Kueue, a server-side dry-run Job must then pass its webhook before the repeat starts."""
        for ns, dep in policy.restart:
            subprocess.run(kubectl("-n", ns, "rollout", "restart", f"deployment/{dep}", cluster=self.cluster),
                           check=True, capture_output=True, text=True)
        for ns, dep in policy.restart:
            subprocess.run(kubectl("-n", ns, "rollout", "status", f"deployment/{dep}", "--timeout=300s",
                                   cluster=self.cluster), check=True, capture_output=True, text=True)
        if policy.workloads:
            self._wait_webhook()

    def _wait_webhook(self, timeout: float = 120) -> None:
        body = {"apiVersion": "batch/v1", "kind": "Job",
                "metadata": {"name": "gcs-webhook-probe", "namespace": "default",
                             "labels": {"kueue.x-k8s.io/queue-name": "lq-probe"}},
                "spec": {"suspend": True, "template": {"spec": {"restartPolicy": "Never", "containers": [
                    {"name": "c", "image": "busybox:1.37.0", "command": ["true"]}]}}}}
        end = time.monotonic() + timeout
        while True:
            try:
                self._req("POST", "/apis/batch/v1/namespaces/default/jobs?dryRun=All", body)
                return
            except (urllib.error.URLError, OSError) as exc:
                if time.monotonic() > end:
                    raise TimeoutError(f"Kueue webhook not answering after {timeout}s: {exc}") from exc
                time.sleep(1)

    def node_capacities(self) -> dict[str, int]:
        return capacities_from_nodes(self._req("GET", "/api/v1/nodes"))

    def allocated_gpus(self) -> int:
        return allocated_from_pods(self._req("GET", "/api/v1/pods"))

    def kubelet_version(self) -> str:
        items = self._req("GET", "/api/v1/nodes")["items"]
        return max(n["status"]["nodeInfo"]["kubeletVersion"] for n in items)

    # --- watch ---
    def start_watch(self, namespace: str, selector: str, workloads: bool = False) -> None:
        """Watch the run's pods; with `workloads`, also the namespace's Kueue Workloads (no selector: the namespace
        holds one run). Both streams go to one queue, each event stamped on receipt."""
        self.stop_watch()
        q: queue.Queue = queue.Queue()
        stop = threading.Event()
        self._q, self._stop = q, stop
        path = f"/api/v1/namespaces/{namespace}/pods"
        threading.Thread(target=self._watch, args=(path, selector, q, stop), daemon=True).start()
        if workloads:
            threading.Thread(target=self._watch, args=(WORKLOADS_PATH.format(ns=namespace), "", q, stop),
                             daemon=True).start()

    def _watch(self, path: str, selector: str, q: queue.Queue, stop: threading.Event) -> None:
        rv = ""
        while not stop.is_set():
            params = {"watch": "1", "allowWatchBookmarks": "true", **({"labelSelector": selector} if selector else {})}
            if rv:
                params["resourceVersion"] = rv
            try:
                with urllib.request.urlopen(f"{self.base}{path}?{urllib.parse.urlencode(params)}") as r:
                    for raw in r:
                        t = time.monotonic()
                        if stop.is_set():
                            return
                        ev = json.loads(raw)
                        rv = ev.get("object", {}).get("metadata", {}).get("resourceVersion", rv)
                        if ev.get("type") != "BOOKMARK":
                            q.put((t, ev))
            except (OSError, ValueError) as exc:  # stream cut: reconnect from the last resourceVersion
                if stop.is_set():
                    return
                q.put((time.monotonic(), {"type": "RECONNECT", "object": {"message": str(exc)}}))
                time.sleep(0.5)

    def stop_watch(self) -> None:
        if self._stop:
            self._stop.set()
        self._q = self._stop = None

    def poll(self, until: float) -> list[tuple[float, dict]]:
        """Events received before `until` (monotonic); returns as soon as at least one is there."""
        q = self._q
        if q is None:
            raise RuntimeError("poll() before start_watch()")
        out = []
        try:
            out.append(q.get(timeout=max(0.0, until - time.monotonic())))
            while True:
                out.append(q.get_nowait())
        except queue.Empty:
            pass
        return out
