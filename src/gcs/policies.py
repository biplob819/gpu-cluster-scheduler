"""The N3.1 scheduling policies (D-20, D-21): what each trace job becomes, what each repeat's namespace needs, which
GPU resources the nodes advertise, which components are installed, and the checks that no policy state survives
between repeats.

    uv run python -m gcs.policies install --policy gang --cluster gcs     # on a fresh `make cluster`

Policies: default (N2.1 baseline), gang (Volcano PodGroups), pack and spread (a second kube-scheduler with GPU-only
scoring), timeslice (one node's SIMULATED GPUs as time-sliced replicas for 1-GPU experiments), quota-preempt (Kueue
team quotas with priorities and preemption). Vendor manifests are the released files, pinned by version and sha256
(L-11). Every kubectl call names the kind-<cluster> context.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from gcs.cluster import DEFAULT_CLUSTER, kubectl, sim_nodes, worker_name
from gcs.simgpu import GPU_RESOURCE

ROOT = Path(__file__).resolve().parents[2]
POLICY_NAMES = ("default", "gang", "pack", "spread", "timeslice", "quota-preempt")
SHARED_RESOURCE = "nvidia.com/gpu.shared"
KUBE_VERSION = "v1.37.0"           # kindest/node v1.37.0 preloads registry.k8s.io/kube-scheduler:v1.37.0 on every node
TIMESLICE_REPLICAS = 2
EXP_DEMAND = 0.8                   # the experiments' declared GPU demand (gcs.replay.SIM_UTIL["exp"] = 80)
TIMESLICE_SLOWDOWN = TIMESLICE_REPLICAS * EXP_DEMAND   # D-21: a shared pod runs 1.6x its trace duration
TIMESLICE_WORKER = 2               # gcs-worker2, a 4-GPU SIMULATED L4 node
TIMESLICE_SETUP = "12 dedicated GPUs plus 8 time-shared slots on 4 GPUs"   # D-21, as the EM asked it said
VOLCANO_SCHEDULE_PERIOD = "--schedule-period=100ms"    # vendor: 1s, which is 30 trace s under compression
KUEUE_QUOTAS = {"product": 4, "research-a": 6, "research-b": 6}
PRIORITY_CLASS = {1000: "gcs-inference", 100: "gcs-training", 10: "gcs-experiments"}
VICTIMS_RE_RUN = {"rules": [{"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]}]}


class PolicyError(RuntimeError):
    """A policy cannot be installed or run as specified."""


@dataclass(frozen=True)
class Vendor:
    name: str
    version: str
    path: str
    url: str
    sha256: str


VENDOR = {
    "volcano": Vendor("volcano", "v1.16.1", "cluster/policies/vendor/volcano-development-v1.16.1.yaml",
                      "https://raw.githubusercontent.com/volcano-sh/volcano/v1.16.1/installer/volcano-development.yaml",
                      "af984f3f7fdf4e765fc928b6c3cdf565537d0d137d42a028ef61f42c20a4fafd"),
    "kueue": Vendor("kueue", "v0.20.9", "cluster/policies/vendor/kueue-manifests-v0.20.9.yaml",
                    "https://github.com/kubernetes-sigs/kueue/releases/download/v0.20.9/manifests.yaml",
                    "41d05d71972271fde7baf2d08d7e770925eb3dcf36eae2710eeb9c01b63a84b6"),
}


@dataclass(frozen=True)
class Policy:
    name: str
    scheduler_name: str | None = None
    vendor: tuple[str, ...] = ()
    manifests: tuple[str, ...] = ()                  # repo files applied after the vendor files
    restart: tuple[tuple[str, str], ...] = ()        # (namespace, deployment) restarted before each repeat
    requeues: bool = False                           # victims re-run: a job ends with gang_size finished pods
    workloads: bool = False                          # the collector also watches Kueue Workloads
    shared: bool = False                             # time-sliced GPUs (D-21)
    components: str = ""


POLICIES = {
    "default": Policy("default"),
    "gang": Policy("gang", "volcano", ("volcano",), ("cluster/policies/gang/scheduler-configmap.yaml",),
                   (("volcano-system", "volcano-scheduler"), ("volcano-system", "volcano-controllers")),
                   components="volcano v1.16.1"),
    "pack": Policy("pack", "gcs-pack", (), ("cluster/policies/pack-spread/gcs-scheduler.yaml",),
                   (("kube-system", "gcs-scheduler"),), components=f"kube-scheduler {KUBE_VERSION} profile gcs-pack"),
    "spread": Policy("spread", "gcs-spread", (), ("cluster/policies/pack-spread/gcs-scheduler.yaml",),
                     (("kube-system", "gcs-scheduler"),),
                     components=f"kube-scheduler {KUBE_VERSION} profile gcs-spread"),
    "timeslice": Policy("timeslice", shared=True,
                        components=f"time-sliced gcs-worker{TIMESLICE_WORKER}: {TIMESLICE_SETUP} "
                                   f"({TIMESLICE_REPLICAS} per GPU, simulated)"),
    "quota-preempt": Policy("quota-preempt", None, ("kueue",), ("cluster/policies/quota-preempt/queues.yaml",),
                            (("kueue-system", "kueue-controller-manager"),), requeues=True, workloads=True,
                            components="kueue v0.20.9"),
}


def get(name: str | Policy) -> Policy:
    if isinstance(name, Policy):
        return name
    if name not in POLICIES:
        raise ValueError(f"unknown policy {name!r}; known: {POLICY_NAMES}")
    return POLICIES[name]


# ---------- what a trace job becomes ----------


def shares_gpu(policy: str | Policy, job) -> bool:
    """D-21: under timeslice, 1-GPU single-pod experiments share; training and inference never do."""
    return get(policy).shared and job.kind == "exp" and job.gpus_per_pod == 1 and job.gang_size == 1


def sleep_s(policy: str | Policy, job, speedup: float) -> float:
    return job.duration_s / speedup * (TIMESLICE_SLOWDOWN if shares_gpu(policy, job) else 1.0)


def local_queue(team: str) -> str:
    return f"lq-{team}"


def job_objects(policy: str | Policy, job, *, run_id: str, namespace: str, speedup: float, trace_id: str,
                synthetic: bool) -> list[dict]:
    """The API objects for one trace job, in creation order (a PodGroup before its Job)."""
    from gcs import replay

    pol = get(policy)
    base = replay.job_manifest(job, run_id=run_id, namespace=namespace, speedup=speedup, trace_id=trace_id,
                               synthetic=synthetic)
    if pol.name == "default":
        return [base]
    j = copy.deepcopy(base)
    tmpl = j["spec"]["template"]
    pod = tmpl["spec"]
    out = []
    if pol.scheduler_name:
        pod["schedulerName"] = pol.scheduler_name
    if pol.name == "gang":
        out.append({"apiVersion": "scheduling.volcano.sh/v1beta1", "kind": "PodGroup",
                    "metadata": {"name": job.job_id, "namespace": namespace, "labels": dict(base["metadata"]["labels"])},
                    "spec": {"minMember": job.gang_size, "minResources": {GPU_RESOURCE: str(job.gpus_req)},
                             "queue": "default"}})
        tmpl["metadata"]["annotations"]["scheduling.k8s.io/group-name"] = job.job_id
    if shares_gpu(pol, job):
        c = pod["containers"][0]
        c["resources"]["limits"] = {SHARED_RESOURCE: "1", "memory": c["resources"]["limits"]["memory"]}
        c["command"] = ["sleep", f"{sleep_s(pol, job, speedup):.3f}"]
    if pol.name == "quota-preempt":
        j["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] = local_queue(job.team)
        j["spec"]["suspend"] = True
        j["spec"]["podFailurePolicy"] = copy.deepcopy(VICTIMS_RE_RUN)
        pod["priorityClassName"] = PRIORITY_CLASS[job.priority]
    out.append(j)
    return out


def namespace_objects(policy: str | Policy, namespace: str) -> list[dict]:
    """Objects each repeat's namespace needs before its first job: Kueue LocalQueues, one per team."""
    if get(policy).name != "quota-preempt":
        return []
    return [{"apiVersion": "kueue.x-k8s.io/v1beta2", "kind": "LocalQueue",
             "metadata": {"name": local_queue(t), "namespace": namespace}, "spec": {"clusterQueue": f"cq-{t}"}}
            for t in sorted(KUEUE_QUOTAS)]


