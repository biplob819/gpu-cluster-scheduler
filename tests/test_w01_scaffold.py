"""W0.1 checks: required documents, the owner's prereg thresholds (in prereg and PRD), and the data card."""
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "GPU Cluster Scheduler"
# Canonical Apache-2.0 text (apache.org LICENSE-2.0 as committed at W0.1); any edit or truncation fails.
LICENSE_SHA256 = "3f1af09c42387801d84b495627e52026fc78420e8c66ddc3efd5ed065b3cfb9d"
# The owner's thresholds, as committed. Each must appear verbatim in docs/prereg.md and the PRD must quote them.
PREREG_VALUES = ['by at least 10 points', 'by at least 30%', 'under 1000 ms', 'within 5%']
PRD_VALUES = ['by at least 10 points (prereg)', 'by at least 30% (prereg)', 'under 1000 ms (prereg)', 'within 5% (prereg)']
# Unfilled slots: [anything short] (not a markdown link), <X>, {X}, X%, ___, (date), TBD, TODO.
PLACEHOLDER = re.compile(r"\[[^\]\n]{0,15}\](?!\()|<[A-Za-z?]+>|\{[A-Za-z?]+\}|\bX+(?:\.X+)?%|_{3,}|\(date\)|\bTBD\b|\bTODO\b")
REQUIRED = [f"{NAME} PRD.md", f"{NAME} Tech Spec.md", "LICENSE", "DATA_CARD.md", "docs/prereg.md",
            "docs/compute-log.md", "docs/decisions.md", "docs/lessons.md", "changelog.md"]


def document_problems(root: Path) -> list[str]:
    problems = [f"missing {rel}" for rel in REQUIRED if not (root / rel).is_file()]
    lic = root / "LICENSE"
    if lic.is_file() and hashlib.sha256(lic.read_bytes()).hexdigest() != LICENSE_SHA256:
        problems.append("LICENSE is not the canonical Apache-2.0 text")
    return problems


def test_required_documents_exist():
    assert document_problems(ROOT) == []


def test_document_check_catches_a_changed_licence(tmp_path):
    for rel in REQUIRED:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes((ROOT / rel).read_bytes())
    assert document_problems(tmp_path) == []
    (tmp_path / "LICENSE").write_text((ROOT / "LICENSE").read_text()[:300])
    assert document_problems(tmp_path) == ["LICENSE is not the canonical Apache-2.0 text"]
    (tmp_path / "docs" / "prereg.md").unlink()
    assert "missing docs/prereg.md" in document_problems(tmp_path)


def threshold_problems(root: Path) -> list[str]:
    prereg = (root / "docs" / "prereg.md").read_text()
    prd = (root / f"{NAME} PRD.md").read_text()
    problems = [f"prereg lacks the owner's threshold {v!r}" for v in PREREG_VALUES if v not in prereg]
    problems += [f"PRD does not quote {v!r}" for v in PRD_VALUES if v not in prd]
    problems += [f"{name} has an unfilled slot {m!r}" for name, text in (("prereg", prereg), ("PRD", prd))
                 for m in PLACEHOLDER.findall(text)]
    return problems


def test_prereg_states_the_owner_thresholds():
    assert threshold_problems(ROOT) == []


def test_threshold_check_catches_a_missing_or_unfilled_value(tmp_path):
    (tmp_path / "docs").mkdir()
    prereg = (ROOT / "docs" / "prereg.md").read_text()
    prd = (ROOT / f"{NAME} PRD.md").read_text()
    (tmp_path / f"{NAME} PRD.md").write_text(prd)
    (tmp_path / "docs" / "prereg.md").write_text("")
    assert len(threshold_problems(tmp_path)) == len(PREREG_VALUES)  # empty prereg
    (tmp_path / "docs" / "prereg.md").write_text(prereg.replace(PREREG_VALUES[0], ""))
    assert len(threshold_problems(tmp_path)) == 1  # one threshold line gone
    for slot in ["[X]", "[XX]", "[n]", "___", "TBD", "[XXXX]", "<X>", "{X}", "[ ]", "[?]", "[X%]", "[0.X]", "XX%",
                 "[value]"]:
        (tmp_path / "docs" / "prereg.md").write_text(prereg + f"\n- extra within {slot}\n")
        assert threshold_problems(tmp_path), slot
    (tmp_path / "docs" / "prereg.md").write_text(prereg)
    (tmp_path / f"{NAME} PRD.md").write_text(prd + "\n- something within [X]%\n")
    assert threshold_problems(tmp_path), "a slot in the PRD"


def measured_runs_exist(root: Path) -> bool:
    raw = root / "results" / "raw"
    return raw.is_dir() and any(p.is_file() for p in raw.rglob("*"))


def prereg_problem(root: Path) -> str | None:
    """The guard: measured runs may exist only once prereg has no unfilled slot."""
    prereg = (root / "docs" / "prereg.md").read_text()
    if measured_runs_exist(root) and (PLACEHOLDER.search(prereg) or not prereg.strip()):
        return "docs/prereg.md is unfilled but results/raw has runs"
    return None


def test_prereg_filled_before_any_measured_run():
    assert prereg_problem(ROOT) is None


def test_prereg_guard_trips(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "prereg.md").write_text("spread within [X]%. Committed on: (date)")
    assert prereg_problem(tmp_path) is None  # no runs yet: an unfilled prereg is allowed
    (tmp_path / "results" / "raw").mkdir(parents=True)
    (tmp_path / "results" / "raw" / "run1.jsonl").write_text("{}")
    assert prereg_problem(tmp_path) is not None  # runs plus unfilled prereg: blocked
    (tmp_path / "docs" / "prereg.md").write_text("spread within 5%. Committed on: 2026-12-05")
    assert prereg_problem(tmp_path) is None
    (tmp_path / "docs" / "prereg.md").write_text("")
    assert prereg_problem(tmp_path) is not None
