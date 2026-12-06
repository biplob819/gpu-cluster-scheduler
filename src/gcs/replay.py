"""Trace replayer: submit each trace job to the kind cluster as a Job at its (compressed) arrival time.

A trace job becomes one `batch/v1` Job with `gang_size` pods (parallelism = completions), each requesting
`gpus_per_pod` SIMULATED `nvidia.com/gpu` and running `sleep duration_s / speedup` (the kubelet runs it, so job
durations are run, not scripted; D-2). Job j is created `submit_s / speedup` real seconds after the run starts. The
collector (`gcs.collect.PodTracker`) watches the run's pods meanwhile.

    uv run python -m gcs.replay run --trace traces/synthetic-v1-seed42 --policy default --speedup 30 --repeats 3

`run` refuses to start if docs/prereg.md has an unfilled threshold or lacks the 3-repeat rule, if the tree has
uncommitted changes (results must trace to a commit), or if any simulated GPU is already allocated. Each repeat runs
in a fresh namespace, deleted (and waited for) afterwards. Results: results/raw/<run_id>/ (see gcs.collect).
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ibench.prereg import prereg_unfilled
from ibench.results import config_hash

from gcs import collect, policies, traces
from gcs.cluster import DEFAULT_CLUSTER, sim_nodes
from gcs.simgpu import GPU_RESOURCE, UTIL_ANNOTATION

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "gpu-cluster-scheduler"
IMAGE = "busybox:1.37.0"  # pre-pulled onto every kind node by `make images`
POLICIES = policies.POLICY_NAMES   # N3.1 (D-20); gcs.policies says what each one changes
SIM_UTIL = {"train": "95", "infer": "60", "exp": "80"}  # declared to the SIMULATED exporter (gcs.simgpu)


class ReplayError(RuntimeError):
    """The replay cannot start or cannot be trusted (prereg, dirty tree, busy cluster, wrong cluster)."""


def labels_for(job: traces.TraceJob, run_id: str, synthetic: bool) -> dict[str, str]:
    return {"app.kubernetes.io/part-of": "gcs-replay", "gcs.run-id": run_id, "gcs.job-id": job.job_id,
            "gcs.kind": job.kind, "gcs.team": job.team, "gcs.queue": job.queue, "gcs.priority": str(job.priority),
            "gcs.simulated": "true", "gcs.synthetic": "true" if synthetic else "false"}


def job_manifest(job: traces.TraceJob, *, run_id: str, namespace: str, speedup: float, trace_id: str,
                 synthetic: bool, policy: str = "default") -> dict:
    """The Job for one trace job. The default policy uses the default scheduler and no PriorityClass: the trace
    priority is a label only, so the scheduler never preempts (D-8). Other policies: gcs.policies.job_objects."""
    if policy not in POLICIES:
        raise ValueError(f"unknown policy {policy!r}; known: {POLICIES}")
    if policy != "default":
        return next(o for o in policies.job_objects(policy, job, run_id=run_id, namespace=namespace,
                                                    speedup=speedup, trace_id=trace_id, synthetic=synthetic)
                    if o["kind"] == "Job")
    labels = labels_for(job, run_id, synthetic)
    pod_spec = {
        "restartPolicy": "Never", "terminationGracePeriodSeconds": 0, "enableServiceLinks": False,
        "automountServiceAccountToken": False,
        "containers": [{
            "name": "job", "image": IMAGE, "imagePullPolicy": "IfNotPresent",
            "command": ["sleep", f"{job.duration_s / speedup:.3f}"],
            "resources": {"requests": {"cpu": "10m", "memory": "8Mi"},
                          "limits": {GPU_RESOURCE: str(job.gpus_per_pod), "memory": "16Mi"}}}],
    }
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": job.job_id, "namespace": namespace, "labels": labels,
                     "annotations": {"gcs/trace-id": trace_id, "gcs/submit-s": str(job.submit_s),
                                     "gcs/duration-s": str(job.duration_s), "gcs/speedup": str(speedup)}},
        "spec": {"parallelism": job.gang_size, "completions": job.gang_size, "backoffLimit": 0,
                 "template": {"metadata": {"labels": labels, "annotations": {UTIL_ANNOTATION: SIM_UTIL[job.kind]}},
                              "spec": pod_spec}},
    }


@dataclass
class Outcome:
    events: list[dict]
    t0: float
    namespace: str
    timed_out: bool
    wall_s: float
    reconnects: int = 0
    lags: list[float] = field(default_factory=list)


def default_timeout_s(trace: traces.Trace, speedup: float) -> float:
    """Generous bound: every job run one after another after the last arrival, twice, plus a minute."""
    last = max((j.submit_s for j in trace.jobs), default=0.0)
    return 2 * (last + sum(j.duration_s for j in trace.jobs)) / speedup + 60


def replay(api, trace: traces.Trace, *, run_id: str, namespace: str, speedup: float, policy: str = "default",
           timeout_s: float | None = None, poll_s: float = 0.5) -> Outcome:
    """Create the namespace, watch its pods, submit every job on time, and return once every pod has ended (or
    the timeout passes). Event times are seconds since the start on the api's clock; t_s = t_real_s * speedup."""
    timeout = default_timeout_s(trace, speedup) if timeout_s is None else timeout_s
    pol = policies.get(policy)
    synthetic = trace.meta["synthetic"]
    jobs = sorted(trace.jobs, key=lambda j: j.submit_s)
    expected = {j.job_id: j.gang_size for j in jobs}
    tracker = collect.PodTracker(speedup)
    api.create_namespace(namespace, {"gcs.simulated": "true", "gcs.run-id": run_id,
                                     "app.kubernetes.io/part-of": "gcs-replay"})
    for obj in policies.namespace_objects(pol, namespace):
        api.create_object(namespace, obj)
    if pol.workloads:   # Kueue Workloads give the job-level admitted / evicted events
        api.start_watch(namespace, f"gcs.run-id={run_id}", workloads=True)
    else:
        api.start_watch(namespace, f"gcs.run-id={run_id}")
    submits: list[dict] = []
    lags: list[float] = []
    t0 = api.now()
    i, timed_out = 0, False
    try:
        while True:
            while i < len(jobs) and api.now() >= t0 + jobs[i].submit_s / speedup:
                j = jobs[i]
                t = api.now() - t0
                lags.append(t * speedup - j.submit_s)
                submits.append({"t_s": round(t * speedup, 3), "t_real_s": round(t, 4), "job_id": j.job_id,
                                "pod": None, "event": "submit", "node": None, "gpus": j.gpus_req, "detail": None})
                for obj in policies.job_objects(pol, j, run_id=run_id, namespace=namespace, speedup=speedup,
                                                trace_id=trace.meta["trace_id"], synthetic=synthetic):
                    if obj["kind"] == "Job":
                        api.create_job(namespace, obj)
                    else:
                        api.create_object(namespace, obj)
                i += 1
            if i == len(jobs) and tracker.done(expected, finished=pol.requeues):
                break
            if api.now() - t0 > timeout:
                timed_out = True
                break
            nxt = t0 + jobs[i].submit_s / speedup if i < len(jobs) else math.inf
            until = min(nxt, api.now() + poll_s, t0 + timeout + 1e-3)
            for t, ev in api.poll(until):
                tracker.observe(t - t0, ev)
    finally:
        api.stop_watch()
    events = sorted(submits + tracker.rows, key=lambda e: e["t_real_s"])
    return Outcome(events, t0, namespace, timed_out, api.now() - t0, tracker.reconnects, lags)