def quota_shares(trace, total: int) -> dict[str, int]:
    """Each team's share of the trace's requested GPU-hours, rounded to whole GPUs by largest remainder."""
    gh: dict[str, float] = {}
    for j in trace.jobs:
        gh[j.team] = gh.get(j.team, 0.0) + j.gpus_req * j.duration_s
    exact = {t: total * v / sum(gh.values()) for t, v in gh.items()}
    out = {t: int(x) for t, x in exact.items()}
    for t in sorted(exact, key=lambda t: (-(exact[t] - out[t]), t))[: total - sum(out.values())]:
        out[t] += 1
    return dict(sorted(out.items()))


# ---------- advertised resources ----------


def shared_nodes(policy: str | Policy, cluster: str = DEFAULT_CLUSTER) -> dict[str, int]:
    return {worker_name(cluster, TIMESLICE_WORKER): TIMESLICE_REPLICAS} if get(policy).shared else {}


def shared_text(shared: dict[str, int]) -> str:
    return ",".join(f"{n}={r}" for n, r in sorted(shared.items()))


def parse_shared(text: str | None) -> dict[str, int]:
    return {n: int(r) for n, r in (p.split("=") for p in text.split(","))} if text else {}


def expected_resources(policy: str | Policy, cluster: str = DEFAULT_CLUSTER) -> dict[str, dict[str, int]]:
    """GPU resources each node must advertise under the policy (physical GPUs, or replicas on the shared node)."""
    shared = shared_nodes(policy, cluster)
    out = {}
    for n in sim_nodes(cluster):
        out[n.name] = ({GPU_RESOURCE: 0, SHARED_RESOURCE: n.gpus * shared[n.name]} if n.name in shared
                       else {GPU_RESOURCE: n.gpus})
    return out


