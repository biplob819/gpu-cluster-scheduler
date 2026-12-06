"""N4.1: SLURM in containers. Configuration from the simulated GPU mix, the converter, the in-container agent
(against a fake SLURM on a fake clock), observations -> N2.1 events, and the metrics those events give."""
import json
import math
import re
from pathlib import Path

import pytest
from n41_fake_slurm import FakeSlurm

from gcs import cluster, collect, metrics, slurm, slurm_agent, traces
from gcs.traces import TraceJob

ROOT = Path(__file__).resolve().parents[1]
CAP = {n.name: n.gpus for n in slurm.slurm_nodes()}
SPEEDUP = 30.0


def tj(job_id, kind, gpus_per_pod, gang, submit, duration, team="research-a"):
    queue, prio = {"train": ("training", 100), "exp": ("experiments", 10), "infer": ("inference", 1000)}[kind]
    return TraceJob(job_id=job_id, kind=kind, team=team, queue=queue, priority=prio, gpus_per_pod=gpus_per_pod,
                    gang_size=gang, submit_s=float(submit), duration_s=float(duration),
                    service_ms=200.0 if kind == "infer" else None, source="synthetic", source_ref=None,
                    synthetic=True, simulated=True)


# ---------- the cluster: configuration generated from the simulated GPU mix ----------


def test_slurm_nodes_mirror_the_kind_gpu_mix():
    assert [(n.name, n.gpus, n.model) for n in slurm.slurm_nodes()] == \
        [(f"c{i}", g, m) for i, (g, m, _) in enumerate(cluster.GPU_MIX, 1)]
    assert sorted(CAP.values()) == [4, 4, 8]
    conf = slurm.slurm_conf()
    for n in slurm.slurm_nodes():
        assert re.search(rf"^NodeName={n.name} CPUs=16 Gres=gpu:{n.gpus} Feature=simulated,{n.model} ", conf, re.MULTILINE)
    gres = slurm.gres_conf()
    assert gres.splitlines()[1:] == [f"NodeName={n.name} Name=gpu File=/dev/simgpu[0-{n.gpus - 1}]"
                                     for n in slurm.slurm_nodes()]
    assert "SIMULATED" in gres.splitlines()[0]
    for setting in ("SchedulerType=sched/backfill", "SelectType=select/cons_tres", "GresTypes=gpu",
                    "AuthType=auth/munge", "SchedulerParameters=bf_interval=1,bf_resolution=1,bf_continue",
                    "PriorityType=priority/multifactor", "AccountingStorageType=accounting_storage/none",
                    "JobCompType=jobcomp/filetxt"):
        assert re.search(rf"^{re.escape(setting)}\b", conf, re.MULTILINE), setting
    parts = dict(re.findall(r"^PartitionName=(\S+) Nodes=c1,c2,c3 PriorityJobFactor=(\d+)", conf, re.MULTILINE))
    assert parts == {"training": "100", "experiments": "10", "inference": "1000"}
    assert slurm.cgroup_conf() == "CgroupPlugin=disabled\n"


def test_committed_slurm_config_matches_the_generator():
    for name, text in slurm.config_files().items():
        assert (ROOT / "slurm" / "etc" / name).read_text() == text, \
            f"slurm/etc/{name} drifted: run `uv run python -m gcs.slurm conf`"


def test_slurm_image_and_version_are_pinned():
    df = (ROOT / "slurm" / "Dockerfile").read_text()
    assert re.search(r"^FROM debian:trixie-slim@sha256:[0-9a-f]{64}$", df, re.MULTILINE)
    for pkg in ("slurmctld", "slurmd", "slurm-client"):
        assert f"{pkg}={slurm.SLURM_PACKAGE}" in df
    assert slurm.SLURM_PACKAGE.startswith(slurm.SLURM_VERSION + "-") and slurm.SLURM_VERSION == "24.11.5"
    assert re.search(r"munge=\S+", df)
    compose = (ROOT / "slurm" / "docker-compose.yml").read_text()
    assert compose.count(f"image: {slurm.IMAGE}") == 4 and slurm.IMAGE.startswith(f"gcs-slurm:{slurm.SLURM_VERSION}")
    for n in slurm.slurm_nodes():
        assert f'command: ["node", "{n.name}", "{n.gpus}"]' in compose
    assert f"container_name: {slurm.CONTROLLER}" in compose
    make = (ROOT / "Makefile").read_text()
    assert f"SLURM_IMAGE := {slurm.IMAGE}" in make
    ep = (ROOT / "slurm" / "entrypoint.sh").read_text()
    assert "/shared/munge.key" in ep and "munge.key" not in df, "the munge key is made at start-up, never baked in"