# ---------- provenance and the measured run ----------


def prereg_problems(root: Path) -> list[str]:
    """No run before the owner's thresholds and the 3-repeat 5% rule are committed in docs/prereg.md."""
    problems = [f"docs/prereg.md: unfilled {p!r}" for p in prereg_unfilled(Path(root))]
    path = Path(root) / "docs" / "prereg.md"
    if path.is_file() and collect.REPEAT_RULE not in path.read_text(encoding="utf-8"):
        problems.append("docs/prereg.md lacks the 3 repeats / 5% rule: " + collect.REPEAT_RULE)
    return problems


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def host_loadavg() -> str:
    """The host's 1, 5 and 15 minute load averages, recorded once before each set (owner, 2026-12-06)."""
    return " ".join(f"{x:.2f}" for x in os.getloadavg())


def utc_now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def provenance(api, root: Path = ROOT) -> dict:
    return {"git_sha": _git(root, "rev-parse", "HEAD"), "git_dirty": bool(_git(root, "status", "--porcelain")),
            "prereg_sha": _git(root, "log", "-1", "--format=%H", "--", "docs/prereg.md"),
            "k8s_version": api.kubelet_version(), "started_at": utc_now(), "host_loadavg": host_loadavg()}


LABEL_MAX = 63   # Kubernetes label value length
SMOKE_NOTE = " SMOKE run: a short check of the policy on a slice of the trace; not a measured result."


