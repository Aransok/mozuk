import hashlib
import json
import os
import subprocess
import sys
import time

import pytest
import zstandard

from conftest import append_lines, write_partial_line
from mozuk.archive import CrashInjected, archive_tree
from mozuk.scrub import scrub_text


def unz(p):
    with open(p, "rb") as f:
        return zstandard.ZstdDecompressor().stream_reader(f, read_across_frames=True).read()


def arch_files(data):
    return sorted((data / "archive").rglob("*.zst"))


def twin(data, tree, src):
    sid_dir = next((data / "archive").glob(f"*/*/{tree.sid}"))
    rel = src.name if src == tree.main else src.relative_to(tree.session_dir).as_posix()
    return sid_dir / (rel + ".zst")


def complete(path):
    b = path.read_bytes()
    return b[: b.rfind(b"\n") + 1]


def scrubbed(b):
    return "".join(scrub_text(ln)[0] + "\n" for ln in b.decode().split("\n")[:-1]).encode()


def test_r1_every_file_has_twin(projects_tree, tmp_path):
    data = tmp_path / "data"
    rep = archive_tree(projects_tree.root, data)
    assert rep.files_new == len(projects_tree.files)
    for src in projects_tree.files:
        t = twin(data, projects_tree, src)
        assert t.exists(), src
        b = src.read_bytes()
        if src.suffix == ".png":  # binary content is never stored, only what identifies the file
            note = json.loads(unz(t))
            assert (note["mozuk"], note["name"], note["bytes"], note["sha256"]) == (
                "binary", src.name, len(b), hashlib.sha256(b).hexdigest())
        elif src.suffix == ".jsonl":
            assert unz(t) == scrubbed(b)
        else:
            assert unz(t) == scrub_text(b.decode())[0].encode()
    assert any("subagents/workflows" in p.as_posix() for p in arch_files(data))
    assert any("tool-results" in p.as_posix() for p in arch_files(data))
    assert [p.endswith("shot.png") for p in rep.skipped_binary].count(True) == 1
    ym = twin(data, projects_tree, projects_tree.main).parent.parent  # first line has no timestamp: mtime
    assert (ym.parent.name, ym.name) == tuple(time.strftime("%Y/%m", time.localtime(projects_tree.main.stat().st_mtime)).split("/"))


def test_month_from_first_line_timestamp(tmp_path):
    root = tmp_path / "p" / "proj"
    root.mkdir(parents=True)
    (root / "s1.jsonl").write_text('{"timestamp": "2025-03-04T00:00:00Z"}\n')
    archive_tree(tmp_path / "p", tmp_path / "data")
    assert (tmp_path / "data/archive/2025/03/s1/s1.jsonl.zst").exists()


