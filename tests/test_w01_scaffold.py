"""W0.1 checks: required documents exist, and prereg is filled before any measured run."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "GPU Cluster Scheduler"
# [X]-style slots, an unfilled date, and TBD/TODO markers all count as unfilled.
PLACEHOLDER = re.compile(r"\[[A-Za-z? ]*\]|<[A-Za-z?]+>|\{[A-Za-z?]+\}|_{3,}|\(date\)|\bTBD\b|\bTODO\b")


def test_required_documents_exist():
    for rel in [f"{NAME} PRD.md", f"{NAME} Tech Spec.md", "LICENSE", "DATA_CARD.md", "docs/prereg.md",
                "docs/compute-log.md", "docs/decisions.md", "docs/lessons.md", "changelog.md"]:
        assert (ROOT / rel).is_file(), f"missing {rel}"
    assert "Apache License" in (ROOT / "LICENSE").read_text() and "Version 2.0" in (ROOT / "LICENSE").read_text()


def measured_runs_exist(root: Path) -> bool:
    raw = root / "results" / "raw"
    return raw.is_dir() and any(p.is_file() for p in raw.rglob("*"))


def prereg_problem(root: Path) -> str | None:
    """The guard: measured runs may exist only once prereg has no unfilled slot."""
    prereg = (root / "docs" / "prereg.md").read_text()
    if measured_runs_exist(root) and PLACEHOLDER.search(prereg):
        return "docs/prereg.md still has placeholders but results/raw has runs"
    return None


def test_prereg_has_no_placeholders_now():
    found = PLACEHOLDER.findall((ROOT / "docs" / "prereg.md").read_text())
    assert not found, f"docs/prereg.md has unfilled slots: {found}"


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
    for slot in ["[XX]", "[n]", "___", "TBD", "[XXXX]", "<X>", "{X}", "[ ]", "[?]"]:
        (tmp_path / "docs" / "prereg.md").write_text(f"spread within {slot}%")
        assert prereg_problem(tmp_path) is not None, slot
