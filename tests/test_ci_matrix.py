"""R4 of specs/safety-0.1.x.md: Python 3.13 is tested and no OS may fail without failing the run."""
from pathlib import Path

CI = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


def test_python_313_is_in_the_matrix():
    assert '"3.13"' in CI


def test_no_job_is_allowed_to_fail():
    assert "continue-on-error" not in CI
