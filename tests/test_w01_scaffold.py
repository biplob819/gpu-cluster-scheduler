"""W0.1 checks: required documents exist, and prereg is filled before any measured run."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "GPU Cluster Scheduler"
PLACEHOLDER = re.compile(r"\[[A-Z]\]")


def test_required_documents_exist():
    for rel in [f"{NAME} PRD.md", f"{NAME} Tech Spec.md", "LICENSE", "DATA_CARD.md", "docs/prereg.md",
                "docs/compute-log.md", "docs/decisions.md", "docs/lessons.md", "changelog.md"]:
        assert (ROOT / rel).is_file(), f"missing {rel}"


def test_license_is_apache_2():
    assert "Apache License" in (ROOT / "LICENSE").read_text()


def measured_runs_exist(root: Path) -> bool:
    raw = root / "results" / "raw"
    return raw.is_dir() and any(p.is_file() for p in raw.rglob("*"))


def test_prereg_filled_before_any_measured_run():
    prereg = (ROOT / "docs" / "prereg.md").read_text()
    if measured_runs_exist(ROOT):
        assert not PLACEHOLDER.search(prereg), "docs/prereg.md still has placeholders but results/raw has runs"


def test_prereg_guard_trips(tmp_path):
    (tmp_path / "results" / "raw").mkdir(parents=True)
    assert not measured_runs_exist(tmp_path)
    (tmp_path / "results" / "raw" / "run1.jsonl").write_text("{}")
    assert measured_runs_exist(tmp_path)
    assert PLACEHOLDER.search("spread within [X]%")
