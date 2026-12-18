"""`mozuk why <file>` (specs/why.md Y1-Y4). Fake index and a fake git runner, never the real config."""
import pytest
from mozuk import decisions, why
from mozuk import history_index as hi


def _chunk(conn, i, text, project="/w/shop", ts="2026-12-01T10:00:00Z", role="assistant"):
    cur = conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, text, hash) VALUES(?,?,?,?,?,?,?,?)",
                       (f"c{i}", "code", f"d{i}", project, ts, role, text, f"h{i}"))
    conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)", (cur.lastrowid, text, project))


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    data = tmp_path / "data"
    conn = decisions.open_db(data)
    with conn:
        _chunk(conn, 1, "Fixed the CSRF error: static/js/cart.js now sends X-CSRFToken.", ts="2026-12-02T10:00:00Z")
        _chunk(conn, 2, "The cart page and the js bundle are slow.")  # words, not the file
        _chunk(conn, 3, "cart.js in the other repo", project="/w/other")
        conn.execute("INSERT INTO decision(id, ts, text, real) VALUES('d1', '2026-11-30', 'Keep cart.js framework-free.', 'y')")
        conn.execute("INSERT INTO decision(id, ts, text, real) VALUES('d2', '2026-11-29', 'cart.js noise', 'n')")
    conn.close()
    return {"data_dir": data}


def git_ok(cmd, **kw):
    assert cmd[0] == "git" and "log" in cmd and "--follow" in cmd  # Y1: only git log
    return type("R", (), {"returncode": 0, "stdout": "2026-12-02\tabc123\tcart: send the CSRF header\n"})()


def test_three_sources_newest_first_and_only_the_file(cfg, tmp_path):
    out = why.answer(cfg, tmp_path / "static" / "js" / "cart.js", runner=git_ok)
    assert "2 session mention(s), 1 decision(s), 1 commit(s)" in out
    assert "Keep cart.js framework-free" in out and "noise" not in out
    assert "abc123 cart: send the CSRF header" in out and "X-CSRFToken" in out
    assert "bundle are slow" not in out  # Y2


def test_project_filter(cfg, tmp_path):
    out = why.answer(cfg, "cart.js", project="/w/shop", runner=git_ok)
    assert "1 session mention(s)" in out and "other repo" not in out


def test_no_git_no_history(tmp_path):
    def no_git(cmd, **kw):
        raise FileNotFoundError("git")
    out = why.answer({"data_dir": tmp_path / "none"}, "x.py", runner=no_git)
    assert "nothing in your history" in out


def test_small_and_scrubbed(cfg, tmp_path):
    key = "sk_" + "live_" + "WhyCanary1234567890ab"
    conn = hi.open_db(cfg["data_dir"])
    with conn:
        for i in range(10, 60):
            _chunk(conn, i, f"cart.js again {key} " + "x " * 200)
    conn.close()
    out = why.answer(cfg, "cart.js", runner=git_ok)
    assert len(out.encode()) <= why.MAX_BYTES + 100 and key not in out


def test_the_asking_session_is_not_a_mention(cfg, monkeypatch):
    """Found on Doan's laptop 15 Dec: the Claude Code session running `mozuk why` counted its own prompt."""
    monkeypatch.setattr(hi, "own_docs", lambda conn: {"d1"})
    out = why.answer(cfg, "cart.js", runner=git_ok)
    assert "1 session mention(s)" in out and "X-CSRFToken" not in out
