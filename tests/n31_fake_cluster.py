"""The N2.1 fake cluster plus what the N3.1 policies need (test helper, not a test module).

- `create_object` records PodGroups and LocalQueues; a pod whose Job names a group must find its PodGroup there.
- `start_watch(..., workloads=True)` also emits Kueue-style Workload events: admitted when the Job is created and
  again after an eviction.
- `evict_at = {job_id: real seconds after its creation}` evicts a running Job the way Kueue does: the Workload says
  Evicted (Preempted), the running pods are DELETED, and new pods are created and run again from the start.
- `node_resources`, `policy_state` and `restart` answer run_set's policy checks.
"""
from __future__ import annotations

import copy

from n21_fake_cluster import FakeCluster


class PolicyFakeCluster(FakeCluster):
    def __init__(self, capacities, *, evict_at=None, resources=None, state=None, **kw):
        super().__init__(capacities, **kw)
        self.objects: list[tuple[float, str, dict]] = []
        self.calls: list[str] = []
        self.evict_at = dict(evict_at or {})
        self.watch_workloads = False
        self.resources = resources
        self.state = state or {}
        self.restarts: list[str] = []
        self._wl_rv = 0

    def start_watch(self, namespace, selector, workloads=False):
        self.calls.append("start_watch")
        self.watch_workloads = workloads
        super().start_watch(namespace, selector)

    def create_object(self, namespace, body):
        assert namespace in self.namespaces, "namespace must exist before its objects"
        self.calls.append(f"create {body['kind']} {body['metadata']['name']}")
        self.objects.append((self.t, namespace, copy.deepcopy(body)))

    def create_job(self, namespace, body):
        self.calls.append(f"create Job {body['metadata']['name']}")
        group = body["spec"]["template"]["metadata"].get("annotations", {}).get("scheduling.k8s.io/group-name")
        if group is not None:
            assert any(b["kind"] == "PodGroup" and b["metadata"]["name"] == group for _, _, b in self.objects), \
                "the PodGroup must exist before the Job"
        super().create_job(namespace, body)
        name = body["metadata"]["name"]
        self.actions.append((self.t + 0.001, "admit", {"job": name}))
        if name in self.evict_at:
            self.actions.append((self.t + self.evict_at[name], "evict", {"job": name, "body": copy.deepcopy(body)}))

    def node_resources(self):
        return copy.deepcopy(self.resources)

    def policy_state(self):
        self.calls.append("policy_state")
        return copy.deepcopy(self.state)

    def restart(self, policy):
        self.calls.append("restart")
        self.restarts.append(policy)

    # --- workload events and evictions ---
    def _workload(self, job, conds):
        self._wl_rv += 1
        return (self.t, {"type": "MODIFIED", "object": {
            "kind": "Workload",
            "metadata": {"name": f"job-{job}-x", "uid": f"wl-{job}", "resourceVersion": str(self._wl_rv),
                         "ownerReferences": [{"kind": "Job", "name": job}]},
            "status": {"admission": {"clusterQueue": "cq-test"},
                       "conditions": [{"type": t, "status": s, "reason": r} for t, s, r in conds]}}})

    def _apply(self, what, pod):
        if what == "admit":
            return [self._workload(pod["job"], [("Admitted", "True", "Admitted")])] if self.watch_workloads else []
        if what == "evict":
            job = pod["job"]
            out = []
            if self.watch_workloads:
                out.append(self._workload(job, [("Admitted", "True", "Admitted"), ("Evicted", "True", "Preempted")]))
            for p in list(self.pods.values()):
                if p["metadata"]["labels"]["gcs.job-id"] == job and p["status"]["phase"] in ("Pending", "Running"):
                    p["status"]["phase"] = "Failed"          # frees its GPUs in _free()
                    self.actions = [a for a in self.actions if a[2] is not p]
                    out.append((self.t, {"type": "DELETED", "object": copy.deepcopy(p)}))
            if self.watch_workloads:
                out.append(self._workload(job, [("Admitted", "False", "NoReservation"), ("Evicted", "True", "Preempted")]))
            body = pod["body"]
            body["metadata"]["name"] = job
            spec = body["spec"]
            for i in range(spec["parallelism"]):
                tmpl = copy.deepcopy(spec["template"])
                new = {"metadata": {"name": f"{job}-r{i}", "namespace": "ns", "uid": f"uid-{next(self.uid)}",
                                    "labels": tmpl["metadata"]["labels"]},
                       "spec": tmpl["spec"], "status": {"phase": "Pending"}}
                self.index[new["metadata"]["uid"]] = i
                self.actions.append((self.t + 0.5, "create", new))
            self.actions.append((self.t + 0.4, "admit", {"job": job}))
            return out
        return super()._apply(what, pod)
