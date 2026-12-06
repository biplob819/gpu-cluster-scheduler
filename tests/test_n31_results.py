"""N3.1 contract proof: the measured policy sets (3 repeats per policy on synthetic-v1-seed42, x30, 16 SIMULATED GPUs)
are committed with the prereg thresholds evaluated pass or fail.

The proof skips, visibly, only while no N3.1 verdict file is committed. `proofs-run` fails any skipped proof, so
N3.1 cannot converge until the measured sets land, and they wait for the engineering manager's approval of D-19
and the prereg reading (specs/N3.1-policies/spec.md). Smoke runs never count."""
import json
from pathlib import Path

import pytest

from gcs import verdicts

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
TRACE_ID = "synthetic-v1-seed42"
VERDICT = RES / "comparisons" / f"policies-{TRACE_ID}.json"


def test_policy_sets_are_committed_with_every_prereg_threshold_evaluated():
    """GC-03 contract proof: every policy's set is committed, labelled and logged, its verdict file re-derives with
    every prereg threshold pass or fail, and the committed events show each policy at work
    (`policy_behaviour_problems`: gang, pack, spread, timeslice and quota-preempt)."""
    summaries = [json.loads(p.read_text()) for p in sorted((RES / "summaries").glob("*.json"))]
    measured = [s for s in summaries if s["policy"] in verdicts.N31_POLICIES and s["trace_id"] == TRACE_ID]
    if not VERDICT.exists() and not measured:
        pytest.skip("waiting for the engineering manager's approval, then the measured N3.1 sets: no "
                    f"results/comparisons/policies-{TRACE_ID}.json committed yet")
    assert VERDICT.exists(), "N3.1 sets are committed without their verdict file (make report)"
    committed = json.loads(VERDICT.read_text())
    assert committed == verdicts.evaluate(summaries, TRACE_ID), "the verdict file re-derives from the summaries"
    assert set(committed["thresholds"]) == set(verdicts.PREREG)
    for name, t in committed["thresholds"].items():
        assert t["status"] in ("pass", "fail"), f"{name}: {t['verdict']}"
    assert committed["simulated"] is True and committed["synthetic"] is True
    assert committed["service_times"] == "synthetic", "D-18: this set uses synthetic service times"
    log = (ROOT / "docs" / "compute-log.md").read_text()
    for policy in verdicts.N31_POLICIES:
        sets = [s for s in measured if s["policy"] == policy]
        assert sets, f"no measured set for {policy}"
        for s in sets:
            assert len(s["runs"]) >= 3 and s["speedup"] == 30
            for run_id in s["runs"]:
                assert not run_id.startswith("smoke-"), "smoke runs never count"
                run = json.loads((RES / "raw" / run_id / "run.json").read_text())
                assert run["simulated"] is True and run["synthetic"] is True and run["policy"] == policy
                summary = json.loads((RES / "raw" / run_id / "summary.json").read_text())
                assert summary["gpus_total"] == 16, "G = 16 physical SIMULATED GPUs under every policy"
                assert run_id in log, f"{run_id} missing from docs/compute-log.md"
    assert policy_behaviour_problems() == [], "the committed events show each policy doing what it is for"


def readme_row(policy: str, r: dict) -> str:
    """The README's policy-table row, formatted from the committed verdict file."""
    infer = "n/a" if r["inference_p95_ms"] is None else f"{r['inference_p95_ms']:,.1f}"
    worst = "n/a" if r["inference_worst_job_p95_ms"] is None else f"{r['inference_worst_job_p95_ms']:,.1f}"
    return (f"| {policy} | {r['setup']} | {r['utilisation']:.3f} | {r['useful_utilisation']:.3f} | "
            f"{r['wait_p95_s_train']:,.0f} | {r['partial_gang_gpu_h']:.2f} | {r['lost_gpu_h']:.2f} | {infer} | "
            f"{worst} | {r['repeat_verdict']} |")