# ---------- the converter ----------


@pytest.mark.parametrize(("duration", "want"), [(300, 1), (1350, 1), (1360, 2), (1800, 2), (3150, 2), (3160, 3)])
def test_time_limit_is_whole_minutes_with_a_margin(duration, want):
    # ceil((duration / 30 + 15) / 60): 1350 s -> 45 + 15 = 60 s -> 1 min; 1360 s -> 60.33 s -> 2 min
    assert slurm.time_limit_min(duration, SPEEDUP) == want


def test_converter_maps_every_trace_field_to_sbatch():
    args = slurm.sbatch_args(tj("j013-train", "train", 4, 2, 1980.2, 1110), SPEEDUP)
    opts = dict(a[2:].split("=", 1) for a in args)  # 1110 / 30 + 15 = 52 s -> 1 min
    assert opts == {
        "job-name": "j013-train", "partition": "training", "ntasks": "2", "gpus-per-task": "4",
        "cpus-per-task": "1", "time": "1", "output": "/dev/null",
        "wrap": "cut -d' ' -f1 /proc/uptime > /shared/ev/$SLURM_JOB_ID.start; sleep 37.000; "
                "cut -d' ' -f1 /proc/uptime > /shared/ev/$SLURM_JOB_ID.end"}
    exp = dict(a[2:].split("=", 1) for a in slurm.sbatch_args(tj("j002-exp", "exp", 2, 1, 0, 640), SPEEDUP))
    assert (exp["partition"], exp["ntasks"], exp["gpus-per-task"], exp["time"]) == ("experiments", "1", "2", "1")
    assert "sleep 21.333;" in exp["wrap"]


def test_converter_refuses_a_priority_its_partition_cannot_carry():
    bad = TraceJob(**{**tj("j1-train", "train", 1, 1, 0, 60).to_dict(), "priority": 7})
    with pytest.raises(slurm.SlurmError, match="priority 7"):
        slurm.sbatch_args(bad, SPEEDUP)
    unknown = TraceJob(**{**tj("j1-train", "train", 1, 1, 0, 60).to_dict(), "queue": "nope"})
    with pytest.raises(slurm.SlurmError, match="nope"):
        slurm.sbatch_args(unknown, SPEEDUP)


def test_plan_submits_at_compressed_times():
    t = traces.make_trace("t", [tj("a-train", "train", 1, 2, 30, 300), tj("b-exp", "exp", 1, 1, 90, 300)],
                          seed=-1, generator="t", params={})
    p = slurm.make_plan(t, SPEEDUP, poll_s=0.05)
    assert [(j["job_id"], j["at"]) for j in p["jobs"]] == [("a-train", 1.0), ("b-exp", 3.0)]
    assert p["jobs"][0]["args"] == slurm.sbatch_args(t.jobs[0], SPEEDUP)
    assert p["poll_s"] == 0.05 and p["ev_dir"] == "/shared/ev" and p["timeout_s"] > 3 + 20
    assert slurm.make_plan(t, SPEEDUP)["poll_s"] == 0.05, "D-13: the agent polls every 0.05 s by default"


# ---------- parsing ----------


@pytest.mark.parametrize(("text", "want"), [
    ("c1", ["c1"]), ("c[1-2]", ["c1", "c2"]), ("c[1,3]", ["c1", "c3"]), ("c1,c3", ["c1", "c3"]),
    ("c[1-3]", ["c1", "c2", "c3"]), ("c[1-2],c3", ["c1", "c2", "c3"])])
def test_hostlists_expand(text, want):
    assert slurm.expand_hostlist(text) == want


