import datetime
import os
import subprocess

import pytest

from mozuk import decisions, handoff, history_index, hook
from mozuk.config import load_config
from mozuk.paths import canon, long_path, norm_project

WIN = os.name == "nt"


def short_form(path):
    """The 8.3 short path of an existing folder, or None when the volume has short names off."""
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    s = buf.value if 0 < n < len(buf) else ""
    return s if s and s.lower() != str(path).lower() and "~" in s else None


@pytest.fixture
def long_dir(tmp_path):
    d = tmp_path / "a folder with a long name for the test"
    d.mkdir()
    return d


@pytest.mark.skipif(not WIN, reason="8.3 short names are a Windows thing")
def test_real_short_path_and_long_path_are_one_project(long_dir):
    short = short_form(long_dir)
    if short is None:
        pytest.skip("8.3 short names are off on this volume")
    assert "~" in os.path.basename(short)
    assert norm_project(short) == norm_project(long_dir)
    assert "~" not in os.path.basename(long_path(short))
    assert canon(short) != short and norm_project(canon(short)) == norm_project(long_dir)


def test_missing_path_falls_back_to_the_old_key_and_never_raises():
    assert norm_project(r"C:\Nope\USERNA~2\My Repo" + "\\") == "c:/nope/userna~2/my repo"
    assert long_path(r"C:\Nope\USERNA~2\x") == r"C:\Nope\USERNA~2\x"
    for odd in (None, "", "\0bad", "a" * 40000, 5, "My chat title", "docs"):
        norm_project(odd)
        assert canon(odd) == str(odd or "")  # not an existing absolute path: stored as written


def test_canon_keeps_a_long_path_exactly_as_written(long_dir):
    as_written = str(long_dir).upper().replace("\\", "/") if WIN else str(long_dir)
    if norm_project(as_written) == as_written.replace("\\", "/").rstrip("/").lower():
        assert canon(as_written) == as_written  # same folder, already long: no churn in the index


def test_junction_or_symlink_and_its_target_are_one_project(tmp_path, long_dir):
    link = tmp_path / "link"
    if WIN:
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(long_dir)], capture_output=True)
        if r.returncode != 0:
            pytest.skip("cannot create a junction here")
    else:
        os.symlink(long_dir, link)
    assert norm_project(link) == norm_project(long_dir)
    assert norm_project(link) != str(link).replace("\\", "/").lower()


def iso(days_ago=0.0):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%S")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setattr(hook, "_take_lock", lambda lock: False)
    return load_config()


def seed(cfg, project, cid="c1", fts=True):
    conn = decisions.open_db(cfg["data_dir"])
    with conn:
        cur = conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, line, part, text) "
                           "VALUES(?,'code','s1',?,?,'user',1,0,'fix the pineapple bug')", (cid, project, iso()))
        if fts:
            conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)",
                         (cur.lastrowid, "fix the pineapple bug", project))
        conn.execute("INSERT INTO decision(id, project, ts, line, text, real) VALUES(?,?,?,1,'use sqlite here','y')",
                     ("d" + cid[1:], project, iso()))
    conn.close()


@pytest.mark.skipif(not WIN, reason="8.3 short names are a Windows thing")
def test_handoff_finds_the_repo_from_a_short_path_cwd(env, long_dir):
    short = short_form(long_dir)
    if short is None:
        pytest.skip("8.3 short names are off on this volume")
    seed(env, str(long_dir))
    text = handoff.block(env, short)  # the hook started in the short form of the same folder
    assert text and "pineapple" in text


@pytest.mark.skipif(not WIN, reason="8.3 short names are a Windows thing")
def test_migration_dry_run_counts_then_apply_rewrites_chunk_fts_and_decision(env, long_dir):
    short = short_form(long_dir)
    if short is None:
        pytest.skip("8.3 short names are off on this volume")
    seed(env, short)
    seed(env, "A chat title", cid="c2")
    dry = history_index.migrate_projects(env["data_dir"])
    assert dry == {"scanned": 2, "projects": 1, "chunks": 1, "decisions": 1, "applied": False}
    conn = decisions.open_db(env["data_dir"])
    assert conn.execute("SELECT project FROM chunk WHERE id='c1'").fetchone()[0] == short  # dry run changed nothing
    conn.close()
    assert history_index.migrate_projects(env["data_dir"], apply=True)["applied"]
    conn = decisions.open_db(env["data_dir"])
    stored = conn.execute("SELECT project FROM chunk WHERE id='c1'").fetchone()[0]
    assert "~" not in os.path.basename(stored) and norm_project(stored) == norm_project(long_dir)
    assert conn.execute("SELECT project FROM chunk WHERE id='c2'").fetchone()[0] == "A chat title"
    assert conn.execute("SELECT project FROM decision WHERE id='d1'").fetchone()[0] == stored
    assert conn.execute("SELECT COUNT(*) FROM chunk_fts WHERE chunk_fts MATCH 'pineapple'").fetchone()[0] == 2
    conn.close()
    assert history_index.migrate_projects(env["data_dir"])["projects"] == 0  # nothing left: run once
    assert history_index.migrate_projects(env["data_dir"])["scanned"] == 2  # still scanned, nothing changed
    assert "pineapple" in handoff.block(env, str(long_dir))


def test_migration_on_long_paths_changes_nothing(env, long_dir):
    seed(env, str(long_dir))
    assert history_index.migrate_projects(env["data_dir"], apply=True) == {
        "scanned": 1, "projects": 0, "chunks": 0, "decisions": 0, "applied": True}


@pytest.mark.skipif(not WIN, reason="8.3 short names are a Windows thing")
def test_router_hook_finds_project_mcp_servers_whichever_way_the_path_is_spelled(tmp_path, long_dir):
    import json

    from mozuk.forge import routerhook
    short = short_form(long_dir)
    if short is None:
        pytest.skip("8.3 short names are off on this volume")
    home = tmp_path / "home" / ".claude"
    home.mkdir(parents=True)
    cfg = tmp_path / "home" / ".claude.json"
    cfg.write_text(json.dumps({"projects": {str(long_dir): {"mcpServers": {"demo": {}}}}}))
    assert "demo" in routerhook.Installed(home, short).mcp()  # hook cwd short, key long
    cfg.write_text(json.dumps({"projects": {short: {"mcpServers": {"demo": {}}}}}))
    assert "demo" in routerhook.Installed(home, str(long_dir)).mcp()  # key short, hook cwd long
    assert "demo" not in routerhook.Installed(home, str(tmp_path)).mcp()  # another folder still does not match
