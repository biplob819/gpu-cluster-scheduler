"""The prereg thresholds evaluated from committed set summaries (N3.1; the reading in specs/N3.1-policies/spec.md,
"Prereg evaluation", approved by the engineering manager as D-22). Published pass or fail.

- utilisation: the N3.1 policy with the highest median utilisation; pass iff its median is at least 10 points
  (0.10 of the allocated share, D-9) above the baseline median. The verdict also says whether the pass depends on
  lost work: whether the same policy's useful utilisation (without GPU time lost to preemption) gains 10 points too.
- gang: pass iff the gang policy's median training p95 wait is at most 70% of the baseline's.
- inference: pass iff inference p95 < 1000 ms in each of the quota-preempt policy's 3 repeats.

Only complete sets (3 repeats) count. Sets are never pooled or chosen (D-15): two complete sets of one policy on one
trace leave its threshold incomplete until the engineering manager says which reading applies.
"""

from __future__ import annotations

N31_POLICIES = ("gang", "pack", "spread", "timeslice", "quota-preempt")
PREREG = {
    "utilisation": "The best policy raises GPU utilisation by at least 10 points over the baseline on the replayed "
                   "trace.",
    "gang": "p95 wait time for multi-GPU training jobs falls by at least 30% with gang scheduling.",
    "inference": "Inference p95 latency stays under 1000 ms with preemption on.",
}
SETUP = {"default": "16 dedicated GPUs, default kube-scheduler", "gang": "16 dedicated GPUs, Volcano gang",
         "pack": "16 dedicated GPUs, kube-scheduler MostAllocated on GPUs",
         "spread": "16 dedicated GPUs, kube-scheduler LeastAllocated on GPUs",
         "timeslice": "12 dedicated GPUs plus 8 time-shared slots on 4 GPUs (gcs-worker2, D-21)",
         "quota-preempt": "16 dedicated GPUs, Kueue team quotas 6/4/6 with preemption"}
TABLE = ("utilisation", "useful_utilisation", "wait_p95_s_train", "partial_gang_gpu_h", "lost_gpu_h",
         "inference_p95_ms", "inference_worst_job_p95_ms", "inference_down_frac", "inference_down_frac_before_bind",
         "inference_down_frac_bind_to_start")
DOWN_NEEDED = ("the model passes only if the services' pooled down time is under about 5% of their demand "
               "(D-19, \"what makes it fail\")")
UTIL_GAIN = 0.10
GANG_FALL = 0.30
INFER_LIMIT_MS = 1000.0
EPS = 1e-9


def _complete(summaries: list[dict], trace_id: str, policy: str) -> list[dict]:
    return [s for s in summaries if s["trace_id"] == trace_id and s["policy"] == policy
            and s.get("scheduler", "kubernetes") == "kubernetes" and len(s["runs"]) >= 3
            and s["verdict_status"] != "incomplete"]


def _one(summaries, trace_id, policy) -> tuple[dict | None, str | None]:
    sets = _complete(summaries, trace_id, policy)
    if not sets:
        return None, f"no complete set of {policy}"
    if len(sets) > 1:
        return None, (f"{len(sets)} complete sets of {policy}; sets are never pooled or chosen (D-15), so the "
                      "engineering manager names the reading")
    return sets[0], None


def _incomplete(key: str, why: str) -> dict:
    return {"prereg": PREREG[key], "status": "incomplete", "verdict": f"incomplete: {why}"}


def _rule(s: dict) -> str:
    return f"{s['policy']} set {s['set_id']} 5% rule: {s['verdict_status']}"