def test_allocation_is_read_from_scontrol_detail():
    detail = ["   NumNodes=2 NumCPUs=2 NumTasks=2 CPUs/Task=1 ReqB:S:C:T=0:0:*:*",
              "   JOB_GRES=gpu:8",
              "     Nodes=c[1-2] CPU_IDs=15 Mem=0 GRES=gpu:4(IDX:0-3)",
              "     Nodes=c3 CPU_IDs=0-1 Mem=0 GRES=gpu:2(IDX:0,3)"]
    assert slurm.parse_alloc(detail) == [("c1", 4), ("c2", 4), ("c3", 2)]
    assert slurm.parse_alloc(["     Nodes=c3 CPU_IDs=0 Mem=0 GRES=gpu:simulated:2(IDX:4-5)"]) == [("c3", 2)]
    # some SLURM releases print the GPUs only as indices, with no count before them
    assert slurm.parse_alloc(["     Nodes=c1 CPU_IDs=0 Mem=0 GRES=gpu(IDX:0-1,3)"]) == [("c1", 3)]
    assert slurm.parse_alloc(["   NumNodes=1 NumCPUs=1"]) == []


def test_virtual_pods_follow_the_per_node_allocation():
    j = tj("g-train", "train", 2, 3, 0, 60)
    assert slurm.virtual_pods(j, [("c1", 4), ("c3", 2)]) == [("g-train-0", "c1"), ("g-train-1", "c1"),
                                                            ("g-train-2", "c3")]
    with pytest.raises(slurm.SlurmError, match="g-train"):
        slurm.virtual_pods(j, [("c1", 4)])          # 2 of 3 tasks: not the whole gang
    with pytest.raises(slurm.SlurmError, match="g-train"):
        slurm.virtual_pods(j, [("c1", 3), ("c3", 3)])  # not a multiple of gpus_per_pod


# ---------- observations -> events -> metrics ----------

# Hand-made observations, real seconds (speedup 30 -> trace seconds x30). Jobs:
#   g-train: gang 2 x 2 GPUs, submitted at 0, placed at 1 across c1 and c2 (one task each), script 1.1..11.1,
#            done at 11.3.
#   x-exp:   1 x 8 GPUs, submitted at 2, pending (Resources) until 4 (the same reason is seen twice and recorded
#            once), placed on c3, script 4.1..6.1, done at 6.2.
OBS = [
    {"type": "clock", "boottime": 5000.0, "realtime": 1.7e9},
    {"t": 0.0, "type": "submit", "job_id": "g-train"},
    {"t": 0.02, "type": "sbatch", "job_id": "g-train", "slurm_id": "7"},
    {"t": 0.05, "type": "state", "job_id": "g-train", "slurm_id": "7", "state": "PENDING", "reason": "None"},
    {"t": 1.0, "type": "state", "job_id": "g-train", "slurm_id": "7", "state": "RUNNING", "reason": "None"},
    {"t": 1.0, "type": "alloc", "job_id": "g-train", "slurm_id": "7",
     "detail": ["     Nodes=c[1-2] CPU_IDs=0 Mem=0 GRES=gpu:2(IDX:0-1)"]},
    {"t": 2.0, "type": "submit", "job_id": "x-exp"},
    {"t": 2.02, "type": "sbatch", "job_id": "x-exp", "slurm_id": "8"},
    {"t": 2.05, "type": "state", "job_id": "x-exp", "slurm_id": "8", "state": "PENDING", "reason": "Resources"},
    {"t": 3.0, "type": "state", "job_id": "x-exp", "slurm_id": "8", "state": "PENDING", "reason": "Resources"},
    {"t": 4.0, "type": "state", "job_id": "x-exp", "slurm_id": "8", "state": "RUNNING", "reason": "None"},
    {"t": 4.0, "type": "alloc", "job_id": "x-exp", "slurm_id": "8",
     "detail": ["     Nodes=c3 CPU_IDs=0 Mem=0 GRES=gpu:8(IDX:0-7)"]},
    {"t": 6.15, "type": "state", "job_id": "x-exp", "slurm_id": "8", "state": "COMPLETING", "reason": "None"},
    {"t": 6.2, "type": "state", "job_id": "x-exp", "slurm_id": "8", "state": "COMPLETED", "reason": "None"},
    {"t": 11.3, "type": "state", "job_id": "g-train", "slurm_id": "7", "state": "COMPLETED", "reason": "None"},
    {"type": "script", "job_id": "g-train", "slurm_id": "7", "start": 1.1, "end": 11.1},
    {"type": "script", "job_id": "x-exp", "slurm_id": "8", "start": 4.1, "end": 6.1},
    {"type": "done", "timed_out": False, "wall_s": 11.4, "polls": 200, "poll_p50_s": 0.012},
]
OBS_TRACE = traces.make_trace("t", [tj("g-train", "train", 2, 2, 0, 300), tj("x-exp", "exp", 8, 1, 60, 60)],
                              seed=-1, generator="t", params={})