def run_record(*, run_id: str, set_id: str, repeat: int, policy: str, trace: traces.Trace, trace_sha256: str,
               speedup: float, cluster: str, capacities: dict[str, int], provenance: dict,
               outcome: Outcome, smoke: bool = False) -> dict:
    synthetic = trace.meta["synthetic"]
    pol = policies.get(policy)
    shared = policies.shared_nodes(pol, cluster)
    mix = collect.gpu_mix(capacities)
    cfg = {"policy": policy, "trace_sha256": trace_sha256, "speedup": speedup, "image": IMAGE, "gpu_mix": mix,
           "k8s_version": provenance["k8s_version"]}
    note = (f"SIMULATED GPUs: kind workers advertise nvidia.com/gpu by a node-status patch; nothing is measured on "
            f"a GPU. Durations compressed {speedup:g}x." + (" SYNTHETIC trace: jobs are generated from a seed, "
                                                           "not recorded." if synthetic else "")
            + (SMOKE_NOTE if smoke else ""))
    return {
        "run_id": run_id, "set_id": set_id, "project": PROJECT, "started_at": provenance["started_at"],
        "git_sha": provenance["git_sha"], "git_dirty": provenance["git_dirty"], "policy": policy,
        "trace_id": trace.meta["trace_id"], "trace_sha256": trace_sha256, "seed": trace.meta["seed"],
        "repeat": repeat, "speedup": speedup, "cluster": cluster, "namespace": outcome.namespace,
        "k8s_version": provenance["k8s_version"], "gpu_mix": mix, "gpus_total": sum(capacities.values()),
        "image": IMAGE, "prereg_sha": provenance["prereg_sha"], "timed_out": outcome.timed_out,
        "wall_s": round(outcome.wall_s, 3), "watch_reconnects": outcome.reconnects, "config_hash": config_hash(cfg),
        "note": note, "simulated": True, "synthetic": synthetic,
        **({"host_loadavg": provenance["host_loadavg"]} if "host_loadavg" in provenance else {}),
        **({"policy_components": pol.components} if pol.components else {}),
        **({"shared": policies.shared_text(shared)} if shared else {}),
    }


def run_set(api, trace: traces.Trace, *, trace_sha256: str, policy: str, speedup: float, repeats: int,
            results_dir: Path, root: Path, cluster: str, capacities: dict[str, int], provenance: dict,
            set_id: str | None = None, smoke: bool = False) -> list[Path]:
    """`repeats` replays of one trace under one policy, each in a fresh namespace; writes the raw runs, the set
    summary and the manifest. Checks the prereg before touching the cluster. Before each repeat of a non-default
    policy it checks the advertised resources and that no policy state is left, then restarts the policy's
    controllers (D-20). A smoke run is labelled SMOKE and refused under the repo's results/."""
    problems = prereg_problems(root)
    if problems:
        raise ReplayError("prereg not ready: " + "; ".join(problems))
    if policy not in POLICIES:
        raise ReplayError(f"unknown policy {policy!r}")
    if smoke and Path(results_dir).resolve().is_relative_to((Path(root) / "results").resolve()):
        raise ReplayError(f"smoke runs are never written under {Path(root) / 'results'}; pass a scratch --results")
    pol = policies.get(policy)
    set_id = set_id or dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    run_ids = [f"{'smoke-' if smoke else ''}{policy}-{trace.meta['trace_id']}-{set_id}-r{r}" for r in range(repeats)]
    too_long = [x for x in run_ids if len(x) > LABEL_MAX]
    if too_long:   # the run_id is the gcs.run-id label value
        raise ReplayError(f"run_id {too_long[0]!r} is {len(too_long[0])} characters; a label value holds {LABEL_MAX}")
    dirs = []
    for r in range(repeats):
        busy = api.allocated_gpus()
        if busy:
            raise ReplayError(f"{busy} simulated GPUs are allocated before repeat {r}; the cluster must be idle")
        if pol.name != "default":
            want = policies.expected_resources(pol, cluster)
            got = api.node_resources()
            if got != want:
                raise ReplayError(f"cluster advertises {got}, policy {policy} needs {want} (make policy P={policy})")
            left = policies.reset_problems(pol, api.policy_state())
            if left:
                raise ReplayError(f"policy state left before repeat {r}: " + "; ".join(left))
            if pol.restart:
                api.restart(pol)
        run_id = run_ids[r]
        ns = f"gcs-replay-{set_id.lower()}-r{r}"
        prov = {**provenance, "started_at": utc_now()}
        try:
            out = replay(api, trace, run_id=run_id, namespace=ns, speedup=speedup, policy=policy)
        finally:
            api.delete_namespace(ns)
        run = run_record(run_id=run_id, set_id=set_id, repeat=r, policy=policy, trace=trace,
                         trace_sha256=trace_sha256, speedup=speedup, cluster=cluster, capacities=capacities,
                         provenance=prov, outcome=out, smoke=smoke)
        dirs.append(collect.write_run(results_dir, run, out.events, trace, capacities))
        s = collect.read_run(dirs[-1])["summary"]
        print(f"{run_id}: {'TIMED OUT, ' if out.timed_out else ''}{s['n_completed']}/{s['n_jobs']} jobs, "
              f"utilisation {s['utilisation']}, wait p95 {s['wait_p95_s']} s, makespan {s['makespan_s']} s "
              f"(SIMULATED GPUs{', SYNTHETIC trace' if trace.meta['synthetic'] else ''}; wall {out.wall_s:.0f} s)",
              flush=True)
    raw = Path(results_dir) / "raw"
    collect.summarise(results_dir, [collect.read_run(d) for d in sorted(raw.iterdir()) if d.is_dir()])
    return dirs