def resources_from_nodes(node_list: dict) -> dict[str, dict[str, int]]:
    """What the simulated nodes advertise (capacity), for the GPU resources only; zero entries kept."""
    out = {}
    for n in node_list.get("items", []):
        cap = (n.get("status") or {}).get("capacity") or {}
        res = {r: int(cap[r]) for r in (GPU_RESOURCE, SHARED_RESOURCE) if r in cap}
        if res:
            out[n["metadata"]["name"]] = res
    return out


# ---------- state between repeats ----------


def _nonzero(qty: object) -> bool:
    s = str(qty).strip()
    return s not in ("", "0") and not re.fullmatch(r"0+(\.0+)?[a-zA-Z]*", s)


def reset_problems(policy: str | Policy, state: dict) -> list[str]:
    """Why the cluster still holds state from an earlier repeat (empty list = clean). `state` comes from
    KubeCluster.policy_state(): counts of PodGroups and Workloads in every namespace (None if the API is missing),
    Volcano Queue statuses, Kueue ClusterQueue statuses."""
    pol = get(policy)
    p: list[str] = []
    if pol.name == "gang":
        if state.get("podgroups") is None:
            p.append("no PodGroup API: Volcano is not installed (make policy P=gang)")
        elif state["podgroups"]:
            p.append(f"{state['podgroups']} PodGroup(s) left from an earlier run")
        for q in state.get("volcano_queues") or []:
            st = q.get("status") or {}
            for k in ("running", "pending", "inqueue", "unknown"):
                if st.get(k):
                    p.append(f"Volcano queue {q['name']}: {st[k]} {k} podgroup(s)")
            busy = {r: v for r, v in (st.get("allocated") or {}).items() if _nonzero(v)}
            if busy:
                p.append(f"Volcano queue {q['name']}: still allocated {busy}")
    if pol.name == "quota-preempt":
        if state.get("workloads") is None:
            p.append("no Workload API: Kueue is not installed (make policy P=quota-preempt)")
        elif state["workloads"]:
            p.append(f"{state['workloads']} Kueue Workload(s) left from an earlier run")
        cqs = {q["name"]: q.get("status") or {} for q in state.get("cluster_queues") or []}
        for t in sorted(KUEUE_QUOTAS):
            name = f"cq-{t}"
            if name not in cqs:
                p.append(f"ClusterQueue {name} missing")
                continue
            for k in ("admittedWorkloads", "reservingWorkloads", "pendingWorkloads"):
                if cqs[name].get(k):
                    p.append(f"ClusterQueue {name}: {k} = {cqs[name][k]}")
            used = [(f["name"], r["name"], r.get("total")) for f in cqs[name].get("flavorsUsage") or []
                    for r in f.get("resources") or [] if _nonzero(r.get("total", "0"))]
            if used:
                p.append(f"ClusterQueue {name}: usage {used}")
    return p


# ---------- installation ----------


def check_vendor(policy: str | Policy, root: Path = ROOT) -> None:
    for key in get(policy).vendor:
        v = VENDOR[key]
        got = hashlib.sha256((Path(root) / v.path).read_bytes()).hexdigest()
        if got != v.sha256:
            raise PolicyError(f"{v.path}: sha256 {got} is not the pinned {v.sha256} ({v.url})")


def vendor_images(policy: str | Policy, root: Path = ROOT) -> list[str]:
    imgs: set[str] = set()
    for key in get(policy).vendor:
        imgs |= set(re.findall(r"image:[ \t]+(\S+)", (Path(root) / VENDOR[key].path).read_text()))
    return sorted(imgs)