def test_slurm_events_follow_the_n21_formulas():
    """Logical: observations become N2.1 events (one virtual pod per task, all bound at once), and the N2.1
    formulas give hand-computed waits, JCTs, utilisation, fragmentation, makespan and zero partial-gang waste."""
    conv = slurm.to_events(OBS, OBS_TRACE, SPEEDUP)
    ev = [(e["t_s"], e["job_id"], e["pod"], e["event"], e["node"], e["gpus"], e["detail"]) for e in conv.events]
    assert ev == [
        (0.0, "g-train", None, "submit", None, 4, None),
        (0.6, "g-train", "g-train-0", "created", None, 2, None),
        (0.6, "g-train", "g-train-1", "created", None, 2, None),
        (30.0, "g-train", "g-train-0", "scheduled", "c1", 2, None),
        (30.0, "g-train", "g-train-1", "scheduled", "c2", 2, None),
        (33.0, "g-train", "g-train-0", "started", "c1", 2, None),
        (33.0, "g-train", "g-train-1", "started", "c2", 2, None),
        (60.0, "x-exp", None, "submit", None, 8, None),
        (60.6, "x-exp", "x-exp-0", "created", None, 8, None),
        (61.5, "x-exp", "x-exp-0", "pending", None, 8, "Resources"),
        (120.0, "x-exp", "x-exp-0", "scheduled", "c3", 8, None),
        (123.0, "x-exp", "x-exp-0", "started", "c3", 8, None),
        (186.0, "x-exp", "x-exp-0", "finished", "c3", 8, None),
        (339.0, "g-train", "g-train-0", "finished", "c1", 2, None),
        (339.0, "g-train", "g-train-1", "finished", "c2", 2, None),
    ]
    assert all(e["t_s"] == pytest.approx(e["t_real_s"] * SPEEDUP) for e in conv.events)
    assert conv.timed_out is False and conv.wall_s == 11.4 and conv.polls == 200 and conv.poll_p50_s == 0.012
    assert conv.slurm_ids == {"g-train": "7", "x-exp": "8"}
    assert conv.realtime_t0 == 1.7e9
    d = metrics.derive(conv.events, list(OBS_TRACE.jobs), CAP)
    s = d.summary
    # wait: g 30 - 0 = 30; x 120 - 60 = 60. JCT: g 339; x 186 - 60 = 126.
    jobs = {r["job_id"]: r for r in d.jobs}
    assert (jobs["g-train"]["wait_s"], jobs["x-exp"]["wait_s"]) == (30.0, 60.0)
    assert (jobs["g-train"]["jct_s"], jobs["x-exp"]["jct_s"]) == (339.0, 126.0)
    assert s["wait_p50_s"] == 45.0 and s["wait_p95_s"] == 58.5 and s["wait_p95_s_train"] == 30.0
    # makespan 339 s over 16 GPUs; GPU-s = 4 x 309 + 8 x 66 = 1764 -> 1764 / 5424
    assert s["makespan_s"] == 339.0 and s["utilisation"] == round(1764 / (16 * 339), 6)
    assert s["partial_gang_gpu_h"] == 0.0 and s["partial_gang_jobs"] == 0
    # fragmentation: free (4,4,8) -> f = 1 - 8/16 = 0.5 on [0,30); (2,2,8) -> 1 - 8/12 on [30,120);
    # (2,2,0) -> 1 - 2/4 on [120,186); (2,2,8) -> 1/3 on [186,339)
    frag = (0.5 * 30 + (1 / 3) * 90 + 0.5 * 66 + (1 / 3) * 153) / 339
    assert s["fragmentation_mean"] == round(frag, 6)
    assert s["frag_blocked_s"] == 0.0     # the largest free block (8) always fits x: never blocked by fragmentation
    assert s["start_overhead_p50_s"] == 3.0 and s["submit_lag_max_s"] == 0.0


