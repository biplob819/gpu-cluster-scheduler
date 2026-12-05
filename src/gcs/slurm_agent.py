"""In-container SLURM replay agent (standard library only; runs inside the slurmctld container).

Reads a plan (JSON on stdin, made by `gcs.slurm.make_plan`), submits each job with `sbatch --parsable` at its
`at` time (real seconds after the start), polls `squeue` for the jobs it submitted, reads each job's allocation
with `scontrol show job -d` when it first runs, and writes one JSON observation per line to stdout. Times are
seconds on CLOCK_BOOTTIME (the clock behind /proc/uptime, which the batch scripts stamp on every node of the VM)
relative to the agent's start. The host turns the observations into N2.1 events (`gcs.slurm.to_events`).

The GPUs behind this SLURM cluster are SIMULATED: gres.conf points at placeholder device nodes.
"""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time

ACTIVE = ("RUNNING", "COMPLETING")
WAITING = ("PENDING", "CONFIGURING", "REQUEUED", "RESIZING", "SUSPENDED")


def run(plan: dict, *, run_cmd, clock, sleep, read_text, realtime, emit) -> dict:
    """Run one replay. `run_cmd(args) -> stdout`, `clock() -> s`, `sleep(s)`, `read_text(path) -> str | None`,
    `realtime() -> epoch s`, `emit(obs)`. Returns the final `done` observation."""
    jobs = sorted(plan["jobs"], key=lambda j: j["at"])
    poll_s, timeout = float(plan["poll_s"]), float(plan["timeout_s"])
    t0 = clock()
    emit({"type": "clock", "boottime": t0, "realtime": realtime()})
    ids: dict[str, str] = {}          # slurm id -> trace job id
    last: dict[str, tuple[str, str]] = {}
    alloc_seen: set[str] = set()
    ended: set[str] = set()
    poll_costs: list[float] = []
    i, polls, timed_out = 0, 0, False
    while True:
        while i < len(jobs) and clock() - t0 >= jobs[i]["at"] - 1e-9:
            j = jobs[i]
            emit({"t": clock() - t0, "type": "submit", "job_id": j["job_id"]})
            out = run_cmd(["sbatch", "--parsable", *j["args"]])
            sid = out.strip().split(";")[0]
            emit({"t": clock() - t0, "type": "sbatch", "job_id": j["job_id"], "slurm_id": sid})
            ids[sid] = j["job_id"]
            i += 1
        if ids:
            a = clock()
            out = run_cmd(["squeue", "-h", "-t", "all", "-j", ",".join(ids), "-o", "%A|%T|%r"])
            t = clock() - t0
            poll_costs.append(clock() - a)
            polls += 1
            for line in out.splitlines():
                parts = line.strip().split("|")
                if len(parts) != 3 or parts[0] not in ids:
                    continue
                sid, state, reason = parts
                if last.get(sid) != (state, reason):
                    last[sid] = (state, reason)
                    emit({"t": t, "type": "state", "job_id": ids[sid], "slurm_id": sid, "state": state,
                          "reason": reason})
                if state not in WAITING and sid not in alloc_seen:
                    alloc_seen.add(sid)
                    detail = run_cmd(["scontrol", "show", "job", "-d", sid])
                    emit({"t": t, "type": "alloc", "job_id": ids[sid], "slurm_id": sid,
                          "detail": [ln for ln in detail.splitlines() if ln.strip().startswith("Nodes=")]})
                if state not in WAITING and state not in ACTIVE:
                    ended.add(sid)
        if i == len(jobs) and len(ended) == len(jobs):
            break
        now = clock() - t0
        if now > timeout:
            timed_out = True
            break
        nxt = jobs[i]["at"] - now if i < len(jobs) else poll_s
        sleep(max(0.0, min(poll_s, nxt)))
    for sid, job_id in ids.items():
        stamps = {}
        for k in ("start", "end"):
            text = read_text(f"{plan['ev_dir']}/{sid}.{k}")
            stamps[k] = float(text.split()[0]) - t0 if text and text.strip() else None
        emit({"type": "script", "job_id": job_id, "slurm_id": sid, **stamps})
    done = {"type": "done", "timed_out": timed_out, "wall_s": round(clock() - t0, 4), "polls": polls,
            "poll_p50_s": round(statistics.median(poll_costs), 5) if poll_costs else 0.0}
    emit(done)
    return done


def _run_cmd(args: list[str]) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def _read_text(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def main() -> int:
    plan = json.load(sys.stdin)

    def emit(obs: dict) -> None:
        sys.stdout.write(json.dumps(obs, sort_keys=True) + "\n")
        sys.stdout.flush()

    run(plan, run_cmd=_run_cmd, clock=lambda: time.clock_gettime(time.CLOCK_BOOTTIME), sleep=time.sleep,
        read_text=_read_text, realtime=time.time, emit=emit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
