"""The guard itself: audit hooks cannot be removed, so each case runs in its own python."""
import os
import subprocess
import sys
from pathlib import Path

TESTS = str(Path(__file__).parent)


def run(code, *args):
    env = {**os.environ, "PYTHONPATH": TESTS}
    return subprocess.run([sys.executable, "-c", "import sys, guard; guard.watch(sys.argv[1])\n" + code, *args],
                          env=env, capture_output=True, text=True, timeout=60)


def test_suite_runs_with_a_fake_home():
    assert Path.home() != Path(os.environ["MOZUK_TEST_REAL_HOME"])
    assert str(Path.home()) == os.environ["MOZUK_TEST_HOME"]


def test_playwright_browsers_stay_findable_under_the_fake_home(tmp_path):
    """Linux and macOS keep the browsers under HOME, so the fake home would hide them."""
    code = ("import os, sys, guard\nsys.platform = sys.argv[1]\nguard.isolate()\n"
            "print(os.environ.get('PLAYWRIGHT_BROWSERS_PATH', 'unset'))")
    env = {**os.environ, "PYTHONPATH": TESTS, "MOZUK_TEST_REAL_HOME": str(tmp_path)}

    def path(platform, **extra):
        env.pop("PLAYWRIGHT_BROWSERS_PATH", None)
        r = subprocess.run([sys.executable, "-c", code, platform], env={**env, **extra},
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    assert path("linux") == str(tmp_path / ".cache" / "ms-playwright")
    assert path("darwin") == str(tmp_path / "Library" / "Caches" / "ms-playwright")
    assert path("win32") == "unset"
    assert path("linux", PLAYWRIGHT_BROWSERS_PATH="mine") == "mine"


def test_a_write_under_the_protected_folder_stops_even_past_except_exception(tmp_path):
    (tmp_path / ".mozuk").mkdir()
    r = run("try:\n    open(sys.argv[1] + '/.mozuk/x', 'w')\nexcept Exception:\n    pass\nprint('went on')", str(tmp_path))
    assert r.returncode != 0 and "RealHomeTouched" in r.stderr and "went on" not in r.stdout
    assert not (tmp_path / ".mozuk" / "x").exists()


def test_a_child_with_the_protected_home_is_stopped(tmp_path):
    r = run("import os, subprocess\nenv = dict(os.environ, HOME=sys.argv[1], USERPROFILE=sys.argv[1])\n"
            "subprocess.run([sys.executable, '-c', 'pass'], env=env)", str(tmp_path))
    assert r.returncode != 0 and "started a child with the real home" in r.stderr


def test_other_folders_stay_usable(tmp_path):
    r = run("open(sys.argv[1] + '/x', 'w').close(); print('ok')", str(tmp_path))
    assert r.returncode == 0 and "ok" in r.stdout