def test_events_refuse_a_job_without_its_allocation_or_end():
    no_alloc = [o for o in OBS if o["type"] != "alloc" or o["job_id"] != "x-exp"]
    with pytest.raises(slurm.SlurmError, match="x-exp"):
        slurm.to_events(no_alloc, OBS_TRACE, SPEEDUP)
    failed = [({**o, "state": "TIMEOUT"} if o.get("state") == "COMPLETED" and o["job_id"] == "x-exp" else o)
              for o in OBS]
    ev = slurm.to_events(failed, OBS_TRACE, SPEEDUP).events
    assert [(e["event"], e["detail"]) for e in ev if e["job_id"] == "x-exp"][-1] == ("failed", "TIMEOUT")
    unended = [o for o in OBS if not (o.get("state") == "COMPLETED" and o["job_id"] == "x-exp")]
    ev = slurm.to_events(unended, OBS_TRACE, SPEEDUP).events
    assert not [e for e in ev if e["job_id"] == "x-exp" and e["event"] in metrics.END_EVENTS]


# ---------- the agent against a fake SLURM ----------


def run_agent(trace, fake, poll_s=0.05):
    plan = slurm.make_plan(trace, SPEEDUP, poll_s=poll_s)
    out = []
    slurm_agent.run(plan, run_cmd=fake.run, clock=fake.clock, sleep=fake.sleep, read_text=fake.read_text,
                    realtime=lambda: 1.7e9, emit=out.append)
    return plan, out


TRACE = traces.make_trace("t", [
    tj("j1-train", "train", 8, 1, 0, 300),        # fills c3
    tj("j2-train", "train", 4, 2, 15, 150),       # fills c1 + c2
    tj("j3-exp", "exp", 2, 1, 30, 90),            # must wait for a node
    tj("j4-train", "train", 1, 2, 45, 60, team="research-b"),
], seed=-1, generator="t", params={})


