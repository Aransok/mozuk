"""R2 of specs/safety-0.1.x.md: a decision line says when, where and which id, and 'unconfirmed' without the user's y."""
import re

import pytest

from mozuk import decisions, history_index, hook, mcp_server
from mozuk.config import load_config


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setattr(hook, "_take_lock", lambda lock: False)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    return repo


def test_handoff_decision_line_has_date_source_and_openable_id(env, capsys):
    conn = decisions.open_db(load_config()["data_dir"])
    proj = str(env).replace("/", "\\").upper()
    with conn:
        conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, line, part, text) "
                     "VALUES('abc123def4567890','code','s1',?,'2026-12-06T10:00:00','user',7,0,'we use sqlite')", (proj,))
        conn.execute("INSERT INTO decision(id, source, doc_id, project, ts, line, text, real) "
                     "VALUES('d1','code','s1',?,'2026-12-06T10:00:00',7,'use sqlite','y')", (proj,))
    conn.close()
    assert hook.session_start() == 0
    out = capsys.readouterr().out
    assert "decision (2026-12-06, code, id=abc123def4567890): use sqlite" in out


def test_handoff_falls_back_to_the_decision_id_when_no_chunk(env, capsys):
    conn = decisions.open_db(load_config()["data_dir"])
    proj = str(env).replace("/", "\\").upper()
    with conn:
        conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, line, part, text) "
                     "VALUES('c1','code','s1',?,'2026-12-07T10:00:00','user',1,0,'task')", (proj,))
        conn.execute("INSERT INTO decision(id, source, doc_id, project, ts, line, text, real) "
                     "VALUES('rule9','rules','CLAUDE.md',?,'2026-12-06T10:00:00',3,'no pushes','y')", (proj,))
    conn.close()
    hook.session_start()
    assert "decision (2026-12-06, rules, id=rule9): no pushes" in capsys.readouterr().out


def _hit(i, tier, stance="on", ts="2026-12-01T10:00:00"):
    return {"id": f"id{i}", "ts": ts, "source": "code", "project": "p", "archive_path": "a", "line": i, "role": "user",
            "text": "turn it on", "stance": stance, "tier": tier}


def test_stance_hits_without_a_judged_y_are_unconfirmed():
    out = history_index.format_decisions([_hit(1, 1), _hit(2, 0)], "", "", "what did we decide about x")
    lines = [ln for ln in out.splitlines() if re.match(r"\d{4}-", ln)]
    assert lines[0].endswith("id=id1 unconfirmed")
    assert lines[1].endswith("id=id2")


def test_decided_line_says_unconfirmed_only_for_an_unjudged_statement():
    a = {**_hit(1, 1), "dstate": "decided", "reconfirmed": []}
    b = {**_hit(2, 0), "dstate": "decided", "reconfirmed": []}
    assert "unconfirmed" in history_index.format_decisions([a], "", "", "decide x").splitlines()[0]
    assert "unconfirmed" not in history_index.format_decisions([b], "", "", "decide x").splitlines()[0]


def test_nobody_says_trust_the_newest():
    docs = mcp_server.mozuk_history.__doc__ + mcp_server.mozuk_decisions.__doc__
    assert "trust the newest" not in docs
    assert "same scope" in docs
    src = open(history_index.__file__, encoding="utf-8").read()
    assert "likely wins" not in src
    assert "check it covers the same scope" in src
