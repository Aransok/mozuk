# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pre-push check (private repo: tests run here, not on GitHub). ruff, pip-audit on the locked core and forge
dependencies, then the full pytest suite.

Installed by `pre-commit install --hook-type pre-push` (see .pre-commit-config.yaml). Below the suite's free-RAM floor
it runs the fast subset instead: the test files of the Python files this push changes, with a clear warning.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ["PYTHONPATH"] = str(ROOT / "src")  # test this checkout, not the one the venv was installed from
from mozuk import ram  # noqa: E402

PY = next((str(v) for v in (ROOT / ".venv" / "Scripts" / "python.exe", ROOT / ".venv" / "bin" / "python") if v.exists()),
          sys.executable)  # the venv has ruff and pytest; the hook itself may start on the system python


def clean_git_env(env=os.environ):
    """Git hands a hook GIT_DIR (and in a linked worktree it points into the real repo). Every git command a test runs
    in its own temp folder would then write to that repo instead: core.bare, hooksPath, the author, commits."""
    for name in [n for n in env if n.startswith("GIT_")]:
        del env[name]


def changed():
    for base in ("@{u}", "origin/main"):
        r = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"], cwd=ROOT, capture_output=True, text=True)
        if r.returncode == 0:
            return [f for f in r.stdout.split() if f.endswith(".py")]
    return []


def subset(files):
    """Test files for the changed files: changed tests themselves, and tests/test_<module>*.py for changed modules."""
    out = set()
    for f in files:
        p = Path(f)
        if p.parts[:1] == ("tests",) and p.name.startswith("test_"):
            out.add(f)
        elif p.suffix == ".py":
            out.update(str(t.relative_to(ROOT)).replace("\\", "/") for t in (ROOT / "tests").glob(f"test_{p.stem}*.py"))
    return sorted(t for t in out if (ROOT / t).exists())


def audit(run=subprocess.run):
    """1 when pip-audit finds a known vulnerability in the locked dependencies; a check that cannot run only warns."""
    uv = shutil.which("uv")
    if not uv:
        print("pre-push WARNING: uv not found, pip-audit skipped", file=sys.stderr)
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "locked.txt"
        r = run([uv, "export", "--quiet", "--frozen", "--extra", "forge", "--no-emit-project", "-o", str(req)], cwd=ROOT,
                capture_output=True, text=True)
        if not r.returncode:
            r = run([uv, "tool", "run", "pip-audit", "-r", str(req), "--require-hashes", "--disable-pip"], cwd=ROOT,
                    capture_output=True, text=True)
        if not r.returncode:
            return 0
        text = r.stdout + r.stderr
        print(text.strip()[-2000:], file=sys.stderr)
        if "known vulnerabilit" in text:
            return 1
        print("pre-push WARNING: pip-audit could not run (offline?), dependencies not checked", file=sys.stderr)
        return 0


def main():
    clean_git_env()
    if subprocess.run([PY, "-m", "ruff", "check", "."], cwd=ROOT).returncode or audit():
        return 1
    free = ram.free_ram()
    if free >= ram.SUITE_FLOOR:
        fast = subprocess.run([PY, "-m", "pytest", "-q", "-n", "auto", "-m", "not timing"], cwd=ROOT).returncode
        return fast or subprocess.run([PY, "-m", "pytest", "-q", "-m", "timing"], cwd=ROOT).returncode
    tests = subset(changed())
    print(f"pre-push WARNING: {free / 1024 ** 3:.2f} GB RAM free, the full suite needs {ram.SUITE_FLOOR / 1024 ** 3:g} GB. "
          f"Running only the fast subset ({len(tests)} test files for the changed code). Run the full suite before the "
          f"next release.", file=sys.stderr)
    if not tests:
        return 0
    return subprocess.run([PY, "-m", "pytest", "-q", *tests], cwd=ROOT).returncode


if __name__ == "__main__":
    sys.exit(main())