def test_slurm_replay_submits_trace_jobs_at_compressed_times_and_collects_their_events():
    """Contract: the agent submits each converted job at submit_s / speedup, polls SLURM until every job has
    ended, and its observations become one event per virtual pod per transition, with the gang bound at once,
    the pending reason kept, scripts stamped on the shared clock and finished only after COMPLETING."""
    fake = FakeSlurm(CAP)
    plan, obs = run_agent(TRACE, fake)
    sb = [(t, a) for t, a in fake.calls if a[0] == "sbatch"]
    t0 = obs[0]["boottime"]
    assert [round(t - t0, 2) for t, _ in sb] == [0.0, 0.5, 1.0, 1.5], "submit at submit_s / speedup"
    assert [a[1:] for _, a in sb] == [["--parsable", *j["args"]] for j in plan["jobs"]]
    assert obs[-1]["type"] == "done" and obs[-1]["timed_out"] is False and obs[-1]["polls"] > 10
    assert obs[-1]["poll_p50_s"] == pytest.approx(fake.cmd_cost), "median squeue call time, on the agent's clock"
    squeues = [a for _, a in fake.calls if a[0] == "squeue"]
    assert all(a[a.index("-t") + 1] == "all" for a in squeues), "finished jobs drop out of a plain squeue"
    conv = slurm.to_events(obs, TRACE, SPEEDUP)
    by = {}
    for e in conv.events:
        by.setdefault((e["job_id"], e["pod"]), []).append(e)
    submits = {j: es[0]["t_s"] for (j, p), es in by.items() if p is None}
    assert submits == pytest.approx({"j1-train": 0.0, "j2-train": 15.0, "j3-exp": 30.0, "j4-train": 45.0}, abs=0.5)
    pods = {k: {e["event"]: e for e in es} for k, es in by.items() if k[1] is not None}
    assert sorted(pods) == [("j1-train", "j1-train-0"), ("j2-train", "j2-train-0"), ("j2-train", "j2-train-1"),
                            ("j3-exp", "j3-exp-0"), ("j4-train", "j4-train-0"), ("j4-train", "j4-train-1")]
    for (job, _), ev in pods.items():
        assert {"created", "scheduled", "started", "finished"} <= set(ev), job
        order = [ev[k]["t_real_s"] for k in ("created", "pending", "scheduled", "finished") if k in ev]
        assert order == sorted(order), job
        dur = next(j.duration_s for j in TRACE.jobs if j.job_id == job)
        assert ev["finished"]["t_s"] - ev["started"]["t_s"] >= dur, "finished only after the script ends"
        assert ev["finished"]["t_s"] - ev["started"]["t_s"] == pytest.approx(dur + 0.1 * SPEEDUP, abs=2.5)
        assert ev["started"]["t_s"] - ev["scheduled"]["t_s"] == pytest.approx(0.05 * SPEEDUP, abs=2.0)
    assert pods[("j1-train", "j1-train-0")]["scheduled"]["node"] == "c3"
    assert {pods[("j2-train", f"j2-train-{i}")]["scheduled"]["node"] for i in (0, 1)} == {"c1", "c2"}
    g = [pods[("j4-train", f"j4-train-{i}")]["scheduled"]["t_s"] for i in (0, 1)]
    assert g[0] == g[1], "SLURM allocates the whole gang at once"
    # j3 first waits for GPUs, then behind the higher-priority j4 (strict priority order in the fake)
    assert [e["detail"] for e in by[("j3-exp", "j3-exp-0")] if e["event"] == "pending"] == ["Resources", "Priority"]
    j3_bound = pods[("j3-exp", "j3-exp-0")]["scheduled"]["t_s"]
    first_free = min(pods[("j2-train", "j2-train-0")]["finished"]["t_s"], pods[("j1-train", "j1-train-0")]
                     ["finished"]["t_s"])
    assert first_free <= j3_bound <= first_free + 0.25 * SPEEDUP + 2, "j3 starts at the first pass after GPUs free"
    s = metrics.derive(conv.events, list(TRACE.jobs), CAP).summary
    assert s["n_completed"] == 4 and s["partial_gang_gpu_h"] == 0.0


def test_agent_stops_at_its_timeout_and_says_so():
    fake = FakeSlurm({"c1": 1, "c2": 1, "c3": 1})     # an 8-GPU job can never start
    t = traces.make_trace("t", [tj("j1-train", "train", 8, 1, 0, 60)], seed=-1, generator="t", params={})
    plan = {**slurm.make_plan(t, SPEEDUP, poll_s=0.5), "timeout_s": 5.0}
    out = []
    slurm_agent.run(plan, run_cmd=fake.run, clock=fake.clock, sleep=fake.sleep, read_text=fake.read_text,
                    realtime=lambda: 0.0, emit=out.append)
    assert out[-1]["type"] == "done" and out[-1]["timed_out"] is True
    assert fake.clock() - out[0]["boottime"] < 7


def test_agent_only_follows_the_jobs_it_submitted():
    fake = FakeSlurm(CAP)
    fake.run(["sbatch", "--parsable", "--job-name=old", "--partition=training", "--ntasks=1",
              "--gpus-per-task=1", "--time=1", "--wrap=sleep 1000"])          # a leftover job from elsewhere
    _, obs = run_agent(TRACE, fake)
    assert {o["job_id"] for o in obs if "job_id" in o} == {j.job_id for j in TRACE.jobs}
    squeues = [a for _, a in fake.calls if a[0] == "squeue"]
    assert squeues and all("100" not in a[a.index("-j") + 1].split(",") for a in squeues)


def test_fake_squeue_hides_finished_jobs_unless_asked_for_all_states():
    fake = FakeSlurm(CAP)
    sid = fake.run(["sbatch", "--parsable", "--job-name=a", "--partition=training", "--ntasks=1",
                    "--gpus-per-task=1", "--time=1", "--wrap=sleep 1"]).strip()
    fake.advance(5)
    assert fake.jobs[sid]["state"] == "COMPLETED"
    assert fake.run(["squeue", "-h", "-j", sid, "-o", "%A|%T|%r"]) == ""
    assert fake.run(["squeue", "-h", "-t", "all", "-j", sid, "-o", "%A|%T|%r"]) == f"{sid}|COMPLETED|None\n"


