"""History router hook (H2 to H6, H8) with a fake embedder. No numpy needed except the prefix check."""
import io
import json
import os
import sqlite3
import struct
import subprocess
import sys
import time

import pytest

from mozuk.forge import router
from mozuk.forge import routerhook as h

LINE = "Similar past tasks went well with: "


def _index(data_dir, rows):
    """rows: [(session id, vector, [tools])]"""
    p = router.router_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p)
    conn.executescript(router._TABLES)
    with conn:
        conn.executemany("INSERT INTO request VALUES(?,?,?,?,?)", [
            (f"k{i}", sid, "ts", json.dumps(tools), struct.pack("4f", *router._unit(v)))
            for i, (sid, v, tools) in enumerate(rows)])
        conn.execute("INSERT INTO meta VALUES('embedder','bge-m3')")
    conn.close()


class Fake:
    def __init__(self, vec=(1, 0, 0, 0), sleep=0.0, fail=None):
        self.vec, self.sleep, self.fail, self.texts, self.warmed = list(vec), sleep, fail, [], 0

    def warm_up(self):
        self.warmed += 1

    def embed(self, text, deadline):
        self.texts.append(text)
        if self.fail:
            raise self.fail
        time.sleep(self.sleep)
        return self.vec


ROWS = [("s1", [1, 0, 0, 0], ["mcp:a", "skill:x"]),
        ("s2", [0.95, 0.31, 0, 0], ["mcp:a", "agent:y"]),
        ("s3", [0, 1, 0, 0], ["mcp:b"])]


@pytest.fixture
def cfg(tmp_path):
    c = {"data_dir": tmp_path / "data", "claude_home": tmp_path / ".claude"}
    _index(c["data_dir"], ROWS)
    return c


def _run(cfg, fake, prompt="please draw the landing page diagram", sid="S", installed=lambda t: True, start=None):
    out = io.BytesIO()
    ev = {"session_id": sid, "transcript_path": "t.jsonl", "cwd": "x", "prompt": prompt}
    assert h.run(io.BytesIO(json.dumps(ev).encode()), out, cfg, fake,
                 time.time() if start is None else start, installed) == 0
    return out.getvalue().decode()


def _log(cfg):
    conn = sqlite3.connect(h.log_path(cfg["data_dir"]))
    try:
        return conn.execute("SELECT fired, reason, tokens, tools, used FROM prompt ORDER BY rowid").fetchall()
    finally:
        conn.close()


def test_strong_match_prints_one_line_and_logs_numbers_only(cfg):
    fake = Fake()
    assert _run(cfg, fake) == LINE + "mcp:a\n"
    assert fake.texts == ["please draw the landing page diagram"]  # bge-m3: no prefix
    (fired, reason, tok, tools, used), = _log(cfg)
    assert (fired, reason, tools, used) == (1, None, '["mcp:a"]', None)
    assert 0 < tok <= 30
    assert b"landing" not in open(h.log_path(cfg["data_dir"]), "rb").read()


def test_votes_and_choose_rules():
    m = [(0.95, "s1", "t", ["mcp:a", "mcp:b", "mcp:c"]), (0.9, "s2", "t", ["mcp:a", "mcp:b", "mcp:c"]),
         (0.85, "s3", "t", ["mcp:b"]), (0.79, "s4", "t", ["mcp:a", "mcp:z"]), (0.78, "s5", "t", ["mcp:z"])]
    v = h.votes(m)
    assert v == {"mcp:a": (2, 0.95), "mcp:b": (3, 0.95), "mcp:c": (2, 0.95)}  # below 0.80 does not count
    assert h.choose(v, lambda t: True) == (["mcp:b", "mcp:a"], None)  # at most 2, most sessions first
    assert h.choose(v, lambda t: t != "mcp:b") == (["mcp:a", "mcp:c"], None)
    assert h.choose(h.votes(m[3:]), lambda t: True) == ([], "weak")
    assert h.choose(h.votes(m[:1]), lambda t: True) == ([], "support")
    assert h.choose(v, lambda t: False) == ([], "not_installed")
    long = {"mcp:" + "q" * 40: (2, 0.9), "mcp:" + "r" * 40: (2, 0.9)}
    assert h.choose(long, lambda t: True) == (["mcp:" + "q" * 40], None)  # two would pass 30 tokens
    assert h.tokens(LINE + "mcp:" + "q" * 40) <= 30
    assert h.choose({"mcp:" + "q" * 80: (2, 0.9)}, lambda t: True) == ([], "too_long")