def test_r2_idempotent_and_append_only(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    t = twin(data, projects_tree, projects_tree.main)
    before = t.read_bytes()
    old_plain = unz(t)
    rep = archive_tree(projects_tree.root, data)
    assert (rep.files_new, rep.files_appended, rep.files_versioned, rep.bytes_in) == (0, 0, 0, 0)
    assert rep.files_unchanged == len(projects_tree.files)
    size = projects_tree.main.stat().st_size
    append_lines(projects_tree.main, 3)
    new_bytes = projects_tree.main.stat().st_size - size
    rep = archive_tree(projects_tree.root, data)
    assert rep.files_appended == 1 and rep.bytes_in == new_bytes
    assert t.read_bytes().startswith(before)
    assert unz(t) == scrubbed(projects_tree.main.read_bytes())
    assert unz(t).startswith(old_plain)


def test_r3_deleted_source_keeps_archive(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    snap = {p: p.read_bytes() for p in arch_files(data)}
    projects_tree.agent_jsonl[0].unlink()
    projects_tree.png.unlink()
    archive_tree(projects_tree.root, data)
    assert snap == {p: p.read_bytes() for p in arch_files(data)}


@pytest.mark.parametrize("point", ["before_write", "mid_frame", "after_write", "after_fsync"])
def test_r13_crash_points(projects_tree, tmp_path, monkeypatch, point):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    append_lines(projects_tree.main, 4)
    write_partial_line(projects_tree.main)
    monkeypatch.setenv("MOZUK_CRASH_AT", point)
    with pytest.raises(CrashInjected):
        archive_tree(projects_tree.root, data)
    monkeypatch.delenv("MOZUK_CRASH_AT")
    archive_tree(projects_tree.root, data)
    t = twin(data, projects_tree, projects_tree.main)
    assert unz(t) == scrubbed(complete(projects_tree.main))
    # the half line arrives its newline later: archived once, then
    with open(projects_tree.main, "ab") as f:
        f.write(b'er", "content": "x"}}\n')
    archive_tree(projects_tree.root, data)
    assert unz(t) == scrubbed(complete(projects_tree.main))


def test_r13_real_kill(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    append_lines(projects_tree.main, 4)
    code = f"from mozuk.archive import archive_tree; archive_tree({str(projects_tree.root)!r}, {str(data)!r})"
    env = dict(os.environ, MOZUK_SLEEP_AT="after_write:30")
    p = subprocess.Popen([sys.executable, "-c", code], env=env)
    t = twin(data, projects_tree, projects_tree.main)
    n = len(t.read_bytes())
    for _ in range(100):  # wait until the frame is on disk, the process is then asleep
        if len(t.read_bytes()) > n:
            break
        time.sleep(0.1)
    assert p.poll() is None
    p.terminate()
    p.wait()
    archive_tree(projects_tree.root, data)
    assert unz(t) == scrubbed(complete(projects_tree.main))


def test_r13_short_archive_is_rebuilt(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    t = twin(data, projects_tree, projects_tree.main)
    t.write_bytes(t.read_bytes()[:-5])
    archive_tree(projects_tree.root, data)
    assert unz(t) == scrubbed(projects_tree.main.read_bytes())


def test_r14_no_secret_values_in_archive_or_log(projects_tree, plant_secrets, tmp_path):
    sub = projects_tree.agent_jsonl[0]
    files = [projects_tree.main, sub, projects_tree.tool_results / "big.txt"]
    planted = plant_secrets(projects_tree, 20, files)
    data = tmp_path / "data"
    rep = archive_tree(projects_tree.root, data)
    blob = b"".join(unz(p) for p in arch_files(data)) + (data / "archive" / "archive.log").read_bytes()
    for _, val, _ in planted:
        assert val.encode() not in blob
    assert sum(rep.scrub_counts.values()) >= 20


def test_rewritten_file_makes_new_version(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    t = twin(data, projects_tree, projects_tree.main)
    old = t.read_bytes()
    projects_tree.main.write_text('{"type": "mode", "mode": "rewritten", "pad": "' + "z" * 5000 + '"}\n')
    rep = archive_tree(projects_tree.root, data)
    v2 = t.with_name(t.name[: -len(".zst")] + ".v2.zst")
    assert rep.files_versioned == 1 and v2.exists()
    assert t.read_bytes() == old
    assert b"rewritten" in unz(v2)
    # whole-file change also versions
    f = projects_tree.tool_results / "small.txt"
    f.write_text("changed\n")
    archive_tree(projects_tree.root, data)
    assert twin(data, projects_tree, f).with_name("small.txt.v2.zst").exists()


def test_file_filter_and_custom_transform(projects_tree, tmp_path):
    data = tmp_path / "data"
    rep = archive_tree(projects_tree.root, data, line_transforms=[str.upper],
                       file_filter=lambda p: p == projects_tree.main)
    assert rep.files_new == 1 and rep.scrub_counts == {}
    assert unz(twin(data, projects_tree, projects_tree.main)) == projects_tree.main.read_bytes().upper()


def test_same_named_non_session_dirs_in_two_projects_do_not_collide(tmp_path):
    """Every project has a memory/ folder that is not a session. Two projects must keep separate archives."""
    root = tmp_path / "projects"
    for proj, text in (("proj-a", "alpha memory"), ("proj-b", "bravo memory")):
        (root / proj / "memory").mkdir(parents=True)
        (root / proj / "memory" / "MEMORY.md").write_text(text, encoding="utf-8")
    data = tmp_path / "data"
    archive_tree(root, data)
    again = archive_tree(root, data)  # second run used to raise ArchiveCorrupt
    assert again.files_new == 0 and again.files_unchanged == 2
    texts = sorted(unz(p).decode() for p in arch_files(data) if p.name.startswith("MEMORY.md"))
    assert texts == ["alpha memory", "bravo memory"]
    paths = [p.relative_to(data / "archive").as_posix() for p in arch_files(data)]
    assert len(paths) == len(set(paths)) == 2


def _no_reads(monkeypatch):
    import mozuk.archive as A
    from pathlib import Path

    def boom(*a, **k):
        raise AssertionError("a no-change run must not read file content")
    monkeypatch.setattr(A, "_head_hash", boom)
    monkeypatch.setattr(Path, "read_bytes", boom)


def test_r2_no_change_run_only_stats(projects_tree, tmp_path, monkeypatch):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    _no_reads(monkeypatch)
    rep = archive_tree(projects_tree.root, data)
    assert (rep.files_new, rep.files_appended, rep.files_versioned, rep.bytes_in) == (0, 0, 0, 0)
    assert rep.files_unchanged == len(projects_tree.files)


def test_r2_touched_file_is_unchanged_then_stat_only(projects_tree, tmp_path, monkeypatch):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    f = projects_tree.tool_results / "small.txt"
    for p in (projects_tree.main, f):
        os.utime(p, (time.time() + 50, time.time() + 50))
    rep = archive_tree(projects_tree.root, data)  # mtime differs: content is checked once
    assert (rep.files_versioned, rep.files_appended, rep.files_new) == (0, 0, 0)
    assert rep.files_unchanged == len(projects_tree.files)
    _no_reads(monkeypatch)
    rep = archive_tree(projects_tree.root, data)  # the new mtime was remembered
    assert rep.files_unchanged == len(projects_tree.files)


def test_r2_same_size_rewrite_with_new_mtime_still_versions(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    for p in (projects_tree.main, projects_tree.tool_results / "small.txt"):
        raw = p.read_bytes()
        p.write_bytes(raw[:-3] + b"XX\n" if p.suffix == ".txt" else b"X" + raw[1:])
        os.utime(p, (time.time() + 99, time.time() + 99))
    rep = archive_tree(projects_tree.root, data)
    assert rep.files_versioned == 2