def cli_run(args: argparse.Namespace) -> int:
    from gcs.kube import KubeCluster

    tdir = Path(args.trace)
    trace = traces.read_trace(tdir)
    problems = prereg_problems(ROOT)
    if problems:
        print("refusing to run: " + "; ".join(problems), file=sys.stderr)
        return 2
    want = {n.name: n.gpus for n in sim_nodes(args.cluster)}
    with KubeCluster(args.cluster) as api:
        prov = provenance(api, ROOT)
        if prov["git_dirty"] and not args.allow_dirty:
            print("refusing to run on uncommitted changes (results must trace to a commit); commit first, or "
                  "pass --allow-dirty for a throwaway run", file=sys.stderr)
            return 2
        if args.policy == "default":
            caps = api.node_capacities()
            if caps != want:
                print(f"cluster {args.cluster} advertises {caps}, expected {want}; run `make cluster`",
                      file=sys.stderr)
                return 2
        else:
            res, need = api.node_resources(), policies.expected_resources(args.policy, args.cluster)
            if res != need:
                print(f"cluster {args.cluster} advertises {res}, policy {args.policy} needs {need}; run `make "
                      f"cluster policy P={args.policy}` on a fresh cluster", file=sys.stderr)
                return 2
            caps = want                      # physical SIMULATED GPUs per node (G = 16 under every policy)
        sha = traces.sha256_file(tdir / "jobs.jsonl")
        if getattr(args, "slice", None):
            a, b = (int(x) for x in args.slice.split(":"))
            trace = traces.slice_jobs(trace, a, b)
            sha = trace.meta["jobs_sha256"]
        run_set(api, trace, trace_sha256=sha, policy=args.policy,
                speedup=args.speedup, repeats=args.repeats, results_dir=Path(args.results), root=ROOT,
                cluster=args.cluster, capacities=caps, provenance=prov, smoke=getattr(args, "smoke", False))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="replay a trace on the kind cluster and write results/raw/<run_id>/")
    r.add_argument("--trace", required=True, help="trace folder, e.g. traces/synthetic-v1-seed42")
    r.add_argument("--policy", default="default", choices=POLICIES)
    r.add_argument("--speedup", type=float, default=30.0, help="trace seconds per real second")
    r.add_argument("--repeats", type=int, default=3)
    r.add_argument("--cluster", default=DEFAULT_CLUSTER)
    r.add_argument("--results", default="results")
    r.add_argument("--allow-dirty", action="store_true")
    s = sub.add_parser("smoke", help="one SMOKE replay of a slice of the trace into a scratch folder (not a result)")
    s.add_argument("--trace", required=True)
    s.add_argument("--policy", required=True, choices=POLICIES)
    s.add_argument("--slice", default="20:32", help="job index range START:STOP (arrivals shifted to 0)")
    s.add_argument("--speedup", type=float, default=30.0)
    s.add_argument("--cluster", default=DEFAULT_CLUSTER)
    s.add_argument("--results", required=True, help="scratch folder outside the repo's results/")
    args = ap.parse_args(argv)
    if args.cmd == "smoke":
        args.repeats, args.allow_dirty, args.smoke = 1, True, True
    return cli_run(args)


if __name__ == "__main__":
    sys.exit(main())