def test_agent_is_standard_library_only():
    """It runs in the controller container, which has python3 and nothing else."""
    src = (ROOT / "src" / "gcs" / "slurm_agent.py").read_text()
    imports = set(re.findall(r"^\s*(?:from|import) ([a-zA-Z_][\w.]*)", src, re.MULTILINE))
    assert imports <= {"__future__", "json", "sys", "time", "subprocess", "statistics", "pathlib"}, imports


# ---------- the run record and the writer ----------


def slurm_run(trace, conv, run_id="slurm-backfill-t-s-r0", **over):
    run = slurm.run_record(run_id=run_id, set_id="s", repeat=0, trace=trace, trace_sha256="0" * 64,
                           speedup=SPEEDUP, capacities=CAP, image_id="sha256:" + "1" * 64,
                           provenance={"git_sha": "a", "git_dirty": False, "prereg_sha": "p",
                                       "started_at": "2026-12-06T00:00:00Z", "slurm_version": "slurm 24.11.5"},
                           conv=conv, jobcomp_max_dev_s=0.4)
    run.update(over)
    return run


def write_slurm(tmp_path, **over):
    fake = FakeSlurm(CAP)
    _, obs = run_agent(TRACE, fake)
    conv = slurm.to_events(obs, TRACE, SPEEDUP)
    run = slurm_run(TRACE, conv, **over)
    return collect.write_run(tmp_path, run, conv.events, TRACE, CAP)


def test_every_slurm_result_says_slurm_synthetic_and_simulated(tmp_path):
    """Safety: a SLURM run is tagged scheduler: slurm, simulated: true and synthetic: true in run.json and on
    every row the writer derives; the writer refuses a run that drops the tag or a flag or whose note does not
    say SLURM, SIMULATED and SYNTHETIC; every committed SLURM result carries all three."""
    d = write_slurm(tmp_path / "ok")
    run = json.loads((d / "run.json").read_text())
    slurm.write_jobcomp(d, run, slurm.parse_jobcomp(
        "JobId=100 Name=j1-train JobState=COMPLETED Partition=training NodeList=c3 StartTime=2026-12-06T00:00:01 "
        "EndTime=2026-12-06T00:00:11 SubmitTime=2026-12-06T00:00:00\n"))
    assert sorted(p.name for p in d.iterdir()) == ["events.jsonl", "jobcomp.jsonl", "jobs.jsonl", "nodes.jsonl",
                                                   "run.json", "summary.json"]
    for f in sorted(d.iterdir()):
        rows = [json.loads(ln) for ln in f.read_text().splitlines()] if f.suffix == ".jsonl" else \
            [json.loads(f.read_text())]
        assert rows and all(r["scheduler"] == "slurm" and r["simulated"] is True and r["synthetic"] is True
                            for r in rows), f.name
    run = json.loads((d / "run.json").read_text())
    assert all(w in run["note"] for w in ("SLURM", "SIMULATED", "SYNTHETIC"))
    for i, bad in enumerate(({"scheduler": "kubernetes"}, {"simulated": False}, {"synthetic": False},
                             {"note": "SIMULATED SYNTHETIC"}, {"policy": "default"})):
        with pytest.raises(collect.CollectError, match="slurm|SLURM|simulated|synthetic|fields"):
            write_slurm(tmp_path / f"bad{i}", **bad)
    committed = [p.parent for p in (ROOT / "results" / "raw").glob("*/run.json")
                 if json.loads(p.read_text()).get("scheduler") == "slurm"]
    assert len(committed) >= 3, "three SLURM repeats are committed"
    for rd in committed:
        for f in sorted(rd.iterdir()):
            rows = [json.loads(ln) for ln in f.read_text().splitlines()] if f.suffix == ".jsonl" else \
                [json.loads(f.read_text())]
            assert rows and all(r["scheduler"] == "slurm" and r["simulated"] is True and r["synthetic"] is True
                                for r in rows), f
    for p in (ROOT / "results" / "summaries").glob("slurm-*.json"):
        s = json.loads(p.read_text())
        assert s["scheduler"] == "slurm" and s["simulated"] is True and s["synthetic"] is True
        assert "SLURM" in s["note"] and "SIMULATED" in s["note"]