def down_split_text(policy: str, r: dict) -> str:
    """The README's down-time split for one policy, formatted from the committed verdict file: the parts come from
    the repeat whose down fraction is the median, so they add up (the per-column medians stay in the file)."""
    m = r["down_split_median_repeat"]
    return (f"{policy} {100 * m['inference_down_frac']:.2f}% = {100 * m['before_bind']:.2f}% before bind + "
            f"{100 * m['bind_to_start']:.2f}% bind to start")


def test_the_readme_quotes_the_committed_policy_results():
    """L-10: every policy row and threshold verdict in the README comes from the committed verdict file."""
    if not VERDICT.exists():
        pytest.skip("no N3.1 verdict file committed yet")
    v = json.loads(VERDICT.read_text())
    readme = (ROOT / "README.md").read_text()
    for policy, r in v["policies"].items():
        assert readme_row(policy, r) in readme, policy
    for name, t in v["thresholds"].items():
        assert f"**{name}: {t['status']}**" in readme, name
    assert "12 dedicated GPUs plus 8 time-shared slots on 4 GPUs" in readme and "SYNTHETIC" in readme


def test_the_readme_publishes_the_down_split_for_every_policy():
    """B1 (verifier): D-19 and the spec promise the split of down time into before bind and bind to start."""
    v = json.loads(VERDICT.read_text())
    readme = (ROOT / "README.md").read_text()
    for policy, r in v["policies"].items():
        assert down_split_text(policy, r) in readme, policy
    assert "parts from the median repeat" in readme


def _summary(policy: str) -> dict:
    [p] = sorted((RES / "summaries").glob(f"{policy}-{TRACE_ID}-*.json"))
    return json.loads(p.read_text())


def test_the_readme_inference_bullet_says_gang_and_spread_also_kept_inference_up():
    """Minor 4 (verifier): the pass shows the services stayed up, not that preemption protected them."""
    readme = (ROOT / "README.md").read_text()
    gang, spread = _summary("gang"), _summary("spread")
    assert gang["per_repeat"]["inference_p95_ms"] == [548.1, 548.1, 548.1]
    lo, hi = min(gang["per_repeat"]["inference_down_frac"]), max(gang["per_repeat"]["inference_down_frac"])
    assert f"gang, with no preemption, also got 548.1 ms in all 3 repeats (down {100 * lo:.1f}-{100 * hi:.1f}%)" in readme
    n = sum(x == 548.1 for x in spread["per_repeat"]["inference_p95_ms"])
    assert f"spread did in {n} of 3" in readme


CAPS = {"gcs-worker": 4, "gcs-worker2": 4, "gcs-worker3": 8}


def _binds_with_choice(run_dir: Path):
    """For each bind in a committed run: (chosen node, {feasible node: allocated share}, {feasible node: share after
    adding the pod}). Feasible = enough free SIMULATED GPUs for the pod at bind time; a pod holds its GPUs from bind
    until it ends."""
    events = sorted((json.loads(ln) for ln in (run_dir / "events.jsonl").read_text().splitlines()),
                    key=lambda e: e["t_s"])
    held: dict[str, tuple[str, int]] = {}
    for e in events:
        if e["pod"] is None:
            continue
        if e["event"] == "scheduled":
            alloc = dict.fromkeys(CAPS, 0)
            for n, g in held.values():
                alloc[n] += g
            fit = [n for n in CAPS if CAPS[n] - alloc[n] >= e["gpus"]]
            yield (e["node"], {n: alloc[n] / CAPS[n] for n in fit},
                   {n: (alloc[n] + e["gpus"]) / CAPS[n] for n in fit})
            held[e["pod"]] = (e["node"], e["gpus"])
        elif e["event"] in ("finished", "failed", "deleted", "preempted"):
            held.pop(e["pod"], None)


def placement_counts(run_dir: Path, ties: bool = False) -> tuple[int, int]:
    """(binds on the most-allocated feasible node, binds counted as a choice), by allocated share before the bind.
    Reading 1 (ties=False): only binds where the feasible nodes differed in share. Reading 2 (ties=True): every bind
    with two or more feasible nodes, a bind on a node tied for most-allocated counted as "most"."""
    most = choice = 0
    for node, share, _ in _binds_with_choice(run_dir):
        if (len(share) > 1) if ties else (len(set(share.values())) > 1):
            choice += 1
            most += share[node] == max(share.values())
    return most, choice