def replace_arg(args: list[str], prefix: str, new: str) -> list[str]:
    hits = [i for i, a in enumerate(args) if a.startswith(prefix)]
    if len(hits) != 1:
        raise PolicyError(f"expected one {prefix}... argument, found {len(hits)} in {args}")
    out = list(args)
    out[hits[0]] = new
    return out


WEBHOOK_TRIES = 90          # x 2 s: how long install waits for an admission webhook to answer
WEBHOOK_DOWN = ("connection refused", "no endpoints available", "i/o timeout", "context deadline exceeded")


def install(policy: str | Policy, cluster: str = DEFAULT_CLUSTER, *, run=subprocess.run, pull: bool = True,
            root: Path = ROOT, sleep=time.sleep) -> None:
    """Install the policy on a fresh cluster (D-8: one cluster per policy). Refuses a vendor file off its pin."""
    pol = get(policy)
    check_vendor(pol, root)

    def k(*args: str, **kw):
        r = run(kubectl(*args, cluster=cluster), check=True, text=True, capture_output=True, **kw)
        return r

    if pull:
        nodes = [n.name for n in sim_nodes(cluster)] + [f"{cluster}-control-plane"]
        for img in vendor_images(pol, root):
            for n in nodes:
                run(["docker", "exec", n, "crictl", "pull", img], check=True, capture_output=True, text=True)
    for key in pol.vendor:
        k("apply", "--server-side", "-f", str(Path(root) / VENDOR[key].path))
    if pol.name == "gang":
        deps = ("volcano-admission", "volcano-controllers", "volcano-scheduler")
        k("-n", "volcano-system", "rollout", "status", *(f"deployment/{d}" for d in deps), "--timeout=300s")
        k("apply", "-f", str(Path(root) / pol.manifests[0]))
        cur = json.loads(k("-n", "volcano-system", "get", "deployment", "volcano-scheduler", "-o", "json").stdout)
        args = replace_arg(cur["spec"]["template"]["spec"]["containers"][0]["args"], "--schedule-period=",
                           VOLCANO_SCHEDULE_PERIOD)
        k("-n", "volcano-system", "patch", "deployment", "volcano-scheduler", "--type=json", "-p",
          json.dumps([{"op": "replace", "path": "/spec/template/spec/containers/0/args", "value": args}]))
        for d in deps:
            k("-n", "volcano-system", "patch", "deployment", d, "--type=json", "-p",
              json.dumps([{"op": "replace", "path": "/spec/template/spec/containers/0/imagePullPolicy",
                           "value": "IfNotPresent"}]))
        k("-n", "volcano-system", "rollout", "status", *(f"deployment/{d}" for d in deps), "--timeout=300s")
    elif pol.name in ("pack", "spread"):
        k("apply", "-f", str(Path(root) / pol.manifests[0]))
        k("-n", "kube-system", "rollout", "status", "deployment/gcs-scheduler", "--timeout=300s")
    elif pol.name == "quota-preempt":
        k("-n", "kueue-system", "rollout", "status", "deployment/kueue-controller-manager", "--timeout=300s")
        queues = str(Path(root) / pol.manifests[0])
        for _ in range(WEBHOOK_TRIES):   # a ready Deployment does not mean its webhook answers yet
            try:
                k("apply", "--dry-run=server", "-f", queues)
                break
            except subprocess.CalledProcessError as exc:
                if not any(s in (exc.stderr or "") for s in WEBHOOK_DOWN):
                    raise
                sleep(2)
        else:
            raise PolicyError(f"Kueue webhook not answering after {WEBHOOK_TRIES * 2} s")
        k("apply", "-f", queues)
    elif pol.name == "timeslice":
        for node, reps in shared_nodes(pol, cluster).items():
            gpus = next(n.gpus for n in sim_nodes(cluster) if n.name == node)
            patch = [{"op": "add", "path": "/status/capacity/nvidia.com~1gpu", "value": "0"},
                     {"op": "add", "path": "/status/capacity/nvidia.com~1gpu.shared", "value": str(gpus * reps)}]
            k("patch", "node", node, "--subresource=status", "--type=json", "-p", json.dumps(patch))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install", help="install a policy's components on a fresh kind cluster")
    i.add_argument("--policy", required=True, choices=POLICY_NAMES)
    i.add_argument("--cluster", default=DEFAULT_CLUSTER)
    args = ap.parse_args(argv)
    try:
        install(args.policy, args.cluster)
    except (PolicyError, subprocess.CalledProcessError) as exc:
        print(f"install failed: {exc}", file=sys.stderr)
        if isinstance(exc, subprocess.CalledProcessError):
            print(exc.stderr, file=sys.stderr)
        return 1
    print(f"policy {args.policy} installed on kind-{args.cluster}: {get(args.policy).components or 'nothing to install'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