@pytest.mark.parametrize("vec,installed,reason", [
    ((0, 0, 1, 0), lambda t: True, "weak"),
    ((0, 1, 0, 0), lambda t: True, "support"),
    ((1, 0, 0, 0), lambda t: False, "not_installed"),
])
def test_no_output_unless_every_rule_holds(cfg, vec, installed, reason):
    assert _run(cfg, Fake(vec), installed=installed) == ""
    assert _log(cfg) == [(0, reason, 0, None, None)]


@pytest.mark.parametrize("prompt,reason", [("/commit now please", "slash"), ("yes do it", "short"), ("", "short")])
def test_slash_commands_and_short_replies_are_ignored(cfg, prompt, reason):
    fake = Fake()
    assert _run(cfg, fake, prompt) == ""
    assert fake.texts == []
    assert _log(cfg)[0][:2] == (0, reason)


def test_once_per_session_for_the_same_tool_set(cfg):
    assert _run(cfg, Fake(), sid="A") != ""
    assert _run(cfg, Fake(), sid="A") == ""
    assert _run(cfg, Fake(), sid="B") != ""
    assert [r[:2] for r in _log(cfg)] == [(1, None), (0, "repeat"), (1, None)]


def test_every_fifth_match_is_held_back_as_control(cfg):
    outs = [_run(cfg, Fake(), sid=f"S{i}") for i in range(10)]
    assert [bool(o) for o in outs] == [True] * 4 + [False] + [True] * 4 + [False]
    assert [r[1] for r in _log(cfg)].count("control") == 2
    assert _log(cfg)[4][3] == '["mcp:a"]'  # the control row keeps its tools for the use check


def test_slow_embedder_gives_no_output(cfg):
    assert _run(cfg, Fake(sleep=0.25)) == ""
    assert _log(cfg)[0][:2] == (0, "slow")
    assert _run(cfg, Fake(), start=time.time() - 1) == ""  # Python start already used the budget


def test_dead_or_cold_embedder(cfg):
    dead = Fake(fail=ConnectionRefusedError())
    assert _run(cfg, dead) == ""
    cold = Fake(fail=TimeoutError())  # a cold model does not answer inside the budget
    assert _run(cfg, cold) == ""
    assert (dead.warmed, cold.warmed) == (0, 1)
    assert [r[1] for r in _log(cfg)] == ["down", "timeout"]


def test_real_socket_to_a_closed_port_is_down(cfg):
    assert _run({**cfg, "ollama_url": "http://127.0.0.1:1"}, None) == ""
    assert _log(cfg)[0][1] in ("down", "timeout")


def test_real_socket_times_out_on_a_silent_server(cfg):
    import socket
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)  # accepts, never answers
    try:
        t = time.time()
        o = h.Ollama(f"http://127.0.0.1:{srv.getsockname()[1]}", "bge-m3")
        with pytest.raises(TimeoutError):
            o.embed("x", t + 0.1)
        assert time.time() - t < 0.5
    finally:
        srv.close()


def test_missing_index_and_broken_input_stay_silent(tmp_path):
    c = {"data_dir": tmp_path / "data", "claude_home": tmp_path}
    assert _run(c, Fake()) == ""
    assert _log(c)[0][1] == "no_index"


def _hook(tmp_path, stdin, **env):
    e = {**os.environ, "MOZUK_DATA": str(tmp_path / "data"), "MOZUK_CONFIG": str(tmp_path / "none.toml"), **env}
    return subprocess.run([sys.executable, "-m", "mozuk.forge.routerhook"], input=stdin, capture_output=True, env=e)


def test_process_exits_0_silently_on_garbage_and_off_switch(tmp_path):
    r = _hook(tmp_path, b"not json {")
    assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")
    ev = json.dumps({"session_id": "S", "prompt": "please draw the landing page diagram"}).encode()
    r = _hook(tmp_path, ev, MOZUK_ROUTER_OFF="1")
    assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")
    assert not (tmp_path / "data").exists()  # off means nothing runs, not even the log


