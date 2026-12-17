"""The pre-push hook run from a linked worktree must not let the tests' git commands reach the real repo. A real push
through a real hook, all in a temp folder: the inner test does what broke the lab (git init, git config, commit)."""
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

INNER = '''import subprocess

import pytest


def _git(path, *a):
    subprocess.run(["git", "-C", str(path), *a], check=True, capture_output=True)


def test_makes_its_own_repo(tmp_path):
    _git(tmp_path, "init", "-q")
    for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("core.hooksPath", str(tmp_path / "off"))):
        _git(tmp_path, "config", k, v)
    (tmp_path / "f").write_text("x")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init")


@pytest.mark.timing
def test_timing_run_has_one_test():
    pass
'''

# the real hook's main(), minus what needs the network or the lab's RAM floor
HOOK = '''import sys
sys.path.insert(0, {scripts!r})
import pre_push
from pathlib import Path
pre_push.ROOT = Path({root!r})
pre_push.PY = sys.executable
pre_push.audit = lambda: 0
pre_push.ram.SUITE_FLOOR = 0
sys.exit(pre_push.main())
'''


def git(path, *args):
    r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.strip()


def config(repo):
    keys = ("core.bare", "core.hooksPath", "user.name", "user.email")
    return {k: subprocess.run(["git", "-C", str(repo), "config", "--local", "--get", k], capture_output=True,
                              text=True).stdout.strip() for k in keys}


def test_push_from_a_linked_worktree_leaves_the_main_repo_config_alone(tmp_path, monkeypatch):
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    main, remote, tree = tmp_path / "main", tmp_path / "remote.git", tmp_path / "linked"
    main.mkdir()
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True)
    git(main, "init", "-q", "-b", "main")
    git(main, "config", "user.name", "Real Author")
    git(main, "config", "user.email", "real@example.com")
    (main / "tests").mkdir()
    (main / "tests" / "test_inner.py").write_text(INNER, "utf-8")
    (main / "pytest.ini").write_text("[pytest]\nmarkers =\n    timing: slow\n", "utf-8")
    git(main, "add", "-A")
    git(main, "commit", "-q", "-m", "one")
    git(main, "remote", "add", "origin", str(remote))
    git(main, "worktree", "add", "-q", "-b", "side", str(tree))
    hook_py = tmp_path / "hook.py"
    hook_py.write_text(HOOK.format(scripts=str(SCRIPTS), root=str(tree)), "utf-8")
    hook = main / ".git" / "hooks" / "pre-push"
    hook.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "{hook_py.as_posix()}"\n', "utf-8", newline="\n")
    hook.chmod(0o755)
    before = config(main)
    git(tree, "push", "-q", "origin", "side")
    assert config(main) == before
    assert git(main, "log", "-1", "--format=%s", "side") == "one"  # and no test commit landed on the branch