def pack_spread_counts(run_dir: Path) -> tuple[int, int, int]:
    """(binds on the most-allocated, on the least-allocated, binds with a choice), scored as the kube-scheduler's
    MostAllocated / LeastAllocated score GPUs: the share after adding the pod; ties in that score are no choice."""
    most = least = choice = 0
    for node, _, after in _binds_with_choice(run_dir):
        if len(set(after.values())) > 1:
            choice += 1
            most += after[node] == max(after.values())
            least += after[node] == min(after.values())
    return most, least, choice


def policy_behaviour_problems() -> list[str]:
    """What each policy is for, checked on its committed events: gang binds every gang within one Volcano schedule
    period (the baseline does not); pack always picks the most-allocated feasible node, spread the least and never
    the most; timeslice runs exactly the 1-GPU single-pod experiments on gcs-worker2's shared slots; quota-preempt
    evicts work but never an inference job."""
    problems = []
    for run in _summary("gang")["runs"]:
        if max(_bind_spreads(run)) > PERIOD:
            problems.append(f"{run}: a gang bound over more than one schedule period")
    if not all(max(_bind_spreads(r)) > PERIOD for r in _summary("default")["runs"]):
        problems.append("a baseline run bound every gang within one period: the check tests nothing")
    for run in _summary("pack")["runs"]:
        most, _, choice = pack_spread_counts(RES / "raw" / run)
        if not choice or most != choice:
            problems.append(f"{run}: pack chose the most-allocated node in {most} of {choice} binds")
    for run in _summary("spread")["runs"]:
        most, least, choice = pack_spread_counts(RES / "raw" / run)
        if not choice or least != choice or most:
            problems.append(f"{run}: spread chose the least-allocated node in {least} of {choice} binds")
    for run in _summary("timeslice")["runs"]:
        rows, events = _rows_events(run)
        shared = json.loads((RES / "raw" / run / "run.json").read_text()).get("shared")
        on_shared = {e["job_id"] for e in events if e["event"] == "scheduled" and e["node"] == "gcs-worker2"}
        small_exp = {j for j, r in rows.items() if r["kind"] == "exp" and r["gpus_per_pod"] == 1 and r["gang_size"] == 1}
        if shared != "gcs-worker2=2" or not small_exp or on_shared != small_exp:
            problems.append(f"{run}: the shared node did not run exactly the 1-GPU single-pod experiments")
    for run in _summary("quota-preempt")["runs"]:
        rows, events = _rows_events(run)
        evicted = [e["job_id"] for e in events if e["event"] == "evicted"]
        hit = [e for e in events if rows[e["job_id"]]["kind"] == "infer"
               and e["event"] in ("evicted", "preempted", "deleted", "failed")]
        if not evicted or hit:
            problems.append(f"{run}: {len(evicted)} evictions, {len(hit)} on inference")
    return problems


def _rows_events(run_id: str) -> tuple[dict, list[dict]]:
    rows = {r["job_id"]: r for r in (json.loads(ln) for ln in
                                     (RES / "raw" / run_id / "jobs.jsonl").read_text().splitlines())}
    events = sorted((json.loads(ln) for ln in (RES / "raw" / run_id / "events.jsonl").read_text().splitlines()),
                    key=lambda e: e["t_s"])
    return rows, events


PERIOD = 0.1 * 30   # Volcano's 100 ms schedule period at speedup 30, in trace seconds (D-20)


def _bind_spreads(run_id: str) -> list[float]:
    binds: dict[str, list[float]] = {}
    for ln in (RES / "raw" / run_id / "events.jsonl").read_text().splitlines():
        e = json.loads(ln)
        if e["event"] == "scheduled":
            binds.setdefault(e["job_id"], []).append(e["t_s"])
    return [max(v) - min(v) for v in binds.values() if len(v) > 1]