def test_hook_imports_stay_light():
    code = ("import sys, os; os.environ['MOZUK_CONFIG'] = 'none.toml'; "
            "from mozuk.forge import routerhook, router; routerhook.config(); "
            "bad = {'numpy', 'zstandard', 'tomllib', 'pathlib', 'urllib.request', 'http.client', 'ssl'} & set(sys.modules); "
            "sys.exit(str(sorted(bad)) if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_installed_reads_plugins_skills_agents_and_mcp(tmp_path):
    home, cwd = tmp_path / ".claude", tmp_path / "proj"
    (home / "plugins").mkdir(parents=True)
    (home / "plugins" / "installed_plugins.json").write_text(json.dumps({"plugins": {"kit@m": [], "context-mode@m": []}}))
    (home / "skills" / "draw").mkdir(parents=True)
    (home / "agents").mkdir()
    (home / "agents" / "helper.md").write_text("x")
    (cwd / ".claude" / "skills" / "local").mkdir(parents=True)
    (cwd / ".mcp.json").write_text(json.dumps({"mcpServers": {"projmcp": {}}}))
    (tmp_path / ".claude.json").write_text(json.dumps({"mcpServers": {"blender": {}},
                                                       "projects": {str(cwd).replace("\\", "/"): {"mcpServers": {"p2": {}}}}}))
    inst = h.Installed(home, str(cwd))
    yes = ["skill:kit:draw", "agent:kit:scout", "skill:draw", "skill:local", "agent:helper", "agent:general-purpose",
           "mcp:blender", "mcp:p2", "mcp:projmcp", "mcp:plugin_context-mode_context-mode", "mcp:claude_ai_Gmail",
           "mcp:claude-in-chrome", "mcp:kit"]
    no = ["skill:gone:draw", "agent:gone:x", "skill:gone", "agent:gone", "mcp:gone", "mcp:plugin_gone_x", "odd:x"]
    assert [t for t in yes if not inst(t)] == []
    assert [t for t in no if inst(t)] == []


def _turn(ts, name, inp=None, agent=None):
    return json.dumps({"type": "assistant", "timestamp": ts, "agentId": agent,
                       "message": {"role": "assistant", "content": [
                           {"type": "tool_use", "id": "t", "name": name, "input": inp or {}}]}})


def test_track_use_on_a_fixture_transcript(tmp_path):
    data = tmp_path / "data"
    t_used, t_sub, t_unused, t_open = (tmp_path / f"{n}.jsonl" for n in ("used", "sub", "unused", "open"))
    t_used.write_text("\n".join([_turn("2026-12-04T10:00:00Z", "mcp__a__go"),  # before the prompt: no
                                 _turn("2026-12-04T10:05:00Z", "Read"),
                                 _turn("2026-12-04T10:06:00.000Z", "Skill", {"skill": "kit:draw"})]), "utf-8")
    t_sub.write_text(_turn("2026-12-04T10:05:00Z", "Agent", {"subagent_type": "x"}), "utf-8")
    (tmp_path / "sub" / "subagents").mkdir(parents=True)
    (tmp_path / "sub" / "subagents" / "agent-1.jsonl").write_text(_turn("2026-12-04T10:05:30Z", "mcp__a__go", agent="1"))
    t_unused.write_text(_turn("2026-12-04T10:00:00Z", "mcp__a__go"), "utf-8")
    t_open.write_text(_turn("2026-12-04T10:00:00Z", "Read"), "utf-8")
    import datetime
    prompt_ts = datetime.datetime(2026, 12, 4, 10, 1, tzinfo=datetime.timezone.utc).timestamp()
    conn = h.open_log(data)
    with conn:
        conn.executemany("INSERT INTO prompt VALUES(?,?,?,?,?,?,?,?,NULL)", [
            (prompt_ts, "s", str(t_used), 1, None, 50, 12, '["skill:kit:draw"]'),
            (prompt_ts, "s", str(t_sub), 0, "control", 50, 0, '["mcp:a"]'),
            (prompt_ts, "s", str(t_unused), 1, None, 50, 12, '["mcp:a"]'),
            (prompt_ts, "s", str(t_open), 1, None, 50, 12, '["mcp:a"]'),
            (prompt_ts, "s", str(t_open), 0, "weak", 50, 0, None)])
    conn.close()
    old = time.time() - 7200
    for p in (t_unused,):
        os.utime(p, (old, old))
    assert h.track_use(data) == {"checked": 3, "used": 2, "open": 1}
    assert [r[4] for r in _log({"data_dir": data})] == [1, 1, 0, None, None]
    assert h.track_use(data) == {"checked": 0, "used": 0, "open": 1}


def test_hook_entry_and_cli(tmp_path, monkeypatch, capsys):
    e = json.loads(h.hook_entry("C:\\x y\\python.exe"))
    (hook,) = e["hooks"]["UserPromptSubmit"][0]["hooks"]
    assert hook["command"] == '"C:/x y/python.exe" -m mozuk.forge.routerhook'
    from mozuk import cli
    monkeypatch.setattr(cli, "load_config", lambda: {"data_dir": tmp_path})
    assert cli.main(["forge", "router", "hook-entry"]) == 0
    assert "UserPromptSubmit" in capsys.readouterr().out
    assert cli.main(["forge", "router", "track"]) == 0
    assert "checked=0 used=0 open=0" in capsys.readouterr().out


def test_query_prefixes_match_the_embedder():
    pytest.importorskip("numpy")
    from mozuk.forge.embed import GEMMA_PREFIXES
    assert h.QUERY_PREFIX == {k: q for k, (_, q) in GEMMA_PREFIXES.items()}


# ---- H13: tag matches

TAG_LINE = "Tools that may fit: "


def _tags(data_dir, rows):
    """rows: [(label, path, keywords, [phrase vectors])]"""
    conn = sqlite3.connect(router.router_path(data_dir))
    with conn:
        conn.executemany("INSERT INTO tag VALUES(?,?,?,?)", [
            (label, path, json.dumps(kw), b"".join(struct.pack("4f", *router._unit(v)) for v in vecs))
            for label, path, kw, vecs in rows])
    conn.close()


PROMPT = "please draw the landing page diagram"
FAR = [0, 0, 1, 0]  # no history row is close to this


@pytest.mark.parametrize("keywords,vecs,out,reason", [
    (["landing page", "diagram"], [[0, 1, 0, 0], FAR], TAG_LINE + "mcp:draw\n", None),  # best phrase counts
    (["diagram", "spreadsheet"], [FAR], "", "weak"),                                    # one keyword
    (["landing page", "landing", "page"], [FAR], "", "weak"),                           # nested words count once
    (["land", "diag"], [FAR], "", "weak"),                                              # whole words only
    (["landing page", "diagram"], [[0, 1, 0, 0]], "", "weak"),                          # not similar enough
])
def test_tag_match_needs_similarity_and_two_keywords(cfg, keywords, vecs, out, reason):
    _tags(cfg["data_dir"], [("mcp:draw", "", keywords, vecs)])
    assert _run(cfg, Fake(FAR), PROMPT) == out
    assert _log(cfg)[0][1] == reason


def test_bulgarian_keywords_match(cfg):
    _tags(cfg["data_dir"], [("mcp:draw", "", ["целева страница", "диаграма"], [FAR])])
    assert _run(cfg, Fake(FAR), "Нарисувай диаграма за новата целева страница, моля") == TAG_LINE + "mcp:draw\n"


def test_tag_tools_must_still_be_installed(cfg, tmp_path):
    there = tmp_path / "SKILL.md"
    there.write_text("x", encoding="utf-8")
    kw = ["landing page", "diagram"]
    _tags(cfg["data_dir"], [("skill:p:gone", str(tmp_path / "no.md"), kw, [FAR]),
                            ("skill:p:here", str(there), kw, [FAR]), ("mcp:removed", "", kw, [FAR])])
    assert _run(cfg, Fake(FAR), PROMPT, installed=lambda t: t != "mcp:removed") == TAG_LINE + "skill:p:here\n"


def test_history_wins_over_tags_and_lines_are_not_mixed(cfg):
    _tags(cfg["data_dir"], [("mcp:draw", "", ["landing page", "diagram"], [[1, 0, 0, 0]])])
    assert _run(cfg, Fake(), PROMPT) == LINE + "mcp:a\n"


def test_at_most_two_tag_tools_best_first(cfg):
    kw = ["landing page", "diagram"]
    _tags(cfg["data_dir"], [("mcp:c", "", kw, [[0, 0, 0.9, 0.43]]), ("mcp:b", "", kw, [[0, 0, 0.95, 0.31]]),
                            ("mcp:a2", "", kw, [FAR])])
    assert _run(cfg, Fake(FAR), PROMPT) == TAG_LINE + "mcp:a2, mcp:b\n"


def test_an_index_built_before_tags_still_works(cfg):
    conn = sqlite3.connect(router.router_path(cfg["data_dir"]))
    with conn:
        conn.execute("DROP TABLE tag")
    conn.close()
    assert _run(cfg, Fake(), PROMPT) == LINE + "mcp:a\n"
