import json
import random
import sqlite3
import struct
import subprocess
import sys
import time

import pytest

np = pytest.importorskip("numpy")

from conftest import PROJ, line, user, write_jsonl  # noqa: E402
from mozuk import cli  # noqa: E402
from mozuk.archive import archive_tree  # noqa: E402
from mozuk.delegation import link_delegations  # noqa: E402
from mozuk.forge import embed, router  # noqa: E402
from mozuk.forge.parse import brain_path, parse_archive  # noqa: E402
from mozuk.forge.score import score_sessions  # noqa: E402

GOOD = "aaaaaaaa-0000-0000-0000-000000000001"
BAD = "bbbbbbbb-0000-0000-0000-000000000002"


class Fake:
    name, dim = "fake-router", 4

    def __init__(self, digest="d1"):
        self.digest, self.texts = digest, []

    def embed_docs(self, texts):
        self.texts += list(texts)
        return np.array([[len(t), 1, 2, 3] for t in texts], dtype=np.float32)

    def embed_query(self, text):
        return self.embed_docs([text])[0]


def _tool(sid, tid, name, inp, agent=None):
    msg = {"role": "assistant", "id": "m" + tid, "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}
    return line(sid, "assistant", msg, agent=agent)


def _build(tmp_path):
    root, data = tmp_path / "projects", tmp_path / "data"
    write_jsonl(root / PROJ / f"{GOOD}.jsonl", [
        user(GOOD, "please draw the landing page diagram"),
        _tool(GOOD, "t1", "mcp__my_server__do", {}),
        _tool(GOOD, "t2", "Read", {"file_path": "x"}),
        _tool(GOOD, "t3", "Skill", {"skill": "kit:draw"}),
        _tool(GOOD, "t4", "Agent", {"subagent_type": "kit:scout", "prompt": "look"}),
        user(GOOD, "now check the numbers in the monthly table"),
        _tool(GOOD, "t5", "mcp__other__run", {}),
        _tool(GOOD, "t6", "Bash", {"command": "ls"}),
    ])
    sub = root / PROJ / GOOD / "subagents"
    write_jsonl(sub / "agent-a1.jsonl", [_tool(GOOD, "t7", "mcp__child__get", {}, agent="a1"),
                                         _tool(GOOD, "t8", "Grep", {}, agent="a1")])
    (sub / "agent-a1.meta.json").write_text(json.dumps({"toolUseId": "t4", "agentType": "kit:scout"}), "utf-8")
    write_jsonl(root / PROJ / f"{BAD}.jsonl", [user(BAD, "deploy the broken server again today"),
                                               _tool(BAD, "t9", "mcp__bad__x", {})])
    archive_tree(root, data)
    link_delegations(data)
    parse_archive(data)
    score_sessions(data, weights=_weights())
    _score(data, GOOD, 0.7)
    _score(data, BAD, 0.3)
    return {"data_dir": data}


def _weights():
    from mozuk.config import FORGE_WEIGHTS
    return dict(FORGE_WEIGHTS)


def _score(data, sid, score):
    conn = sqlite3.connect(brain_path(data))
    with conn:
        conn.execute("UPDATE session_score SET score=? WHERE session_id=?", (score, sid))
    conn.close()


def _rows(cfg):
    conn = sqlite3.connect(router.router_path(cfg["data_dir"]))
    try:
        return conn.execute("SELECT session_id, tools, v FROM request ORDER BY rowid").fetchall(), \
            dict(conn.execute("SELECT key, value FROM meta"))
    finally:
        conn.close()


def test_good_requests_get_the_tools_of_their_turn(tmp_path):
    cfg = _build(tmp_path)
    r = router.build_index(cfg, Fake())
    assert (r["rows"], r["new"], r["sessions"], r["tools"]) == (2, 2, 1, 5)
    rows, meta = _rows(cfg)
    assert {x[0] for x in rows} == {GOOD}
    assert [json.loads(x[1]) for x in rows] == [
        ["agent:kit:scout", "mcp:child", "mcp:my_server", "skill:kit:draw"], ["mcp:other"]]
    assert (meta["embedder"], meta["dim"]) == ("fake-router", "4")
    assert len(rows[0][2]) == 16
    assert sum(x * x for x in struct.unpack("4f", rows[0][2])) == pytest.approx(1.0)


def test_corrections_are_not_indexed_and_end_the_turn(tmp_path):
    cfg = _build(tmp_path)
    conn = sqlite3.connect(brain_path(cfg["data_dir"]))
    with conn:
        conn.execute("UPDATE request SET is_correction=1 WHERE text LIKE 'now check%'")
    conn.close()
    assert router.build_index(cfg, Fake())["rows"] == 1
    assert "mcp:other" not in json.loads(_rows(cfg)[0][0][1])


def test_incremental_drop_and_new_embedder(tmp_path):
    cfg = _build(tmp_path)
    router.build_index(cfg, Fake())
    again = Fake()
    assert router.build_index(cfg, again)["new"] == 0
    assert again.texts == []
    assert router.build_index(cfg, Fake("d2"))["new"] == 2
    _score(cfg["data_dir"], GOOD, 0.5)
    r = router.build_index(cfg, Fake("d2"))
    assert (r["rows"], r["dropped"]) == (0, 2)
    assert router.build_index({**cfg, "forge": {"router_min_score": 0.2}}, Fake("d2"))["sessions"] == 2


def _fake_db(path, n, dim):
    rng = random.Random(1)
    conn = sqlite3.connect(path)
    conn.executescript(router._TABLES)
    with conn:
        conn.executemany("INSERT INTO request VALUES(?,?,?,?,?)", [
            (str(i), f"s{i}", "ts", json.dumps([f"mcp:m{i}"]),
             struct.pack(f"{dim}f", *router._unit([rng.gauss(0, 1) for _ in range(dim)]))) for i in range(n)])
    conn.close()


def test_nearest_orders_by_cosine_and_is_fast_on_1000_rows(tmp_path):
    path = tmp_path / "r.sqlite"
    _fake_db(path, 1000, 1024)
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    target = struct.unpack("1024f", conn.execute("SELECT v FROM request WHERE key='500'").fetchone()[0])
    t0 = time.perf_counter()
    hits = router.nearest(conn, [x * 3 for x in target], 3)  # length of the query does not matter
    ms = (time.perf_counter() - t0) * 1000
    conn.close()
    print(f"nearest over 1000 rows x 1024: {ms:.1f} ms")
    assert hits[0][1:] == ("s500", "ts", ["mcp:m500"])
    assert hits[0][0] == pytest.approx(1.0, abs=1e-5)
    assert len(hits) == 3 and hits[0][0] > hits[1][0] >= hits[2][0]
    assert abs(hits[1][0]) < 0.2
    assert ms < 150


def test_reader_import_loads_no_numpy():
    code = "import sys, mozuk.forge.router; sys.exit('numpy' in sys.modules or 'zstandard' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_cli_prints_counts_only(tmp_path, monkeypatch, capsys):
    cfg = _build(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(cli, "parse_with_config", lambda c: None)
    monkeypatch.setattr(cli, "score_sessions", lambda d: None)
    monkeypatch.setattr(embed, "get_embedder", lambda c: Fake())
    assert cli.main(["forge", "router", "build"]) == 0
    out = capsys.readouterr().out
    assert "rows=2 new=2 dropped=0 sessions=1 tools=5" in out
    assert "diagram" not in out


# ---- H13: tag vectors are built with the index

def test_build_indexes_tags_of_installed_skills_and_mcp_servers(tmp_path):
    cfg = _build(tmp_path)
    home = tmp_path / ".claude"
    skill = home / "skills" / "draw" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: draw\ndescription: draws\n---\n", encoding="utf-8")
    cfg["claude_home"] = home
    tags = {"purpose": "Draws diagrams", "task_types": ["make a diagram"], "keywords_en": ["Landing Page", "diagram"],
            "keywords_bg": ["диаграма"]}
    rows = {i: {"id": i, "kind": i.split(":")[0], "installed": ok, "tags": tags} for i, ok in
            (("skill:draw", True), ("mcp:wolf", True), ("mcp:old", False), ("plugin:kit", True),
             ("skill:vanished", True))}
    (cfg["data_dir"] / "forge").mkdir(parents=True, exist_ok=True)
    (cfg["data_dir"] / "forge" / "tool-tags.json").write_text(json.dumps(rows), encoding="utf-8")
    fake = Fake()
    assert router.build_index(cfg, fake)["tags"] == 2
    conn = sqlite3.connect(router.router_path(cfg["data_dir"]))
    got = conn.execute("SELECT label, path, keywords, length(v) FROM tag ORDER BY label").fetchall()
    conn.close()
    assert [(g[0], g[1], g[3]) for g in got] == [("mcp:wolf", "", 32), ("skill:draw", str(skill), 32)]  # 2 phrases
    assert json.loads(got[0][2]) == ["landing page", "diagram", "диаграма"]
    sent = len(fake.texts)
    router.build_index(cfg, fake)
    assert len(fake.texts) == sent  # unchanged tags are not embedded again


def test_a_plugin_skill_is_labelled_as_the_skill_tool_calls_it(tmp_path):
    cfg = {"data_dir": tmp_path / "data", "claude_home": tmp_path / ".claude"}
    inst = cfg["claude_home"] / "plugins" / "cache" / "kit"
    skill = inst / "skills" / "draw" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: draw\ndescription: draws\n---\n", encoding="utf-8")
    (cfg["claude_home"] / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"plugins": {"kit@some-market": [{"installPath": str(inst)}]}}), encoding="utf-8")
    (cfg["data_dir"] / "forge").mkdir(parents=True)
    tags = {"purpose": "Draws", "keywords_en": ["landing page", "diagram"]}
    (cfg["data_dir"] / "forge" / "tool-tags.json").write_text(
        json.dumps({"skill:draw": {"kind": "skill", "installed": True, "tags": tags}}), encoding="utf-8")
    assert [t[0] for t in router.tag_rows(cfg)] == ["skill:kit:draw"]