def test_slurm_runs_re_derive_through_the_n21_report(tmp_path):
    d = write_slurm(tmp_path)
    tdir = traces.write_trace(TRACE, tmp_path / "traces" / "t")
    run = json.loads((d / "run.json").read_text())
    run["trace_sha256"] = traces.sha256_file(tdir / "jobs.jsonl")
    (d / "run.json").write_text(json.dumps(run, indent=2, sort_keys=True) + "\n")
    m = collect.report(tmp_path, tmp_path / "traces")
    assert m["runs"] == [run["run_id"]]
    s = json.loads((tmp_path / "summaries" / "slurm-backfill-t-s.json").read_text())
    assert s["scheduler"] == "slurm" and s["policy"] == "slurm-backfill"
    lines = (d / "events.jsonl").read_text().splitlines()
    lines[0] = lines[0].replace('"scheduler": "slurm"', '"scheduler": "kubernetes"')
    (d / "events.jsonl").write_text("\n".join(lines) + "\n")
    with pytest.raises(collect.CollectError, match="events.jsonl"):
        collect.report(tmp_path, tmp_path / "traces")


def test_jobcomp_records_are_parsed_and_checked_against_the_polled_times():
    line = ("JobId=8 UserId=root(0) GroupId=root(0) Name=x-exp JobState=COMPLETED Partition=experiments "
            "TimeLimit=1 StartTime=2023-11-14T22:13:24 EndTime=2023-11-14T22:13:26 NodeList=c3 NodeCnt=1 "
            "ProcCnt=1 WorkDir=/ ReservationName= Tres=cpu=1,mem=1M,node=1,billing=1 Account= QOS= WcKey= "
            "Cluster=unknown SubmitTime=2023-11-14T22:13:22 EligibleTime=2023-11-14T22:13:22 ExitCode=0:0 ")
    [r] = slurm.parse_jobcomp(line + "\n")
    assert (r["slurm_id"], r["job_id"], r["state"], r["nodes"]) == ("8", "x-exp", "COMPLETED", "c3")
    assert r["start_epoch"] == 1700000004 and r["end_epoch"] == 1700000006 and r["submit_epoch"] == 1700000002
    # agent t0 realtime 1700000000.0: polled start at t=4.0 -> 1700000004.0; end 6.2 -> 1700000006.2
    conv = slurm.to_events([{**o, "realtime": 1700000000.0} if o["type"] == "clock" else o for o in OBS],
                           OBS_TRACE, SPEEDUP)
    g = {**r, "slurm_id": "7", "job_id": "g-train", "start_epoch": 1700000001, "end_epoch": 1700000011}
    dev = slurm.jobcomp_deviation([g, r], conv)       # g-train: polled 1.0 and 11.3 -> 0.3; x-exp: 0.2
    assert dev == pytest.approx(0.3)
    late = {**r, "start_epoch": 1700000009}
    assert slurm.jobcomp_deviation([g, late], conv) == pytest.approx(5.0)
    assert math.isinf(slurm.jobcomp_deviation([g, {**r, "slurm_id": "99"}], conv)), "a record of no polled job"
    assert math.isinf(slurm.jobcomp_deviation([r], conv)), "a polled job without a record"
    assert math.isinf(slurm.jobcomp_deviation([g, r, r], conv)), "a job recorded twice"
    assert math.isinf(slurm.jobcomp_deviation([], conv))


def test_slurm_live_tests_live_outside_the_default_suite():
    it = ROOT / "tests_integration_slurm"
    assert sorted(p.name for p in it.glob("test_*.py")) == ["test_n41_slurm_live.py"]
    text = (it / "test_n41_slurm_live.py").read_text()
    assert not re.search(r"pytest\.(skip|importorskip|xfail)|mark\.(skip|skipif|xfail)", text)
    make = (ROOT / "Makefile").read_text()
    assert ("test-integration-slurm:\n\tPYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml "
            "-o addopts= tests_integration_slurm") in make
