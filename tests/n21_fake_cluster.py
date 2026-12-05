"""A stand-in for gcs.kube.KubeCluster on a fake clock (test helper, not a test module).

It keeps Jobs and pods in memory and runs a tiny first-fit scheduler: pods bind in creation order to the first
node (by name) with enough free GPUs, start 0.1 s later (plus `jitter` seconds per member index, so the pods of
one gang start and end at different times), run the `sleep` from their command and end 0.2 s after it. Every state change is delivered as a Kubernetes-style watch event stamped with the fake time, the way the
real client stamps events on receipt.
"""
from __future__ import annotations

import copy
import itertools

UNSCHEDULABLE = "0/{n} nodes are available: {n} Insufficient nvidia.com/gpu."


def pod_gpus(pod: dict) -> int:
    return sum(int(c["resources"]["limits"].get("nvidia.com/gpu", 0)) for c in pod["spec"]["containers"])


class FakeCluster:
    def __init__(self, capacities: dict[str, int], start: float = 1000.0, pod_create_delay: float = 0.01,
                 jitter: float = 1.0):
        self.capacities = dict(capacities)
        self.jitter = jitter
        self.index: dict[str, int] = {}
        self.t = start
        self.delay = pod_create_delay
        self.namespaces: dict[str, dict] = {}
        self.jobs: list[tuple[float, str, dict]] = []      # (fake time, namespace, body) per create call
        self.pods: dict[str, dict] = {}
        self.queue: list[dict] = []                         # unbound pods in creation order
        self.reported: set[str] = set()
        self.actions: list[tuple[float, str, dict]] = []    # (when, what, pod)
        self.uid = itertools.count(1)
        self.watching: tuple[str, str] | None = None
        self.deleted: list[str] = []

    # --- the API the replayer uses (same names as gcs.kube.KubeCluster) ---
    def now(self) -> float:
        return self.t

    def create_namespace(self, name: str, labels: dict[str, str]) -> None:
        assert name not in self.namespaces
        self.namespaces[name] = labels

    def delete_namespace(self, name: str) -> None:
        self.deleted.append(name)
        self.namespaces.pop(name, None)

    def allocated_gpus(self) -> int:
        return sum(self.capacities.values()) - sum(self._free().values())

    def start_watch(self, namespace: str, selector: str) -> None:
        self.watching = (namespace, selector)

    def stop_watch(self) -> None:
        self.watching = None

    def create_job(self, namespace: str, body: dict) -> None:
        assert namespace in self.namespaces, "namespace must exist before jobs are created"
        assert self.watching, "the watch must start before the first job"
        self.jobs.append((self.t, namespace, copy.deepcopy(body)))
        spec = body["spec"]
        for i in range(spec["parallelism"]):
            tmpl = copy.deepcopy(spec["template"])
            pod = {"metadata": {"name": f"{body['metadata']['name']}-{i}", "namespace": namespace,
                                "uid": f"uid-{next(self.uid)}", "labels": tmpl["metadata"]["labels"]},
                   "spec": tmpl["spec"], "status": {"phase": "Pending"}}
            self.index[pod["metadata"]["uid"]] = i
            self.actions.append((self.t + self.delay, "create", pod))

    def poll(self, until: float) -> list[tuple[float, dict]]:
        out: list[tuple[float, dict]] = []
        while True:
            out += self._schedule()
            due = [a for a in self.actions if a[0] <= until]
            if not due:
                break
            nxt = min(due, key=lambda a: a[0])
            self.actions.remove(nxt)
            self.t = max(self.t, nxt[0])
            out += self._apply(nxt[1], nxt[2])
        self.t = max(self.t, until)
        return out

    # --- internals ---
    def _event(self, typ: str, pod: dict) -> tuple[float, dict]:
        return (self.t, {"type": typ, "object": copy.deepcopy(pod)})

    def _free(self) -> dict[str, int]:
        free = dict(self.capacities)
        for p in self.pods.values():
            n = p["spec"].get("nodeName")
            if n and p["status"]["phase"] in ("Pending", "Running"):
                free[n] -= pod_gpus(p)
        return free

    def _apply(self, what: str, pod: dict) -> list:
        if what == "create":
            self.pods[pod["metadata"]["uid"]] = pod
            self.queue.append(pod)
            return [self._event("ADDED", pod)]
        if what == "start":
            pod["status"] = {"phase": "Running", "conditions": [{"type": "PodScheduled", "status": "True"}],
                             "containerStatuses": [{"name": "job", "state": {"running": {}}}]}
            secs = float(pod["spec"]["containers"][0]["command"][-1])
            self.actions.append((self.t + secs + 0.2, "end", pod))
            return [self._event("MODIFIED", pod)]
        if what == "end":
            pod["status"] = {"phase": "Succeeded", "conditions": [{"type": "PodScheduled", "status": "True"}],
                             "containerStatuses": [{"name": "job", "state": {"terminated": {"exitCode": 0}}}]}
            return [self._event("MODIFIED", pod)]
        raise AssertionError(what)

    def _schedule(self) -> list:
        out = []
        free = self._free()
        waiting = []
        for pod in self.queue:
            need = pod_gpus(pod)
            node = next((n for n in sorted(free) if free[n] >= need), None)
            if node is None:
                waiting.append(pod)
                if pod["metadata"]["uid"] not in self.reported:
                    self.reported.add(pod["metadata"]["uid"])
                    pod["status"] = {"phase": "Pending", "conditions": [
                        {"type": "PodScheduled", "status": "False", "reason": "Unschedulable",
                         "message": UNSCHEDULABLE.format(n=len(free))}]}
                    out.append(self._event("MODIFIED", pod))
                continue
            free[node] -= need
            pod["spec"]["nodeName"] = node
            pod["status"] = {"phase": "Pending", "conditions": [{"type": "PodScheduled", "status": "True"}]}
            out.append(self._event("MODIFIED", pod))
            self.actions.append((self.t + 0.1 + self.jitter * self.index[pod["metadata"]["uid"]], "start", pod))
        self.queue = waiting
        return out