def test_pack_and_spread_place_as_their_scores_say_on_the_committed_events():
    counts = {p: [pack_spread_counts(RES / "raw" / r) for r in _summary(p)["runs"]] for p in ("pack", "spread")}
    assert counts["pack"] == [(17, 0, 17), (15, 0, 15), (14, 0, 14)]
    assert counts["spread"] == [(0, 19, 19), (0, 20, 20), (0, 17, 17)]
    assert policy_behaviour_problems() == []


def test_the_readme_placement_caveat_quotes_both_readings_from_the_committed_events():
    """Re-review minor 1: two readings, each recomputed here; the first reviewer's counts are not quoted."""
    readme = " ".join((ROOT / "README.md").read_text().split())
    for ties, label in ((False, "Reading 1"), (True, "Reading 2")):
        texts = []
        for policy in ("gang", "default"):
            counts = [placement_counts(RES / "raw" / r, ties) for r in _summary(policy)["runs"]]
            texts.append(f"{policy} " + ", ".join(f"{m}/{c}" for m, c in counts))
        assert f"{label}" in readme and f"{texts[0]} against {texts[1]}" in readme, (label, texts)
    assert "22/30" not in readme and "9-10/19" not in readme


def test_committed_gang_runs_bind_each_gang_within_one_schedule_period_and_the_baseline_does_not():
    """Minor 10 (verifier): the property the live check tests (EM item 8), on the committed events."""
    def spreads(run_id):
        binds: dict[str, list[float]] = {}
        for ln in (RES / "raw" / run_id / "events.jsonl").read_text().splitlines():
            e = json.loads(ln)
            if e["event"] == "scheduled":
                binds.setdefault(e["job_id"], []).append(e["t_s"])
        return [max(v) - min(v) for v in binds.values() if len(v) > 1]
    period = PERIOD
    gang = _summary("gang")
    assert [round(max(spreads(r)), 3) for r in gang["runs"]] == [0.069, 0.172, 0.07]
    assert all(max(spreads(r)) <= period for r in gang["runs"])
    for r in _summary("default")["runs"]:
        assert sum(s > period for s in spreads(r)) == 7, "the baseline breaks it in 7 of 14 gangs per run"


def test_the_down_time_reading_matches_the_split_for_each_policy():
    """Re-review minor 2: down time is mostly waiting for placement where the split says so (before bind at least 90%
    of the down time in the median repeat); for quota-preempt the split cannot say why, so the README does not."""
    v = json.loads(VERDICT.read_text())["policies"]
    mostly = sorted(p for p, r in v.items()
                    if r["down_split_median_repeat"]["before_bind"] >= 0.9 * r["down_split_median_repeat"][
                        "inference_down_frac"])
    assert mostly == ["default", "gang", "pack", "spread", "timeslice"]
    readme = (ROOT / "README.md").read_text()
    assert "mostly waiting for placement for the baseline, gang, pack, spread and timeslice" in readme


def _infer_waits(run_id: str) -> list[tuple[str, float, float, float | None, float | None]]:
    """Per inference job: (job, submit to admitted, submit to bind, first eviction after submit, victim pods gone)."""
    events = sorted((json.loads(ln) for ln in (RES / "raw" / run_id / "events.jsonl").read_text().splitlines()),
                    key=lambda e: e["t_s"])
    rows = [json.loads(ln) for ln in (RES / "raw" / run_id / "jobs.jsonl").read_text().splitlines()]
    out = []
    for r in rows:
        if r["kind"] != "infer":
            continue
        sub, adm = r["submit_s"], r["admit_s"]
        evicted = [e for e in events if e["event"] == "evicted" and sub <= e["t_s"] <= adm]
        victims = {e["job_id"] for e in evicted}
        gone = [e["t_s"] for e in events if e["job_id"] in victims and e["pod"] and sub <= e["t_s"] <= adm
                and e["event"] in ("deleted", "preempted", "failed")]
        out.append((r["job_id"], adm - sub, r["bind_s"] - sub, evicted[0]["t_s"] - sub if evicted else None,
                    max(gone) - sub if gone else None))
    return out


