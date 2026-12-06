"""SIMULATED DCGM-style GPU metrics exporter for the laptop cluster.

Nothing here is measured. The GPUs are simulated: nodes labelled `gcs.simulated/gpu=true` advertise
`nvidia.com/gpu` through a node-status patch (D-2). This exporter reads nodes and pods from the Kubernetes API,
decides which pod holds which simulated GPU, and reports per-GPU utilisation and framebuffer memory:

- a held GPU reports the pod's declared values (annotations `gcs.simulated/gpu-util-percent` and
  `gcs.simulated/gpu-mem-mib`, per GPU), defaulting to 90% and half the GPU's memory;
- a free GPU reports 0.

GPU indices stick to their pod (keyed by pod uid) for as long as the exporter runs: a claim keeps its indices
until the pod finishes, is deleted or leaves the node, and is never reshuffled when other pods come and go. New
claims, ordered by creation time then namespace/name, take the lowest free indices, all or nothing. Known limit:
the map lives in the exporter's memory, so an exporter restart re-derives it from that same order. Every metric name starts `gcs_simulated_` and
every sample carries `simulated="true"`. Names mirror the DCGM exporter's pre-4.9.0 names and units
(DCGM_FI_DEV_GPU_UTIL in %, _FB_USED and _FB_FREE in MiB). Exporter 4.9.0 renamed them (_GPU_UTIL_RATIO 0-1,
_FB_USED_BYTES, _FB_FREE_BYTES), so queries do not carry over to the real-VM run as they are: `gcs.realvm.METRIC_MAP`
maps both schemes onto these names and units (D-17).

Standard library only: in the cluster this file runs as-is from a ConfigMap on a stock Python image.

    python simgpu.py serve --port 9400     # in-cluster (service account)
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import threading
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GPU_RESOURCE = "nvidia.com/gpu"
SIM_LABEL = "gcs.simulated/gpu"
MODEL_LABEL = "nvidia.com/gpu.product"
MEMORY_LABEL = "nvidia.com/gpu.memory"
UTIL_ANNOTATION = "gcs.simulated/gpu-util-percent"
MEM_ANNOTATION = "gcs.simulated/gpu-mem-mib"
DEFAULT_UTIL = 90
FINISHED = ("Succeeded", "Failed")
PREFIX = "gcs_simulated_"

HELP = {
    "gcs_simulated_dcgm_fi_dev_gpu_util": "SIMULATED GPU utilisation (%), declared by the pod holding the GPU; not measured.",
    "gcs_simulated_dcgm_fi_dev_fb_used": "SIMULATED framebuffer memory used (MiB), declared by the holding pod; not measured.",
    "gcs_simulated_dcgm_fi_dev_fb_free": "SIMULATED framebuffer memory free (MiB); not measured.",
    "gcs_simulated_gpu_allocated": "SIMULATED GPU held by a pod (1) or free (0).",
    "gcs_simulated_exporter_scrape_ok": "SIMULATED exporter read the Kubernetes API on this scrape (1) or failed (0).",
}


@dataclass(frozen=True)
class SimGpuNode:
    name: str
    gpus: int
    model: str
    memory_mib: int


@dataclass(frozen=True)
class PodClaim:
    uid: str
    namespace: str
    name: str
    node: str
    gpus: int
    created: str
    util: int | None
    mem_mib: int | None


@dataclass(frozen=True)
class Sample:
    name: str
    labels: dict[str, str]
    value: float


def _int(text: object, default: int = 0) -> int:
    try:
        return int(str(text))
    except (TypeError, ValueError):
        return default


def sim_nodes(node_list: dict) -> list[SimGpuNode]:
    """Nodes labelled simulated, with their advertised GPU count. Any other node is ignored, GPUs or not."""
    out = []
    for n in node_list.get("items", []):
        labels = n.get("metadata", {}).get("labels") or {}
        if labels.get(SIM_LABEL) != "true":
            continue
        gpus = _int((n.get("status", {}).get("capacity") or {}).get(GPU_RESOURCE))
        out.append(SimGpuNode(n["metadata"]["name"], gpus, labels.get(MODEL_LABEL, "simulated-unknown"),
                              _int(labels.get(MEMORY_LABEL))))
    return sorted(out, key=lambda x: x.name)


def _container_gpus(c: dict) -> int:
    res = c.get("resources") or {}
    limit = (res.get("limits") or {}).get(GPU_RESOURCE)
    return _int(limit if limit is not None else (res.get("requests") or {}).get(GPU_RESOURCE))


def pod_gpus(pod: dict) -> int:
    """Effective GPU request, counted as the scheduler counts it.

    Sidecar init containers (restartPolicy: Always) keep running, so they add to the main containers and to every
    init container that starts after them. Pod request = max(sum(containers) + sum(sidecars), max over each init
    container of (its request + sidecars started before it)).
    """
    spec = pod.get("spec", {})
    sidecars = 0
    init_peak = 0
    for c in spec.get("initContainers", []):
        g = _container_gpus(c)
        if c.get("restartPolicy") == "Always":
            sidecars += g
            init_peak = max(init_peak, sidecars)
        else:
            init_peak = max(init_peak, g + sidecars)
    main = sum(_container_gpus(c) for c in spec.get("containers", [])) + sidecars
    return max(main, init_peak)


def _annotation(meta: dict, key: str) -> int | None:
    raw = (meta.get("annotations") or {}).get(key)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def pod_claims(pod_list: dict) -> list[PodClaim]:
    """Pods that hold GPUs: bound to a node, not finished, requesting at least one GPU."""
    out = []
    for p in pod_list.get("items", []):
        node = p.get("spec", {}).get("nodeName")
        gpus = pod_gpus(p)
        if not node or gpus <= 0 or p.get("status", {}).get("phase") in FINISHED:
            continue
        meta = p.get("metadata", {})
        uid = meta.get("uid") or f"{meta.get('namespace', '')}/{meta.get('name', '')}"
        out.append(PodClaim(uid, meta.get("namespace", ""), meta.get("name", ""), node, gpus,
                            meta.get("creationTimestamp", ""),
                            _annotation(meta, UTIL_ANNOTATION), _annotation(meta, MEM_ANNOTATION)))
    return out


class Allocator:
    """Sticky GPU indices: pod uid -> (node, indices), kept across scrapes."""

    def __init__(self) -> None:
        self._held: dict[str, tuple[str, tuple[int, ...]]] = {}

    def held_uids(self) -> set[str]:
        return set(self._held)

    def assign(self, nodes: list[SimGpuNode], claims: list[PodClaim]) -> dict[str, list[PodClaim | None]]:
        """Per node, which claim holds each GPU index (None = free)."""
        sizes = {n.name: n.gpus for n in nodes}
        current = {c.uid: c for c in claims}
        # release only what is gone: finished or deleted pods, a pod on another node, a node that shrank
        for uid, (node, idx) in list(self._held.items()):
            c = current.get(uid)
            if c is None or c.node != node or node not in sizes or max(idx) >= sizes[node]:
                del self._held[uid]
        slots: dict[str, list[PodClaim | None]] = {n.name: [None] * n.gpus for n in nodes}
        for uid, (node, idx) in self._held.items():
            for i in idx:
                slots[node][i] = current[uid]
        for c in sorted(claims, key=lambda c: (c.created, c.namespace, c.name)):
            node = slots.get(c.node)
            if c.uid in self._held or node is None:
                continue
            free = [i for i, s in enumerate(node) if s is None]
            if len(free) < c.gpus:
                continue  # cannot happen under the scheduler; never hand out part of a request
            for i in free[: c.gpus]:
                node[i] = c
            self._held[c.uid] = (c.node, tuple(free[: c.gpus]))
        return slots


def assign(nodes: list[SimGpuNode], claims: list[PodClaim],
           allocator: Allocator | None = None) -> dict[str, list[PodClaim | None]]:
    return (allocator or Allocator()).assign(nodes, claims)


def samples(nodes: list[SimGpuNode], claims: list[PodClaim], allocator: Allocator | None = None) -> list[Sample]:
    slots = assign(nodes, claims, allocator)
    out: list[Sample] = []
    for n in nodes:
        for i, c in enumerate(slots[n.name]):
            labels = {"simulated": "true", "Hostname": n.name, "gpu": str(i), "UUID": f"SIM-{n.name}-{i}",
                      "modelName": n.model, "namespace": c.namespace if c else "", "pod": c.name if c else ""}
            if c:
                util = min(100, max(0, DEFAULT_UTIL if c.util is None else c.util))
                used = min(n.memory_mib, max(0, n.memory_mib // 2 if c.mem_mib is None else c.mem_mib))
            else:
                util = used = 0
            out += [Sample("gcs_simulated_dcgm_fi_dev_gpu_util", labels, util),
                    Sample("gcs_simulated_dcgm_fi_dev_fb_used", labels, used),
                    Sample("gcs_simulated_dcgm_fi_dev_fb_free", labels, n.memory_mib - used),
                    Sample("gcs_simulated_gpu_allocated", labels, 1 if c else 0)]
    return out


def scrape_ok_sample(ok: bool) -> Sample:
    return Sample("gcs_simulated_exporter_scrape_ok", {"simulated": "true"}, 1 if ok else 0)


def _escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def render(items: list[Sample]) -> str:
    """Prometheus text exposition format (0.0.4), grouped by metric with HELP and TYPE lines."""
    lines: list[str] = []
    for name in dict.fromkeys(s.name for s in items):
        lines += [f"# HELP {name} {HELP.get(name, 'SIMULATED metric.')}", f"# TYPE {name} gauge"]
        for s in (s for s in items if s.name == name):
            labels = ",".join(f'{k}="{_escape(v)}"' for k, v in s.labels.items())
            lines.append(f"{name}{{{labels}}} {_num(s.value)}")
    return "\n".join(lines) + "\n" if lines else ""


class InClusterApi:
    """Read-only GETs against the API server with the pod's service account."""

    SA = "/var/run/secrets/kubernetes.io/serviceaccount"

    def __init__(self) -> None:
        host, port = os.environ["KUBERNETES_SERVICE_HOST"], os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        self.base = f"https://{host}:{port}"
        self.ctx = ssl.create_default_context(cafile=f"{self.SA}/ca.crt")

    def get(self, path: str) -> dict:
        with open(f"{self.SA}/token", encoding="utf-8") as f:  # re-read: projected tokens rotate
            token = f.read().strip()
        req = urllib.request.Request(self.base + path, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, context=self.ctx, timeout=10) as r:
            return json.load(r)


def collect(api, allocator: Allocator | None = None) -> str:
    try:
        nodes = sim_nodes(api.get("/api/v1/nodes"))
        claims = pod_claims(api.get("/api/v1/pods"))
    except (OSError, ValueError, KeyError) as exc:  # report the failure; never serve stale or invented numbers
        print(f"simgpu: scrape failed: {exc!r}", file=sys.stderr)
        return render([scrape_ok_sample(False)])
    return render(samples(nodes, claims, allocator) + [scrape_ok_sample(True)])


def make_server(api, host: str, port: int) -> ThreadingHTTPServer:
    allocator = Allocator()  # one map for the server's lifetime, so GPUs stay with their pods between scrapes
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/metrics":
                with lock:
                    body = collect(api, allocator).encode()
                ctype = "text/plain; version=0.0.4; charset=utf-8"
            elif self.path == "/healthz":
                body, ctype = b"ok\n", "text/plain"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="SIMULATED DCGM-style GPU metrics exporter")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=9400)
    args = ap.parse_args(argv)
    httpd = make_server(InClusterApi(), args.host, args.port)
    print(f"simgpu: serving SIMULATED GPU metrics on {args.host}:{args.port}", flush=True)
    httpd.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
