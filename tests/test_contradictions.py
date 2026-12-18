import datetime

import pytest

from mozuk import contradictions, decisions, hook
from mozuk.config import load_config

OLD = "Decision: the router hook stays off for now."
NEW = "ok turn the router hook on again."


def iso(days_ago):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%S")


@pytest.mark.parametrize("older,newer,expect", [
    (OLD, NEW, True),  # opposite stance, same topic
    (OLD, "Decision: keep the router hook off.", False),  # same stance
    (OLD, "turn the router hook on in tests", False),  # newer narrows the scope
    ("router hook off for prompts", "router hook on in tests", False),  # two different scopes
    (OLD, "the sticker design is ready", False),  # other topic
    (OLD, "should the router hook be on?", False),  # a question takes no side
])
def test_contradicts(older, newer, expect):
    assert bool(contradictions.contradicts(older, newer)) is expect


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text("[f2]\nenabled = true\n", encoding="utf-8")
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg))
    monkeypatch.setattr(hook, "_take_lock", lambda lock: False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "now")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    return repo


def seed(repo, dec=((OLD, 9),), msgs=(("m1", NEW, 1),)):
    cfg = load_config()
    conn = decisions.open_db(cfg["data_dir"])
    proj = str(repo)
    with conn:
        conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, line, part, text) "
                     "VALUES('c0','code','s0',?,?,'user',1,0,'anchor')", (proj, iso(0.5)))
        for i, (text, ago) in enumerate(dec):
            conn.execute("INSERT INTO decision(id, project, ts, line, text, real) VALUES(?,?,?,?,?,'y')",
                         (f"d{i}", proj, iso(ago), i, text))
        for i, (cid, text, ago) in enumerate(msgs):
            conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, line, part, text) "
                         "VALUES(?,?,?,?,?,'user',?,0,?)", (cid, "code", f"s{cid}", proj, iso(ago), 10 + i, text))
            conn.execute("INSERT INTO chunk_fts(rowid, text, project) SELECT rowid, text, project FROM chunk "
                         "WHERE id=?", (cid,))
    conn.close()
    return cfg


def test_message_overturns_decision(env):
    cfg = seed(env)
    found = contradictions.pairs(cfg, like="repo")
    assert [p["kind"] for p in found] == ["message"]
    assert "router hook" in contradictions.line(found[0])


def test_quote_of_the_decision_is_not_a_contradiction(env):
    cfg = seed(env, msgs=(("m1", "you said: " + OLD + " but turn the router hook on", 1),))
    assert contradictions.pairs(cfg, like="repo") == []


def test_decision_vs_decision_and_answered_pair_is_settled(env):
    cfg = seed(env, dec=((OLD, 9), ("Decision: turn the router hook on from now.", 2)), msgs=())
    [p] = contradictions.pairs(cfg, like="repo")
    assert p["kind"] == "decision"
    decisions._write(decisions.pairs_path(cfg["data_dir"]), decisions.PAIR_COLS,
                     [{"pair": p["id"], "supersede": "n"}])
    assert contradictions.pairs(cfg, like="repo") == []


def test_mute_and_off_switch(env):
    cfg = seed(env)
    assert contradictions.pairs({**cfg, "f2": {"mute": ["router hook"]}}, like="repo") == []
    assert contradictions.topic_lines({**cfg, "f2": {}}, "router hook") == []


def test_handoff_warns_once(env, capsys):
    seed(env)
    hook.session_start()
    first = capsys.readouterr().out
    assert "contradiction:" in first and len(first) <= 1000
    hook.session_start()
    assert "contradiction:" not in capsys.readouterr().out


def test_topic_lines_every_time(env):
    cfg = seed(env)
    for _ in range(2):
        assert contradictions.topic_lines(cfg, "router hook")[0].startswith("CONTRADICTION: 2")
    assert contradictions.topic_lines(cfg, "sticker design") == []
