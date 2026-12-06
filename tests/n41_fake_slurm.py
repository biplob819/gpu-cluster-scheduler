"""A stand-in for SLURM inside the controller container, on a fake clock (test helper, not a test module).

It answers the three commands `gcs.slurm_agent` runs (`sbatch --parsable`, `squeue`, `scontrol show job -d`; like
the real squeue it lists finished jobs only with `-t all`) and
runs a tiny all-or-nothing scheduler: at each scheduling pass (every `sched_every` fake seconds) pending jobs are
taken in priority order (partition factor, then submit order) and each is placed only if all its tasks fit at
once, first fit by node name. A started job writes the batch script's `/proc/uptime` stamps to the fake shared
folder (start `start_delay` after the allocation, end after the `sleep` from the --wrap script), then spends
`complete_s` in COMPLETING before it shows COMPLETED. Clock values are CLOCK_BOOTTIME-like seconds, the same clock
the stamps use.
"""
from __future__ import annotations

import re

PRIORITY = {"training": 100, "experiments": 10, "inference": 1000}
LISTED = ("PENDING", "RUNNING", "COMPLETING")      # what squeue shows without `-t all`


class FakeSlurm:
    def __init__(self, capacities: dict[str, int], start: float = 5000.0, sched_every: float = 0.25,
                 start_delay: float = 0.05, complete_s: float = 0.1, cmd_cost: float = 0.01):
        self.caps = dict(capacities)
        self.t = start
        self.sched_every = sched_every
        self.next_sched = start
        self.start_delay = start_delay
        self.complete_s = complete_s
        self.cmd_cost = cmd_cost
        self.jobs: dict[str, dict] = {}
        self.files: dict[str, str] = {}
        self.calls: list[tuple[float, list[str]]] = []
        self.next_id = 100

    # --- clock ---
    def clock(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.advance(max(s, 0.0))

    def advance(self, s: float) -> None:
        end = self.t + s
        while self.next_sched <= end:
            self.t = max(self.t, self.next_sched)
            self._tick()
            self.next_sched += self.sched_every
        self.t = end
        self._tick(schedule=False)

    def free(self) -> dict[str, int]:
        f = dict(self.caps)
        for j in self.jobs.values():
            if j["state"] in ("RUNNING", "COMPLETING"):
                for n, g in j["alloc"]:
                    f[n] -= g
        return f

    def _tick(self, schedule: bool = True) -> None:
        for j in self.jobs.values():
            if j["state"] == "RUNNING" and self.t >= j["ends"]:
                j["state"] = "COMPLETING"
                self.files[f"/shared/ev/{j['id']}.end"] = f"{j['ends']:.2f}\n"
            if j["state"] == "COMPLETING" and self.t >= j["ends"] + self.complete_s:
                j["state"] = "COMPLETED"
        if not schedule:
            return
        pending = sorted((j for j in self.jobs.values() if j["state"] == "PENDING"),
                         key=lambda j: (-PRIORITY[j["partition"]], int(j["id"])))
        blocked = False
        for j in pending:
            free = self.free()
            alloc, need = [], j["ntasks"]
            for n in sorted(free):
                k = min(need, free[n] // j["gpt"])
                if k:
                    alloc.append((n, k * j["gpt"]))
                    need -= k
            if need == 0 and not blocked:
                j.update(state="RUNNING", reason="None", alloc=alloc, began=self.t)
                j["ends"] = self.t + self.start_delay + j["sleep"]
                self.files[f"/shared/ev/{j['id']}.start"] = f"{self.t + self.start_delay:.2f}\n"
            else:
                j["reason"] = "Priority" if blocked else "Resources"
                blocked = True    # strict priority order: nothing jumps a blocked job

    # --- the commands the agent runs ---
    def run(self, args: list[str]) -> str:
        self.calls.append((self.t, list(args)))
        self.advance(self.cmd_cost)
        if args[0] == "sbatch":
            opts = dict(a[2:].split("=", 1) for a in args if a.startswith("--") and "=" in a)
            sleep = float(re.search(r"sleep ([0-9.]+)", opts["wrap"]).group(1))
            jid = str(self.next_id)
            self.next_id += 1
            self.jobs[jid] = {"id": jid, "name": opts["job-name"], "partition": opts["partition"],
                              "ntasks": int(opts["ntasks"]), "gpt": int(opts["gpus-per-task"]), "sleep": sleep,
                              "time": opts["time"], "state": "PENDING", "reason": "None", "alloc": [],
                              "submitted": self.t}
            return f"{jid}\n"
        if args[0] == "squeue":
            want = set(args[args.index("-j") + 1].split(","))
            every = "-t" in args and args[args.index("-t") + 1] == "all"   # plain squeue drops finished jobs
            return "".join(f"{j['id']}|{j['state']}|{j['reason']}\n" for j in self.jobs.values()
                           if j["id"] in want and (every or j["state"] in LISTED))
        if args[:3] == ["scontrol", "show", "job"]:
            j = self.jobs[args[-1]]
            lines = [f"JobId={j['id']} JobName={j['name']}", f"   JobState={j['state']} Reason={j['reason']}",
                     f"   NumNodes={len(j['alloc'])} NumCPUs={j['ntasks']} NumTasks={j['ntasks']}"]
            lines += [f"     Nodes={n} CPU_IDs=0 Mem=0 GRES=gpu:{g}(IDX:0-{g - 1})" for n, g in j["alloc"]]
            return "\n".join(lines) + "\n"
        raise AssertionError(f"unexpected command {args}")

    def read_text(self, path: str) -> str | None:
        return self.files.get(path)