def test_quota_preempt_long_waits_are_a_fixed_kueue_interval_after_eviction():
    """Third review minors 1-2: the README leads with the evidence, each figure pinned here against the events.
    Eviction +0.48 to +0.90 trace s after submit, victims' pods gone by +1.10 to +1.75 (j029 r0's victim had no
    running pod: its only pod finished before the submit), admission +29.92 to +32.68: about 1.0 wall s from
    eviction to admission every time, so a fixed Kueue control-plane interval stretched x30, not waiting for GPUs."""
    long = {}
    for i, run in enumerate(_summary("quota-preempt")["runs"]):
        for job, admit, _, evict, gone in _infer_waits(run):
            if admit > 10:
                long[(i, job)] = (admit, evict, gone)
    evicts = [e for _, e, _ in long.values()]
    gones = [g for _, _, g in long.values() if g is not None]
    admits = [a for a, _, _ in long.values()]
    assert (round(min(evicts), 2), round(max(evicts), 2)) == (0.48, 0.90)
    assert (round(min(gones), 2), round(max(gones), 2)) == (1.10, 1.75) and len(gones) == 4
    assert (round(min(admits), 2), round(max(admits), 2)) == (29.92, 32.68)
    wall = [round((a - e) / 30, 3) for (a, e, _) in (long[k] for k in sorted(long))]
    assert wall == [1.045, 1.052, 0.981, 1.042, 1.059], "eviction to admission in wall seconds (speedup 30)"
    rows, events = _rows_events(_summary("quota-preempt")["runs"][0])
    sub = rows["j029-infer"]["submit_s"]
    [victim] = {e["job_id"] for e in events if e["event"] == "evicted" and sub <= e["t_s"] <= sub + 1}
    running = [e for e in events if e["job_id"] == victim and e["pod"] and e["event"] == "finished"
               and e["t_s"] < sub]
    assert victim == "j020-exp" and running, "the victim's only pod had finished before the submit"
    readme = " ".join((ROOT / "README.md").read_text().split())
    for text in ("+0.48 to +0.90 trace s", "+1.10 to +1.75", "+29.92 to +32.68", "0.98-1.06 wall s",
                 "j029 r0's victim had no running pod"):
        assert text in readme, text
    assert "The split cannot separate those delays" not in readme


def test_quota_preempt_inference_waits_are_admission_and_post_preemption_delays():
    """Re-review minor 2, recomputed from the events (the reviewer's 'victims terminating' did not hold): five
    inference jobs waited about 30 trace s for admission after Kueue evicted a workload for them, although the
    victims' pods were gone within 1.8 trace s (j029 r0's victim had no running pod); the rest were bound within
    0.87-2.33 trace s of submit."""
    long, short = {}, []
    for i, run in enumerate(_summary("quota-preempt")["runs"]):
        for job, admit, bind, evict, gone in _infer_waits(run):
            if admit > 10:
                long[(i, job)] = (admit, evict, gone)
            else:
                short.append(bind)
    assert sorted(long) == [(0, "j022-infer"), (0, "j025-infer"), (0, "j029-infer"), (1, "j022-infer"),
                            (1, "j025-infer")]
    assert all(29.9 <= a <= 32.7 and e is not None and e <= 0.91 for a, e, _ in long.values())
    assert all(g is None or g <= 1.8 for _, _, g in long.values()) and long[(0, "j029-infer")][2] is None
    assert round(min(short), 3) == 0.873 and round(max(short), 3) == 2.327
    readme = (ROOT / "README.md").read_text()
    assert "0.87-2.33 trace s" in readme   # the long waits' figures: the test above


def test_every_policy_run_is_valid_and_the_largest_submit_lag_is_quoted():
    """Re-review minor 8: RUN-STATE quotes the largest submit lag of the N3.1 and baseline runs."""
    runs = [(r, json.loads((RES / "raw" / r / "summary.json").read_text())) for p in ("default", *verdicts.N31_POLICIES)
            for r in _summary(p)["runs"]]
    assert all(s["replay_valid"] for _, s in runs)
    run, s = max(runs, key=lambda x: x[1]["submit_lag_max_s"])
    assert (run, s["submit_lag_max_s"]) == (f"quota-preempt-{TRACE_ID}-20261206T152705Z-r1", 0.435)
    assert "submit lag <= 0.435 trace s, the largest in quota-preempt r1" in \
        (ROOT / "specs" / "N3.1-policies" / "RUN-STATE.md").read_text()