def down_split_median_repeat(s: dict) -> dict | None:
    """The down-time split of the repeat whose down fraction is the median, so its parts add up to its total. The
    per-column medians (inference_down_frac*, in the table) are taken separately and need not add up."""
    pr = s.get("per_repeat") or {}
    tot = pr.get("inference_down_frac") or []
    if not tot or any(v is None for v in tot):
        return None
    i = sorted(range(len(tot)), key=lambda k: (tot[k], k))[(len(tot) - 1) // 2]
    return {"repeat": i, "inference_down_frac": tot[i],
            "before_bind": (pr.get("inference_down_frac_before_bind") or [None] * len(tot))[i],
            "bind_to_start": (pr.get("inference_down_frac_bind_to_start") or [None] * len(tot))[i]}


def evaluate(summaries: list[dict], trace_id: str) -> dict:
    base, why = _one(summaries, trace_id, "default")
    out = {"trace_id": trace_id, "baseline_set": base["set_id"] if base else None, "thresholds": {},
           "service_times": "synthetic", "simulated": True, "synthetic": True,
           "note": ("SIMULATED GPUs, SYNTHETIC trace; inference latency modelled with SYNTHETIC service times (D-18, "
                    "D-19); thresholds read as approved by the engineering manager in D-22")}
    t = out["thresholds"]
    out["policies"] = {}
    for p in ("default", *N31_POLICIES):
        s = base if p == "default" else _one(summaries, trace_id, p)[0]
        if s is not None:
            out["policies"][p] = {"set_id": s["set_id"], **{k: s["medians"].get(k) for k in TABLE},
                                  "down_split_median_repeat": down_split_median_repeat(s),
                                  "repeat_verdict": s["verdict_status"], "setup": SETUP[p]}
    if base is None:
        for k in PREREG:
            t[k] = _incomplete(k, f"baseline: {why}")
        return out
    bu, bt = base["medians"]["utilisation"], base["medians"]["wait_p95_s_train"]
    buu = base["medians"].get("useful_utilisation", bu)

    sets, missing = {}, []
    for p in N31_POLICIES:
        s, w = _one(summaries, trace_id, p)
        if s is None:
            missing.append(w)
        else:
            sets[p] = s
    if missing:
        t["utilisation"] = _incomplete("utilisation", "; ".join(missing))
    else:
        best = max(N31_POLICIES, key=lambda p: (sets[p]["medians"]["utilisation"], -N31_POLICIES.index(p)))
        bs = sets[best]
        gain = bs["medians"]["utilisation"] - bu
        status = "pass" if gain >= UTIL_GAIN - EPS else "fail"
        useful = bs["medians"].get("useful_utilisation")
        ugain = None if useful is None else useful - buu
        lost_dep = status == "pass" and (ugain is None or ugain < UTIL_GAIN - EPS)
        if status != "pass":
            lost_text = f"useful utilisation {useful} vs baseline {buu} ({100 * ugain:+.2f} points)" if useful \
                is not None else "useful utilisation not published"
        elif lost_dep:
            lost_text = (f"the pass depends on lost work: useful utilisation {useful} vs baseline {buu} "
                         + (f"({100 * ugain:+.2f} points)" if ugain is not None else "(not published)"))
        else:
            lost_text = (f"the pass holds on useful utilisation too: useful utilisation {useful} vs baseline {buu} "
                         f"({100 * ugain:+.2f} points)")
        t["utilisation"] = {
            "prereg": PREREG["utilisation"], "status": status, "best_policy": best,
            "best_median": bs["medians"]["utilisation"], "baseline_median": bu, "gain_points": round(100 * gain, 4),
            "best_lost_gpu_h": bs["medians"].get("lost_gpu_h"), "best_useful_median": useful,
            "baseline_useful_median": buu, "useful_gain_points": None if ugain is None else round(100 * ugain, 4),
            "depends_on_lost_work": lost_dep,
            "medians": {p: sets[p]["medians"]["utilisation"] for p in N31_POLICIES},
            "verdict": (f"{status}: {best} median utilisation {bs['medians']['utilisation']} vs baseline {bu} "
                        f"({100 * gain:+.2f} points, need +10); lost GPU-hours {bs['medians'].get('lost_gpu_h')}; "
                        f"{lost_text}; {_rule(bs)}"),
        }

    g = sets.get("gang") or _one(summaries, trace_id, "gang")[0]
    if g is None:
        t["gang"] = _incomplete("gang", _one(summaries, trace_id, "gang")[1])
    else:
        limit = (1 - GANG_FALL) * bt
        gt = g["medians"]["wait_p95_s_train"]
        status = "pass" if gt is not None and gt <= limit + EPS else "fail"
        t["gang"] = {"prereg": PREREG["gang"], "status": status, "gang_median_s": gt, "baseline_median_s": bt,
                     "limit_s": round(limit, 3), "fall_pct": None if gt is None else round(100 * (bt - gt) / bt, 2),
                     "verdict": (f"{status}: gang median training p95 wait {gt} s vs baseline {bt} s (need <= "
                                 f"{limit:.3f} s, a 30% fall); {_rule(g)}")}

    q = sets.get("quota-preempt") or _one(summaries, trace_id, "quota-preempt")[0]
    if q is None:
        t["inference"] = _incomplete("inference", _one(summaries, trace_id, "quota-preempt")[1])
    else:
        vals = list(q["per_repeat"].get("inference_p95_ms") or [])
        pr = q["per_repeat"]
        down = list(pr.get("inference_down_frac") or [])
        before, bound = list(pr.get("inference_down_frac_before_bind") or []), \
            list(pr.get("inference_down_frac_bind_to_start") or [])
        worst = list(pr.get("inference_worst_job_p95_ms") or [])
        if not q.get("latency_model"):
            status, text = "not evaluable", "not evaluable: the D-19 model was not applied to this set"
        elif not vals or all(v is None for v in vals):
            status, text = "fail", f"fail: every repeat's inference p95 is null, requests never served (D-19) {vals}"
        elif any(v is None for v in vals):
            status, text = "fail", f"fail: a repeat's inference p95 is null (unserved requests) {vals}"
        else:
            status = "pass" if all(v < INFER_LIMIT_MS for v in vals) else "fail"
            text = f"{status}: quota-preempt inference p95 per repeat {vals} ms (each must be < 1000)"
        t["inference"] = {"prereg": PREREG["inference"], "status": status, "per_repeat": vals,
                          "down_frac_per_repeat": down, "down_before_bind_per_repeat": before,
                          "down_bind_to_start_per_repeat": bound, "worst_job_p95_per_repeat": worst,
                          "verdict": (f"{text}; down fraction per repeat {down} (before bind {before}, bind to start "
                                      f"{bound}): {DOWN_NEEDED}; worst job p95 {worst} ms; {_rule(q)}")}
    return out


def build_all(summaries: list[dict]) -> list[tuple[str, dict]]:
    """One verdict file per trace that has a baseline and at least one N3.1 policy set."""
    traces_with = sorted({s["trace_id"] for s in summaries if s["policy"] in N31_POLICIES})
    return [(f"policies-{tid}", evaluate(summaries, tid)) for tid in traces_with]
