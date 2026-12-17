"""scripts/pre_push.py: the fast subset maps changed files to their test files."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("pre_push", Path(__file__).resolve().parents[1] / "scripts" / "pre_push.py")
pre_push = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pre_push)


def test_subset_maps_modules_and_keeps_changed_tests():
    got = pre_push.subset(["src/mozuk/history_rerank.py", "tests/test_cli.py", "scripts/no_tests_here.py", "README.md"])
    assert got == ["tests/test_cli.py", "tests/test_history_rerank.py"]