def test_run_state_quotes_the_bind_to_start_range_of_every_policy_run():
    """Re-review minor 7: the range is generated from the runs, not written from memory."""
    vals = [json.loads((RES / "raw" / r / "summary.json").read_text())["inference_down_frac_bind_to_start"]
            for p in ("default", *verdicts.N31_POLICIES) for r in _summary(p)["runs"]]
    text = f"Bind to start is {100 * min(vals):.2f}-{100 * max(vals):.2f}% of requests in every policy run"
    assert text in (ROOT / "specs" / "N3.1-policies" / "RUN-STATE.md").read_text(), text


def test_the_readme_points_to_the_dated_corrections():
    readme = (ROOT / "README.md").read_text()
    assert "Corrections (2026-12-06)" in readme and "j013-train" in readme and "re-admission" in readme


def test_partial_gang_counts_brief_eviction_teardown_slivers_and_they_are_negligible():
    """Third review minor 5: after an eviction the first pod's deletion leaves its partner holding GPUs for a moment;
    the whole-life definition counts it. Recomputed from the committed events and quoted in the README and spec."""
    from itertools import pairwise
    slivers, gpu_s = [], 0.0
    for run in _summary("quota-preempt")["runs"]:
        rows, events = _rows_events(run)
        pods: dict[str, dict] = {}
        t_last = events[-1]["t_s"]
        for e in events:
            if e["pod"] is None:
                continue
            p = pods.setdefault(e["pod"], {"job": e["job_id"], "gpus": e["gpus"], "bound": None, "ended": None,
                                           "end": None})
            if e["event"] == "scheduled" and p["bound"] is None:
                p["bound"] = e["t_s"]
            elif e["event"] in ("finished", "failed", "deleted") and p["ended"] is None:
                p["ended"], p["end"] = e["t_s"], e["event"]
        for job in rows:
            bound = [p for p in pods.values() if p["job"] == job and p["bound"] is not None]
            for p in bound:
                p["ended"] = t_last if p["ended"] is None else p["ended"]
            binds, ends = {p["bound"] for p in bound}, {p["ended"] for p in bound}
            unfinished = {p["ended"] for p in bound if p["end"] != "finished"}
            for a, b in pairwise(sorted(binds | ends)):
                live = [p for p in bound if p["bound"] <= a and p["ended"] >= b]
                if live and a in unfinished and a not in binds and b in ends and b not in binds:
                    slivers.append(b - a)
                    gpu_s += sum(p["gpus"] for p in live) * (b - a)
    assert len(slivers) == 13 and (round(min(slivers), 3), round(max(slivers), 3)) == (0.008, 0.161)
    assert round(gpu_s, 3) == 3.091
    for path in (ROOT / "README.md", ROOT / "specs" / "N3.1-policies" / "spec.md"):
        text = " ".join(path.read_text().split())
        assert "0.008-0.161 trace s" in text and "3.091 GPU-s" in text, path


def test_the_spec_states_the_summary_rounding_limit_with_the_runs_it_moves():
    """Third review minor 6: partial_gang_gpu_h sums per-job values already rounded to 3 dp. Not changed; noted."""
    import sys
    sys.path.insert(0, str(ROOT / "tests"))
    from test_n31_metrics import _committed, _whole_life_partial
    moved = []
    for run, by_job, rows, summary in _committed():
        exact = sum(_whole_life_partial(by_job.get(r["job_id"], []), r["gang_size"]) for r in rows) / 3600
        if round(exact, 6) != summary["partial_gang_gpu_h"]:
            moved.append(run)
    assert moved == ["default-trainexp-synthetic-v1-seed42-20261205T211746Z-r0",
                     "timeslice-synthetic-v1-seed42-20261206T145730Z-r0"]
    spec = " ".join((ROOT / "specs" / "N3.1-policies" / "spec.md").read_text().split())
    assert "rounded to 3 dp" in spec and "default-trainexp r0 and timeslice r0" in spec
