"""N2.1: the trace schema (gcs-trace-1) and the seeded synthetic generator."""
import json
from pathlib import Path

import pytest

from gcs import cluster, traces

ROOT = Path(__file__).resolve().parents[1]


def test_same_seed_gives_the_same_bytes_and_another_seed_does_not(tmp_path):
    a, b = traces.synthetic(42), traces.synthetic(42)
    assert traces.jobs_jsonl(a.jobs) == traces.jobs_jsonl(b.jobs)
    assert a.meta == b.meta
    assert traces.jobs_jsonl(traces.synthetic(43).jobs) != traces.jobs_jsonl(a.jobs)
    traces.write_trace(a, tmp_path / "t1")
    traces.write_trace(b, tmp_path / "t2")
    for name in ("trace.json", "jobs.jsonl"):
        assert (tmp_path / "t1" / name).read_bytes() == (tmp_path / "t2" / name).read_bytes()


def test_synthetic_trace_shape_fits_the_simulated_cluster():
    t = traces.synthetic(42)
    jobs = t.jobs
    assert len(jobs) == traces.SYNTHETIC_V1["n_jobs"] == t.meta["n_jobs"]
    assert {j.kind for j in jobs} == set(traces.KINDS)
    biggest = max(g for g, _, _ in cluster.GPU_MIX)
    assert all(1 <= j.gpus_per_pod <= biggest and j.gang_size >= 1 for j in jobs)
    assert all(j.gpus_req >= 2 for j in jobs if j.kind == "train"), "train means multi-GPU training"
    assert any(j.gang_size > 1 for j in jobs), "the trace needs gangs to show partial starts"
    assert [j.submit_s for j in jobs] == sorted(j.submit_s for j in jobs)
    assert all(0 <= j.submit_s <= traces.SYNTHETIC_V1["horizon_s"] for j in jobs)
    assert all(j.duration_s > 0 for j in jobs)
    assert all((j.service_ms is not None) == (j.kind == "infer") for j in jobs)
    assert len({j.job_id for j in jobs}) == len(jobs)
    assert all(traces.DNS_LABEL.fullmatch(j.job_id) for j in jobs)
    p = traces.SYNTHETIC_V1["kinds"]
    for j in jobs:
        lo, hi = p[j.kind]["duration_s"]
        assert lo <= j.duration_s <= hi and j.queue == p[j.kind]["queue"] and j.team in p[j.kind]["teams"]


def test_every_synthetic_trace_row_says_synthetic_and_simulated():
    t = traces.synthetic(7)
    assert t.meta["synthetic"] is True and t.meta["simulated"] is True and "SYNTHETIC" in t.meta["note"]
    for j in t.jobs:
        row = j.to_dict()
        assert row["synthetic"] is True and row["simulated"] is True and row["source"] == "synthetic"
        assert row["source_ref"] is None


def good_row(**kw):
    row = traces.synthetic(1).jobs[0].to_dict()
    row.update(kw)
    return row


@pytest.mark.parametrize("change, message", [
    ({"synthetic": False}, "synthetic"),               # a synthetic row must say so
    ({"simulated": False}, "simulated"),               # a synthetic row is simulated
    ({"source": "ibench"}, "synthetic"),               # synthetic must match the source
    ({"kind": "batch"}, "kind"),
    ({"gpus_per_pod": 0}, "gpus_per_pod"),
    ({"gpus_per_pod": 9}, "gpus_per_pod"),             # no simulated node has 9 GPUs
    ({"gang_size": 0}, "gang_size"),
    ({"duration_s": 0}, "duration_s"),
    ({"submit_s": -1}, "submit_s"),
    ({"job_id": "Bad_Name"}, "job_id"),
    ({"service_ms": None, "kind": "infer"}, "service_ms"),
    ({"gpus_per_pod": "2"}, "wrong types"),            # typed by ibench.results.check_raw_row
    ({"synthetic": "true"}, "wrong types"),
])
def test_invalid_job_rows_are_refused(change, message):
    with pytest.raises(traces.TraceError, match=message):
        traces.validate_jobs([good_row(**change)])


def test_missing_or_unknown_fields_are_refused():
    row = good_row()
    del row["simulated"]
    with pytest.raises(traces.TraceError, match="missing fields"):
        traces.validate_jobs([row])
    with pytest.raises(traces.TraceError, match="unknown fields"):
        traces.validate_jobs([good_row(colour="red")])


def test_duplicate_ids_and_unsorted_arrivals_are_refused():
    a = good_row()
    with pytest.raises(traces.TraceError, match="duplicate"):
        traces.validate_jobs([a, dict(a)])
    b = good_row(job_id="j999-exp", submit_s=a["submit_s"] - 1)
    with pytest.raises(traces.TraceError, match="non-decreasing"):
        traces.validate_jobs([a, b])


def test_a_recorded_trace_row_validates_without_schema_change():
    """The real traces (ibench requests, train-to-serve jobs) fit the same schema with synthetic false."""
    row = good_row(source="ibench", source_ref="ib-run-0001", synthetic=False, simulated=False, kind="infer",
                   service_ms=210.5, job_id="ib-0001")
    [job] = traces.validate_jobs([row])
    assert job.synthetic is False and job.source == "ibench"


def test_trace_round_trips_and_detects_tampering(tmp_path):
    t = traces.synthetic(42)
    d = traces.write_trace(t, tmp_path / "tr")
    back = traces.read_trace(d)
    assert back.jobs == t.jobs and back.meta == t.meta
    with pytest.raises(traces.TraceError, match="exists"):
        traces.write_trace(t, d)
    lines = (d / "jobs.jsonl").read_text().splitlines()
    row = json.loads(lines[0])
    row["duration_s"] += 10
    lines[0] = json.dumps(row, sort_keys=True)
    (d / "jobs.jsonl").write_text("\n".join(lines) + "\n")
    with pytest.raises(traces.TraceError, match="sha256"):
        traces.read_trace(d)


def test_trace_metadata_is_typed_and_flagged(tmp_path):
    d = traces.write_trace(traces.synthetic(42), tmp_path / "tr")
    meta = json.loads((d / "trace.json").read_text())
    meta["synthetic"] = False
    (d / "trace.json").write_text(json.dumps(meta))
    with pytest.raises(traces.TraceError, match="synthetic"):
        traces.read_trace(d)


def test_committed_baseline_trace_is_the_seeded_generator_output():
    d = ROOT / "traces" / "synthetic-v1-seed42"
    t = traces.read_trace(d)
    assert t.meta["trace_id"] == "synthetic-v1-seed42" and t.meta["seed"] == 42
    assert (d / "jobs.jsonl").read_text() == traces.jobs_jsonl(traces.synthetic(42).jobs)


def test_cli_generates_a_trace(tmp_path):
    out = tmp_path / "x"
    assert traces.main(["generate", "--seed", "42", "--out", str(out)]) == 0
    assert traces.read_trace(out).meta["trace_id"] == "synthetic-v1-seed42"
