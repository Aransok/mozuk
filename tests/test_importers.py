"""0.3 importers: ChatGPT zip, Codex sessions, Cursor state.vscdb. Synthetic fixtures only, built at runtime."""
import json
import sqlite3
import zipfile

import pytest

from mozuk import history
from mozuk.cli import main
from mozuk.config import load_config
from mozuk.importers import base, chatgpt, codex, cursor


@pytest.fixture
def cfgs(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    cfg_file = tmp_path / "c.toml"
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg_file))

    def make(**on):
        cfg_file.write_text("[history.sources]\n" + "".join(f"{k} = {str(v).lower()}\n" for k, v in on.items()),
                            encoding="utf-8")
        return load_config()
    return make


def gpt_zip(path, convs, member="conversations.json"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(member, json.dumps(convs))
        z.writestr("chat.html", "<html>not read</html>")
    return path


def node(i, parent, role, text, children=()):
    return {"id": i, "parent": parent, "children": list(children),
            "message": {"author": {"role": role}, "create_time": 1767225600.0 + len(i),
                        "content": {"content_type": "text", "parts": [text]}}}


def branched():
    m = {"root": {"id": "root", "parent": None, "children": ["a"], "message": None},
         "a": node("a", "root", "user", "first question", ["b", "c"]),
         "b": node("b", "a", "assistant", "old answer"),  # an abandoned branch
         "c": node("c", "a", "assistant", "kept answer", ["d"]),
         "d": node("d", "c", "user", "follow up")}
    return {"id": "conv-1", "title": "T", "mapping": m, "current_node": "d"}


def test_chatgpt_active_branch_once_and_incremental(tmp_path, cfgs, capsys):
    cfg = cfgs(chatgpt=True)
    z = gpt_zip(tmp_path / "e.zip", [branched()])
    assert base.run_import(cfg, "chatgpt", chatgpt.collect([z])) == 0
    assert "messages=3 new=3" in capsys.readouterr().out  # a, c, d: not b
    assert base.run_import(cfg, "chatgpt", chatgpt.collect([z])) == 0
    assert "new=0" in capsys.readouterr().out
    texts = [c.text for c in history.claude_ai_chunks(cfg["data_dir"], [], None, None, source="chatgpt")]
    assert texts == ["first question", "kept answer", "follow up"]
    assert {c.source for c in history.claude_ai_chunks(cfg["data_dir"], [], None, None, source="chatgpt")} == {"chatgpt"}


def test_chatgpt_no_conversations_refuses_with_key_names_only(tmp_path, cfgs, capsys):
    cfg = cfgs(chatgpt=True)
    z = gpt_zip(tmp_path / "e.zip", [{"secret_topic": "zebra body"}])
    assert base.run_import(cfg, "chatgpt", chatgpt.collect([z])) == 1
    err = capsys.readouterr().err
    assert "secret_topic" in err and "zebra" not in err and "nothing archived" in err


def test_a_disabled_source_is_never_read(tmp_path, cfgs, capsys):
    cfg = cfgs()
    assert base.run_import(cfg, "chatgpt", lambda s: pytest.fail("read while off")) == 2
    assert "sources.chatgpt = true" in capsys.readouterr().err
    assert history.history_config(cfg)["sources"]["cursor"] is False


def codex_file(root, name, lines):
    d = root / "sessions" / "2026" / "01" / "01"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("\n".join(json.dumps(x) if not isinstance(x, str) else x for x in lines), encoding="utf-8")


def cmsg(role, text, kind="input_text"):
    return {"timestamp": "2026-01-01T10:00:00Z", "type": "response_item",
            "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}


def test_codex_reads_messages_skips_injected_and_junk_and_never_opens_auth(tmp_path, cfgs, capsys, monkeypatch):
    cfg = cfgs(codex=True)
    root = tmp_path / "codex"
    root.mkdir()
    (root / "auth.json").write_text('{"token": "x"}', encoding="utf-8")
    codex_file(root, "rollout-2026-01-01T10-00-00-abc.jsonl", [
        {"timestamp": "t", "type": "session_meta", "payload": {"cwd": "C:\\work\\shop"}},
        cmsg("user", "<environment_context>cwd</environment_context>"), cmsg("user", "use sqlite here"),
        cmsg("assistant", "ok, sqlite", "output_text"), "not json", {"type": "event_msg", "payload": {"x": 1}}])
    opened = []
    real_open = open
    monkeypatch.setattr("builtins.open", lambda f, *a, **k: (opened.append(str(f)), real_open(f, *a, **k))[1])
    assert base.run_import(cfg, "codex", codex.collect(str(root))) == 0
    monkeypatch.undo()
    assert "new=2" in capsys.readouterr().out
    assert not any("auth.json" in o for o in opened)
    chunks = list(history.claude_ai_chunks(cfg["data_dir"], [], None, None, source="codex"))
    assert [(c.role, c.project) for c in chunks] == [("user", "shop"), ("assistant", "shop")]


def test_codex_unknown_format_refuses(tmp_path, cfgs, capsys):
    cfg = cfgs(codex=True)
    root = tmp_path / "codex"
    codex_file(root, "rollout-x.jsonl", [{"hello": "world"}, "garbage"])
    assert base.run_import(cfg, "codex", codex.collect(str(root))) == 1
    assert "format may have changed" in capsys.readouterr().err


def cursor_db(path, bubbles=(), extra_table=True):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    c.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    c.execute("INSERT INTO ItemTable VALUES('secret:token', 'must-never-be-read')")
    c.execute("INSERT INTO cursorDiskKV VALUES('composerData:c1', ?)", (json.dumps({"_v": 18, "name": "Pick a db"}),))
    for i, o in enumerate(bubbles):
        c.execute("INSERT INTO cursorDiskKV VALUES(?, ?)", (f"bubbleId:c1:b{i}", json.dumps(o)))
    c.commit()
    c.close()
    return path


def test_cursor_roles_and_never_touches_itemtable(tmp_path, cfgs, capsys):
    cfg = cfgs(cursor=True)
    db = cursor_db(tmp_path / "state.vscdb", [
        {"type": 1, "text": "which db?", "createdAt": "2026-01-02T10:00:00Z"},
        {"type": 2, "text": "use sqlite", "createdAt": "2026-01-02T10:00:05Z"},
        {"type": 2, "text": "", "createdAt": "2026-01-02T10:00:06Z"}])
    seen = []
    orig = sqlite3.connect

    def spy(*a, **k):
        con = orig(*a, **k)
        con.set_trace_callback(seen.append)
        return con
    import unittest.mock as um
    with um.patch("mozuk.importers.cursor.sqlite3.connect", spy):
        assert base.run_import(cfg, "cursor", cursor.collect(str(db))) == 0
    assert not any("ItemTable" in q for q in seen)
    assert "new=2" in capsys.readouterr().out
    chunks = list(history.claude_ai_chunks(cfg["data_dir"], [], None, None, source="cursor"))
    assert [(c.role, c.text, c.project) for c in chunks] == [("user", "which db?", "Pick a db"),
                                                              ("assistant", "use sqlite", "Pick a db")]


def test_cursor_unknown_schema_refuses_and_archives_nothing(tmp_path, cfgs, capsys):
    cfg = cfgs(cursor=True)
    bad = tmp_path / "bad.vscdb"
    c = sqlite3.connect(bad)
    c.execute("CREATE TABLE other(a)")
    c.commit()
    c.close()
    assert base.run_import(cfg, "cursor", cursor.collect(str(bad))) == 1
    assert "unsupported Cursor format" in capsys.readouterr().err
    assert not (cfg["data_dir"] / "archive" / "cursor").exists()


def test_a_secret_in_an_imported_message_is_scrubbed(tmp_path, cfgs):
    cfg = cfgs(chatgpt=True)
    fake = "sk-" + "ant-api03-" + "A" * 40
    conv = branched()
    conv["mapping"]["a"]["message"]["content"]["parts"] = [f"my key is {fake}"]
    base.run_import(cfg, "chatgpt", chatgpt.collect([gpt_zip(tmp_path / "e.zip", [conv])]))
    text = " ".join(c.text for c in history.claude_ai_chunks(cfg["data_dir"], [], None, None, source="chatgpt"))
    assert fake not in text


def test_cli_import_off_exits_2(tmp_path, cfgs, capsys):
    cfgs()
    assert main(["import", "cursor", str(tmp_path / "x")]) == 2


def test_a_200k_char_message_imports_fast_and_scrubbed(tmp_path, cfgs, capsys):
    import time
    cfg = cfgs(chatgpt=True)
    fake = "sk-" + "ant-api03-" + "B" * 40
    conv = branched()
    conv["mapping"]["a"]["message"]["content"]["parts"] = [("word " * 40_000) + fake + (" tail" * 1000)]
    t = time.monotonic()
    assert base.run_import(cfg, "chatgpt", chatgpt.collect([gpt_zip(tmp_path / "e.zip", [conv])])) == 0
    assert time.monotonic() - t < 5
    assert "too_slow=0" in capsys.readouterr().out
    assert fake not in " ".join(c.text for c in history.claude_ai_chunks(cfg["data_dir"], [], None, None, source="chatgpt"))


def test_a_message_over_the_scrub_budget_is_skipped_never_stored_and_never_logged(tmp_path, cfgs, capsys, monkeypatch):
    cfg = cfgs(chatgpt=True)
    secret_body = "zebra-unique-body " * 50
    conv = branched()
    conv["mapping"]["a"]["message"]["content"]["parts"] = [secret_body]
    monkeypatch.setattr(base, "LINE_BUDGET", 0.0)  # every record is "too slow"
    monkeypatch.setattr(base.bounded_line, "__defaults__", (0.0,))
    assert base.run_import(cfg, "chatgpt", chatgpt.collect([gpt_zip(tmp_path / "e.zip", [conv])])) == 0
    out = capsys.readouterr()
    assert "new=0" in out.out and "too_slow=3" in out.out
    assert "scrub over" in out.err and "zebra" not in out.err + out.out  # position and length only
    data = cfg["data_dir"]
    assert not any(b"zebra-unique-body" in f.read_bytes() for f in data.rglob("*") if f.is_file())


def test_cursor_reports_found_imported_empty_and_unsupported(tmp_path, cfgs, capsys):
    cfg = cfgs(cursor=True)
    db = cursor_db(tmp_path / "state.vscdb", [{"type": 1, "text": "hello", "createdAt": "2026-01-02T10:00:00Z"}])
    c = sqlite3.connect(db)
    for i in range(3):  # empty drafts: no name, no headers
        c.execute("INSERT INTO cursorDiskKV VALUES(?, ?)", (f"composerData:e{i}", json.dumps({"_v": 18, "name": ""})))
    c.execute("INSERT INTO cursorDiskKV VALUES('composerData:u1', ?)", (json.dumps({"_v": 18, "name": "A named chat"}),))
    for i in range(2):  # agent message blobs: counted, not read
        c.execute("INSERT INTO cursorDiskKV VALUES(?, ?)", (f"agentKv:blob:{i:040x}",
                  json.dumps({"role": "user", "content": "agent text"})))
    c.execute("INSERT INTO cursorDiskKV VALUES('agentKv:blob:ffff', ?)", (b"\x00\x01binary",))
    c.commit()
    c.close()
    assert base.run_import(cfg, "cursor", cursor.collect(str(db))) == 0
    out = capsys.readouterr().out
    assert "5 conversations found, 1 imported, 3 empty (no name, no messages), 1 unsupported format" in out, out
    assert "agentKv: 2 message blobs not read" in out
    assert "agent text" not in " ".join(c.text for c in history.claude_ai_chunks(cfg["data_dir"], [], None, None, source="cursor"))
