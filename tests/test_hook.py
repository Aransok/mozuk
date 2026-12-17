import os
import time

import pytest

from mozuk import hook
from mozuk.hook import lock_path, session_start


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    return tmp_path / "data"


class FakeProc:
    pid = os.getpid()


def test_fast_and_exit_zero_with_slow_child(env, monkeypatch):
    calls = []
    monkeypatch.setattr(hook.subprocess, "Popen", lambda *a, **k: calls.append(a) or FakeProc())
    t = time.time()
    assert session_start() == 0
    assert time.time() - t < 1
    assert len(calls) == 1


def test_popen_failure_warns_and_exits_zero(env, monkeypatch, capsys):
    def boom(*a, **k):
        raise OSError("nope")
    monkeypatch.setattr(hook.subprocess, "Popen", boom)
    assert session_start() == 0
    assert "warning" in capsys.readouterr().err
    assert not lock_path(env).exists()


def test_live_lock_blocks_second_spawn(env, monkeypatch):
    calls = []
    monkeypatch.setattr(hook.subprocess, "Popen", lambda *a, **k: calls.append(a) or FakeProc())
    session_start()
    session_start()
    assert len(calls) == 1


def test_stale_lock_replaced(env, monkeypatch):
    lock = lock_path(env)
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{os.getpid()} {time.time() - 3 * 3600}")
    calls = []
    monkeypatch.setattr(hook.subprocess, "Popen", lambda *a, **k: calls.append(a) or FakeProc())
    session_start()
    assert len(calls) == 1


def test_dead_pid_lock_replaced(env, monkeypatch):
    lock = lock_path(env)
    lock.parent.mkdir(parents=True)
    lock.write_text(f"999999999 {time.time()}")
    calls = []
    monkeypatch.setattr(hook.subprocess, "Popen", lambda *a, **k: calls.append(a) or FakeProc())
    session_start()
    assert len(calls) == 1


def test_detached_spawns_use_a_hidden_console(tmp_path, monkeypatch):
    """Windows: DETACHED_PROCESS leaves the worker without a console, so every program it starts (git, restic,
    python) opens a visible window. CREATE_NO_WINDOW gives it a hidden console that its children share."""
    import subprocess
    from pathlib import Path

    from mozuk import hook, live
    from mozuk.forge import routerhook
    for mod in (hook, live, routerhook):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "DETACHED_PROCESS" not in src, mod.__name__
        assert "CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP" in src, mod.__name__
    if not hasattr(subprocess, "CREATE_NO_WINDOW"):
        return
    seen = {}

    class FakePopen:
        def __init__(self, cmd, **kw):
            seen.update(kw)
            self.pid = 1
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    (tmp_path / "archive").mkdir()
    hook._spawn(tmp_path)
    assert seen["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert not seen["creationflags"] & subprocess.DETACHED_PROCESS


def test_session_start_finishes_a_deferred_install_import_only_when_ram_is_free(tmp_path, monkeypatch):
    from mozuk import hook, ram
    data = tmp_path / "data"
    (data / "archive").mkdir(parents=True)
    monkeypatch.setenv("MOZUK_DATA", str(data))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.chdir(tmp_path)
    spawned = []

    class P:
        pid = 1
    monkeypatch.setattr(hook, "_spawn", lambda d, args=("archive",): spawned.append(args) or P())
    monkeypatch.setattr(hook, "_take_lock", lambda lock: True)
    hook.session_start()
    assert spawned[-1] == ("archive",)  # no marker: the usual archive
    (data / "install-import-pending").write_text("deferred\n")
    monkeypatch.setattr(ram, "free_ram", lambda: 1024 ** 3 // 2)
    hook.session_start()
    assert spawned[-1] == ("archive",)  # marker, RAM still low: wait
    monkeypatch.setattr(ram, "free_ram", lambda: 8 * 1024 ** 3)
    hook.session_start()
    assert spawned[-1] == ("install", "--import-only")  # marker and RAM free: finish the import in the background


def test_session_start_returns_fast_while_the_deferred_import_runs_in_the_background(tmp_path, monkeypatch, capsys):
    """The import is a detached process, never part of the hook's blocking path: with the import pending and the RAM
    free, SessionStart still returns in under 2 s while a 30-second stand-in for the import keeps running."""
    import subprocess
    import sys
    import time

    from mozuk import hook, ram
    data = tmp_path / "data"
    (data / "archive").mkdir(parents=True)
    (data / "install-import-pending").write_text("deferred\n")
    monkeypatch.setenv("MOZUK_DATA", str(data))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ram, "free_ram", lambda: 8 * 1024 ** 3)
    real_popen, seen, procs = subprocess.Popen, [], []

    def sleeper(cmd, **kw):  # the real detached-process flags, a slow stand-in for the import
        seen.append(cmd)
        procs.append(real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kw))
        return procs[-1]
    monkeypatch.setattr(hook.subprocess, "Popen", sleeper)
    t = time.monotonic()
    try:
        assert hook.session_start() == 0
        took = time.monotonic() - t
        assert took < 2, f"SessionStart took {took:.1f}s with the import pending"
        assert seen[-1][-2:] == ["install", "--import-only"]  # it is the import that was started
        assert procs[-1].poll() is None  # and it is still running after the hook returned
    finally:
        for p in procs:
            p.kill()
            p.wait()
