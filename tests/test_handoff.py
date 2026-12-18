import datetime
import os

import pytest

from mozuk import decisions, handoff, hook
from mozuk.config import load_config


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setattr(hook, "_take_lock", lambda lock: False)  # no archive child
    repo = tmp_path / "my repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    return repo


def iso(days_ago):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def seed(repo, days_ago=0, task="fix the login bug", project=None, n_dec=3):
    cfg = load_config()
    conn = decisions.open_db(cfg["data_dir"])
    proj = project or str(repo).replace("/", "\\").upper()  # the index form differs from the hook's cwd
    with conn:
        conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, line, part, text) "
                     "VALUES('c1','code','s1',?,?,'user',1,0,?)", (proj, iso(days_ago), task))
        for i in range(n_dec):
            conn.execute("INSERT INTO decision(id, project, ts, line, text, real) VALUES(?,?,?,?,?,'y')",
                         (f"d{i}", proj, iso(days_ago + i), i, f"decision number {i} use sqlite"))
    conn.close()


def run(capsys):
    assert hook.session_start() == 0
    return capsys.readouterr().out


def test_names_last_task_decisions_and_stays_in_cap(env, capsys):
    seed(env)
    out = run(capsys)
    assert "fix the login bug" in out
    assert out.count("decision (") == 3
    assert "more: mozuk_history" in out
    assert len(out.split()) * 1.5 <= 300


def test_no_history_prints_nothing(env, capsys):
    seed(env, project="some-other-repo")
    assert run(capsys) == ""


def test_no_index_prints_nothing(env, capsys):
    assert run(capsys) == ""


def test_off_switch(env, capsys, tmp_path, monkeypatch):
    seed(env)
    cfg = tmp_path / "c.toml"
    cfg.write_text("[handoff]\nenabled = false\n")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg))
    assert run(capsys) == ""


def test_stale_index_says_indexed_until(env, capsys):
    seed(env, days_ago=5)
    out = run(capsys)
    assert f"history indexed until {iso(5)[:10]}" in out
    assert "no history" not in out.lower()


def test_fresh_index_has_no_stale_line(env, capsys):
    seed(env)
    assert "indexed until" not in run(capsys)


def test_notes_md_fresh_is_used(env, capsys):
    seed(env, days_ago=2)
    note = env / ".claude" / "notes.md"
    note.parent.mkdir()
    note.write_text("ship the parser\nNext step: write the docs\n")
    out = run(capsys)
    assert "next step: write the docs" in out
    assert "newer work since" not in out and "notes:" in out


def test_notes_md_older_is_flagged_not_trusted(env, capsys):
    seed(env, days_ago=0)
    note = env / ".claude" / "notes.md"
    note.parent.mkdir()
    note.write_text("old plan\nNext step: stale thing\n")
    old = (datetime.datetime.now() - datetime.timedelta(days=3)).timestamp()
    os.utime(note, (old, old))
    out = run(capsys)
    assert "newer work since" in out
    assert "stale thing" not in out


def test_failure_warns_and_exits_zero(env, capsys, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bad index")
    monkeypatch.setattr(handoff, "block", boom)
    assert hook.session_start() == 0
    assert "mozuk: hook warning: bad index" in capsys.readouterr().err


def test_block_matches_the_index_path_form_and_falls_back_to_the_last_reply(env):
    cfg = load_config()
    conn = decisions.open_db(cfg["data_dir"])
    with conn:
        conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, line, part, text) "
                     "VALUES('a1','code','s9',?,?,'assistant',2,0,'HERON-42 done. Next, write the fusion test.')",
                     (str(env).replace("/", "\\").upper(), iso(0)))
    conn.close()
    out = handoff.block(cfg, str(env).replace("\\", "/") + "/")
    assert "last task: HERON-42" in out and "next step: write the fusion test" in out
    assert "more: mozuk_history" in out and "notes:" not in out  # no .claude/notes.md here: never a path to nothing


def _live(conn, cid, doc, repo, role, line, text, ts):
    conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, line, part, archive_path, text) "
                 "VALUES(?,?,?,?,?,?,?,0,'live',?)", (cid, "code", doc, str(repo).replace("/", "\\").upper(), ts, role, line, text))


@pytest.fixture
def two_sessions(env, monkeypatch):
    """The index form of a repo (backslashes, upper case), a live-only previous session and the caller's own session."""
    conn = decisions.open_db(load_config()["data_dir"])
    with conn:
        _live(conn, "l1", "prev", env, "user", 1, "add a pineapple comment to the build script", iso(0.02))
        _live(conn, "l2", "prev", env, "assistant", 2, "Added the pineapple comment; ruff passes.", iso(0.02))
        _live(conn, "l3", "now", env, "user", 1, "what were we doing?", iso(0))
        _live(conn, "l4", "other", "elsewhere/repo", "user", 1, "unrelated banana work", iso(0.01))
    conn.close()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "now")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(env))
    return env


@pytest.mark.parametrize("q", [
    "what were we doing?", "where did we leave off", "Where were we", "what's next", "continue", "last time",
    "къде спряхме", "на какво работихме последния път", "какво правехме", "kude spryahme", "kakvo pravehme", "kakvo sledva"])
def test_recency_questions_are_detected(q):
    assert handoff.is_recency_question(q)


@pytest.mark.parametrize("q", [
    "what did we decide about the router hook", "continue the refactor of the parser please now",
    "last time we talked about the sticker design for the shop", "discontinue it", "", "where did we put the config file"])
def test_topical_questions_are_not_recency(q):
    assert not handoff.is_recency_question(q)


def test_recency_lists_the_previous_live_session_and_skips_the_callers_own(two_sessions):
    text, n = handoff.recent(load_config(), two_sessions)
    assert n == 1 and "pineapple comment to the build script" in text and "Added the pineapple comment" in text
    assert "what were we doing" not in text and "banana" not in text


def test_mozuk_history_routes_a_recency_question_to_the_recent_sessions(two_sessions):
    from mozuk import history_index, mcp_server
    tr = {}
    out = mcp_server._history(load_config(), history_index, tr, "what were we doing?", None, None, None, None, 6, False)
    assert tr["path"] == "recency" and "pineapple comment" in out
    tr = {}  # a filter means the caller wants a search
    mcp_server._history(load_config(), history_index, tr, "what were we doing?", None, "other", None, None, 6, False)
    assert tr["path"] != "recency"
