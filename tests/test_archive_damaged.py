"""One damaged archive file never stops the others, and only one process writes the archive at a time."""
import os
import signal
import subprocess
import sys
import time

import pytest
import zstandard

from mozuk import doctor, hook
from mozuk.archive import ArchiveCorrupt, _step, archive_tree, damaged
from mozuk.index_db import open_index
from conftest import append_lines
from test_archive import arch_files, scrubbed, twin, unz


CHILD = ("import os, sys; print(os.getpid(), flush=True)\n"
         "from mozuk.archive import archive_tree\n"
         "print(archive_tree(sys.argv[1], sys.argv[2]).busy, flush=True)")


def run_child(tree, data, **env):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), **env}
    return subprocess.Popen([sys.executable, "-c", CHILD, str(tree.root), str(data)], env=env,
                            stdout=subprocess.PIPE, text=True)


def twins(data, tree):
    """(original, archived) for every session file of the tree."""
    pairs = [(tree.main, twin(data, tree, tree.main))]
    return pairs + [(s, twin(data, tree, s)) for s in tree.session_dir.rglob("*.jsonl")]


def assert_whole(data, tree):
    for src, out in twins(data, tree):
        assert unz(out) == scrubbed(src.read_bytes()), src.name
    conn = open_index(data)
    try:
        for row in conn.execute("SELECT archive_path, archive_bytes FROM file"):
            assert (data / "archive" / row["archive_path"]).stat().st_size == row["archive_bytes"]
    finally:
        conn.close()


def damage(path):
    short = path.read_bytes()[:-5]
    path.write_bytes(short)
    return short


def test_damaged_file_is_set_aside_byte_for_byte(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    t = twin(data, projects_tree, projects_tree.main)
    short = damage(t)

    archive_tree(projects_tree.root, data)

    [kept] = damaged(data)
    assert kept.read_bytes() == short
    assert_whole(data, projects_tree)
    check = doctor._check_damaged({"data_dir": data}, 0)
    assert check.ok is False and kept.name in check.detail


def test_other_files_are_archived_in_the_same_run(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    damage(twin(data, projects_tree, projects_tree.main))
    others = [s for s, _ in twins(data, projects_tree)[1:]]
    assert others
    for src in others:
        append_lines(src, 3)

    rep = archive_tree(projects_tree.root, data)

    assert rep.files_appended == len(others) + 1  # and the rebuilt one
    assert_whole(data, projects_tree)


def test_original_gone_nothing_is_deleted_or_overwritten(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    t = twin(data, projects_tree, projects_tree.main)
    damage(t)
    before = {p: p.read_bytes() for p in arch_files(data)}
    projects_tree.main.unlink()

    archive_tree(projects_tree.root, data)
    archive_tree(projects_tree.root, data)

    assert {p: p.read_bytes() for p in arch_files(data)} == before
    [note] = damaged(data)
    assert note.name.endswith(".no-original")
    check = doctor._check_damaged({"data_dir": data}, 0)
    assert check.ok is False and note.name in check.detail


def test_two_runs_at_the_same_time_only_one_writes(projects_tree, tmp_path):
    data = tmp_path / "data"
    procs = [run_child(projects_tree, data, MOZUK_SLEEP_AT="after_write:3") for _ in range(2)]
    outs = [p.communicate(timeout=120)[0].split() for p in procs]
    assert [p.returncode for p in procs] == [0, 0]
    assert sorted(o[-1] for o in outs) == ["False", "True"]
    assert damaged(data) == []
    assert_whole(data, projects_tree)


def test_twelve_runs_at_once_every_line_once(projects_tree, tmp_path):  # spec A8
    data = tmp_path / "data"
    procs = [run_child(projects_tree, data) for _ in range(12)]
    for p in procs:
        p.communicate(timeout=120)
    assert [p.returncode for p in procs] == [0] * 12
    assert_whole(data, projects_tree)


def test_killed_halfway_the_next_run_repairs(projects_tree, tmp_path):
    data = tmp_path / "data"
    proc = run_child(projects_tree, data, MOZUK_SLEEP_AT="after_write:60")
    pid = int(proc.stdout.readline())  # not proc.pid: a venv launcher has its own
    until = time.time() + 60
    while not any(p.stat().st_size for p in arch_files(data)):
        assert time.time() < until and proc.poll() is None
        time.sleep(0.05)
    os.kill(pid, signal.SIGTERM)  # on Windows: TerminateProcess, no cleanup runs
    proc.wait(timeout=60)

    assert not archive_tree(projects_tree.root, data).busy  # the dead process holds nothing
    assert_whole(data, projects_tree)


def test_stale_row_cannot_add_to_the_index(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    conn = open_index(data)
    try:
        row = dict(conn.execute("SELECT * FROM file WHERE src_path=?", (str(projects_tree.main),)).fetchone())
        row["archive_bytes"] -= 1  # another run counted a piece since this row was read
        with pytest.raises(ArchiveCorrupt):
            _step(conn, data / "archive", row, zstandard.ZstdCompressor().compress(b"x\n"), 1, "", 0)
    finally:
        conn.close()


def test_fresh_empty_lock_is_not_stolen(tmp_path):
    lock = tmp_path / "archive" / "archive.lock"
    lock.parent.mkdir()
    lock.touch()  # another process created it and has not written its pid yet
    assert not hook._take_lock(lock)
    hook.release_lock(lock)
    assert lock.exists()
    os.utime(lock, (0, 0))
    assert hook._take_lock(lock)


def test_session_start_says_it_in_one_line(projects_tree, tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    (data / "archive" / "damaged").mkdir(parents=True)
    (data / "archive" / "damaged" / "x.zst.1.damaged").write_bytes(b"x")
    monkeypatch.setattr(hook, "load_config", lambda: {"data_dir": data, "handoff": {"enabled": False}})
    monkeypatch.setattr(hook, "_take_lock", lambda lock: False)  # no archive child
    hook.session_start()
    assert "1 damaged archive file(s) set aside, run: mozuk doctor" in capsys.readouterr().out


def test_damaged_hint_says_restore_first_and_delete_last(tmp_path):
    keep = tmp_path / "archive" / "damaged"
    keep.mkdir(parents=True)
    (keep / "x.zst.1.damaged").write_bytes(b"x")

    fix = doctor._check_damaged({"data_dir": tmp_path}, 0).fix

    steps = [fix.index(s) for s in ("mozuk archive", "mozuk restore --to", "Only when", "delete")]
    assert steps == sorted(steps)
    assert str(keep) in fix
