"""N4.1: `gcs.slurm.run_set` guards (prereg, GPU mix, idle cluster, jobcomp coverage) and the run it writes, against
a stub cluster that runs the real agent on the fake SLURM (no Docker)."""
import json
from pathlib import Path

import pytest
from n41_fake_slurm import FakeSlurm

from gcs import collect, slurm, slurm_agent, traces
from gcs.traces import TraceJob

ROOT = Path(__file__).resolve().parents[1]
CAP = {n.name: n.gpus for n in slurm.slurm_nodes()}
EPOCH = 1_700_000_000.0
PROV = {"git_sha": "a", "git_dirty": False, "prereg_sha": "p", "started_at": "2026-12-06T00:00:00Z",
        "slurm_version": "slurm-wlm 24.11.5", "host_loadavg": "1.00 2.00 3.00"}


def tj(job_id, kind, gpus_per_pod, gang, submit, duration):
    queue, prio = {"train": ("training", 100), "exp": ("experiments", 10)}[kind]
    return TraceJob(job_id=job_id, kind=kind, team="research-a", queue=queue, priority=prio,
                    gpus_per_pod=gpus_per_pod, gang_size=gang, submit_s=float(submit), duration_s=float(duration),
                    service_ms=None, source="synthetic", source_ref=None, synthetic=True, simulated=True)


TRACE = traces.make_trace("t", [tj("j1-train", "train", 8, 1, 0, 120), tj("j2-exp", "exp", 2, 2, 15, 60)],
                          seed=-1, generator="t", params={})


class StubCluster:
    """The five calls run_set makes, answered by the real agent on a fresh FakeSlurm per repeat."""

    def __init__(self, caps=None, busy=(0,), jobcomp="all"):
        self.caps = dict(CAP if caps is None else caps)
        self.busy_seq = list(busy)
        self.mode = jobcomp
        self.calls: list[str] = []
        self.fake = FakeSlurm(CAP)

    def capacities(self):
        self.calls.append("capacities")
        return dict(self.caps)

    def busy(self):
        self.calls.append("busy")
        return self.busy_seq.pop(0) if len(self.busy_seq) > 1 else self.busy_seq[0]

    def image_id(self):
        return "sha256:" + "1" * 64

    def clear_stamps(self):
        self.calls.append("clear_stamps")

    def run_agent(self, plan):
        self.calls.append("run_agent")
        self.plans = [*getattr(self, "plans", []), plan]
        self.fake = FakeSlurm(CAP)
        out = []
        slurm_agent.run(plan, run_cmd=self.fake.run, clock=self.fake.clock, sleep=self.fake.sleep,
                        read_text=self.fake.read_text, realtime=lambda: EPOCH + self.fake.clock(), emit=out.append)
        return out

    def jobcomp(self, slurm_ids):
        self.calls.append("jobcomp")
        rows = [{"slurm_id": j["id"], "job_id": j["name"], "state": "COMPLETED", "partition": j["partition"],
                 "nodes": ",".join(n for n, _ in j["alloc"]), "submit_epoch": int(EPOCH + j["submitted"]),
                 "start_epoch": int(EPOCH + j["began"]), "end_epoch": int(EPOCH + j["ends"])}
                for j in self.fake.jobs.values() if j["id"] in slurm_ids]
        return {"all": rows, "none": [], "one short": rows[1:]}[self.mode]


def run_set(api, tmp_path, repeats=1, root=ROOT):
    return slurm.run_set(api, TRACE, trace_sha256="0" * 64, speedup=30.0, repeats=repeats,
                         results_dir=tmp_path / "results", root=root, provenance=PROV, set_id="s")


def written(tmp_path):
    raw = tmp_path / "results" / "raw"
    return sorted(p.name for p in raw.iterdir()) if raw.exists() else []


def test_run_set_writes_tagged_runs_and_keeps_the_agent_clock(tmp_path):
    api = StubCluster()
    dirs = run_set(api, tmp_path, repeats=2)
    assert [d.name for d in dirs] == ["slurm-backfill-t-s-r0", "slurm-backfill-t-s-r1"]
    assert api.calls.count("busy") == 2 and api.calls.count("clear_stamps") == 2, "checked before every repeat"
    assert [p["poll_s"] for p in api.plans] == [0.05, 0.05], "D-13: the agent polls every 0.05 s"
    for d in dirs:
        run = json.loads((d / "run.json").read_text())
        assert run["scheduler"] == "slurm" and run["simulated"] is True and run["host_loadavg"] == "1.00 2.00 3.00"
        assert run["realtime_t0"] > EPOCH, "the agent's wall-clock start is stored"
        assert 0 <= run["jobcomp_max_dev_s"] < 1.5
        assert slurm.jobcomp_deviation_from_run(d) == pytest.approx(run["jobcomp_max_dev_s"], abs=1e-3)
        assert len(slurm.read_jobcomp(d)) == 2
        collect.read_run(d)
    assert (tmp_path / "results" / "summaries" / "slurm-backfill-t-s.json").exists()


def test_committed_runs_without_the_agent_clock_cannot_recompute_jobcomp():
    d = next(p for p in sorted((ROOT / "results" / "raw").iterdir()) if p.name.startswith("slurm-backfill"))
    assert "realtime_t0" not in json.loads((d / "run.json").read_text())
    assert slurm.jobcomp_deviation_from_run(d) is None


def test_run_set_refuses_before_touching_the_cluster_without_prereg(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "prereg.md").write_text("- p95 wait falls by ___ with gang scheduling.\n")

    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"the cluster was touched ({name}) before the prereg check")

    with pytest.raises(slurm.SlurmError, match="prereg"):
        run_set(Untouchable(), tmp_path, root=tmp_path)
    assert written(tmp_path) == []


def test_run_set_refuses_a_cluster_whose_gpus_differ_from_the_mix(tmp_path):
    api = StubCluster(caps={**CAP, "c3": 4})
    with pytest.raises(slurm.SlurmError, match="advertises"):
        run_set(api, tmp_path)
    assert "run_agent" not in api.calls and written(tmp_path) == []


def test_run_set_refuses_a_busy_cluster_before_any_repeat(tmp_path):
    api = StubCluster(busy=(2,))
    with pytest.raises(slurm.SlurmError, match="idle"):
        run_set(api, tmp_path)
    assert "run_agent" not in api.calls and written(tmp_path) == []


def test_run_set_checks_the_cluster_is_idle_again_before_each_later_repeat(tmp_path):
    api = StubCluster(busy=(0, 3))
    with pytest.raises(slurm.SlurmError, match="before repeat 1"):
        run_set(api, tmp_path, repeats=2)
    assert api.calls.count("run_agent") == 1 and written(tmp_path) == ["slurm-backfill-t-s-r0"]


@pytest.mark.parametrize("mode", ["none", "one short"])
def test_run_set_refuses_a_run_whose_jobcomp_records_do_not_cover_its_jobs(tmp_path, mode):
    api = StubCluster(jobcomp=mode)
    with pytest.raises(slurm.SlurmError, match="do not cover"):
        run_set(api, tmp_path)
    assert written(tmp_path) == []
