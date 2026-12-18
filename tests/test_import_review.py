"""0.3 gate: imported chats go through the claude.ai chat review (specs/import-review.md). Synthetic fixtures only."""
import csv
import json

import pytest
import zstandard

from mozuk import history
from mozuk.config import load_config
from mozuk.importers import base, chatgpt, codex


@pytest.fixture
def cfgs(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    cfg_file = tmp_path / "c.toml"  # never the user's real config
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg_file))

    def make(exclude_titles=None, **on):
        text = "[history]\n" + (f"exclude_titles = {json.dumps(exclude_titles)}\n" if exclude_titles is not None else "")
        text += "[history.sources]\ncode = false\n" + "".join(f"{k} = {str(v).lower()}\n" for k, v in on.items())
        cfg_file.write_text(text, encoding="utf-8")
        return load_config()
    return make


def gpt_conv(cid, title, text):
    m = {"root": {"id": "root", "parent": None, "children": ["a"], "message": None},
         "a": {"id": "a", "parent": "root", "children": [],
               "message": {"author": {"role": "user"}, "create_time": 1767225600.0,
                           "content": {"content_type": "text", "parts": [text]}}}}
    return {"id": cid, "title": title, "mapping": m, "current_node": "a"}


def gpt_import(cfg, tmp_path, convs):
    import zipfile
    z = tmp_path / "export.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("conversations.json", json.dumps(convs))
    assert base.run_import(cfg, "chatgpt", chatgpt.collect([z])) == 0


def write_review(data_dir, rows):
    p = history.review_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    cols = ["id", "title", "messages", "label", "names", "default", "override", "final"]
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows({c: r.get(c, "") for c in cols} for r in rows)


def read_rows(data_dir):
    with open(history.review_path(data_dir), newline="", encoding="utf-8-sig") as f:
        return {r["id"]: r for r in csv.DictReader(f)}


def _claude_ai(data, convs):
    lines = []
    for title, msgs in convs:
        for sender, text in msgs:
            lines.append(json.dumps({"source": "claude-ai", "type": "message",
                                     "conversation": {"uuid": f"c-{title}", "name": title},
                                     "message": {"sender": sender, "text": text, "created_at": "2026-01-01T00:00:00Z"}}))
    p = data / "archive" / "claude-ai" / "records.jsonl.zst"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(zstandard.ZstdCompressor().compress(("\n".join(lines) + "\n").encode()))


def _runner(prompt):
    out = []
    for line in prompt.split("\n\n", 1)[1].split("\n"):
        if not line[:1].isdigit():
            continue
        i, title = line.split(". ", 1)
        t = title.casefold()
        out.append({"i": int(i), "label": "personal" if "holiday" in t else "dev",
                    "names": ["Ivan Petrov"] if "ivan" in t else []})
    return json.dumps(out)


def test_unreviewed_imported_chat_is_excluded(tmp_path, cfgs):
    cfg = cfgs(chatgpt=True, exclude_titles=[])
    gpt_import(cfg, tmp_path, [gpt_conv("g1", "Shop backend", "use sqlite for the cart")])
    assert list(history.all_chunks(cfg)) == []  # no CSV at all: fail closed
    write_review(cfg["data_dir"], [{"id": "other", "title": "x", "label": "dev"}])
    assert list(history.all_chunks(cfg)) == []  # a CSV without its row: still out
    write_review(cfg["data_dir"], [{"id": "chatgpt:g1", "title": "Shop backend", "label": "unclassified"}])
    assert list(history.all_chunks(cfg)) == []  # a row that is not reviewed yet: still out


def test_reviewed_imported_chats_follow_the_csv(tmp_path, cfgs):
    cfg = cfgs(chatgpt=True, exclude_titles=["*money*"])
    gpt_import(cfg, tmp_path, [gpt_conv("g1", "Shop backend", "work one"), gpt_conv("g2", "Holiday plan", "private two"),
                               gpt_conv("g3", "Doctor notes", "private three"), gpt_conv("g4", "Money app", "pattern four"),
                               gpt_conv("g5", "Ember camera", "override five")])
    write_review(cfg["data_dir"], [
        {"id": "chatgpt:g1", "title": "Shop backend", "label": "work"},
        {"id": "chatgpt:g2", "title": "Holiday plan", "label": "personal"},
        {"id": "chatgpt:g3", "title": "Doctor notes", "label": "health", "override": "include"},
        {"id": "chatgpt:g4", "title": "Money app", "label": "dev"},  # a title pattern still excludes
        {"id": "chatgpt:g5", "title": "Ember camera", "label": "dev", "override": "exclude"},
        {"id": "g2", "title": "Holiday plan", "label": "dev"}])  # a claude.ai id never applies to an imported chat
    got = {(c.source, c.doc_id, c.text) for c in history.all_chunks(cfg)}
    assert got == {("chatgpt", "g1", "work one"), ("chatgpt", "g3", "private three")}


def test_classify_adds_imported_chats_and_keeps_overrides(tmp_path, cfgs):
    cfg = cfgs(chatgpt=True, codex=False, exclude_titles=[])
    gpt_import(cfg, tmp_path, [gpt_conv("g1", "Shop backend", "Ivan asked for sqlite"),
                               gpt_conv("g2", "Holiday plan", "beach"), gpt_conv("g3", "Call Ivan Petrov", "Ivan said hi")])
    _claude_ai(cfg["data_dir"], [("Ember camera", [("human", "orbit")])])
    rows = {r["id"]: r for r in history.classify(cfg, runner=_runner)}
    assert set(rows) == {"c-Ember camera", "chatgpt:g1", "chatgpt:g2", "chatgpt:g3"}
    assert (rows["chatgpt:g1"]["final"], rows["chatgpt:g2"]["final"]) == ("include", "exclude")
    assert rows["chatgpt:g3"]["names"] == "Ivan Petrov"
    # R4: names from an imported chat's row are hidden in every chunk
    texts = {c.doc_id: c.text for c in history.all_chunks(cfg)}
    assert texts == {"c-Ember camera": "orbit", "g1": "[person] asked for sqlite", "g3": "[person] said hi"}
    # your override stays across reruns, and switching the source off keeps its rows
    disk = read_rows(cfg["data_dir"])
    disk["chatgpt:g2"]["override"] = "include"
    write_review(cfg["data_dir"], disk.values())
    calls = []
    history.classify(cfg, runner=lambda p: calls.append(p) or "[]")
    assert calls == [] and read_rows(cfg["data_dir"])["chatgpt:g2"]["final"] == "include"
    off = cfgs(chatgpt=False, exclude_titles=[])
    history.classify(off, runner=lambda p: "[]")
    assert read_rows(cfg["data_dir"])["chatgpt:g2"]["override"] == "include"
    assert {c.source for c in history.all_chunks(off)} == {"claude-ai"}


def test_a_disabled_source_gets_no_review_rows(tmp_path, cfgs):
    cfg = cfgs(chatgpt=True, exclude_titles=[])
    gpt_import(cfg, tmp_path, [gpt_conv("g1", "Shop backend", "x")])
    off = cfgs(chatgpt=False, exclude_titles=[])
    assert [r["id"] for r in history.classify(off, runner=_runner)] == []


def test_codex_chats_go_through_the_same_review(tmp_path, cfgs):
    cfg = cfgs(codex=True, exclude_titles=[])
    d = tmp_path / "codex" / "sessions" / "2026" / "01" / "01"
    d.mkdir(parents=True)
    line = {"timestamp": "2026-01-01T10:00:00Z", "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "add a cache"}]}}
    (d / "rollout-2026-01-01T10-00-00-abc.jsonl").write_text(json.dumps(line), encoding="utf-8")
    assert base.run_import(cfg, "codex", codex.collect(tmp_path / "codex")) == 0
    assert list(history.all_chunks(cfg)) == []
    rows = history.classify(cfg, runner=_runner)
    assert [r["id"].split(":")[0] for r in rows] == ["codex"]
    assert [c.text for c in history.all_chunks(cfg)] == ["add a cache"]
    assert history.titles(cfg["data_dir"], [], ["codex"])[0][2:] == ("include", "dev")


def test_claude_ai_rows_unchanged_with_imports(tmp_path, cfgs):
    cfg = cfgs(exclude_titles=[])
    _claude_ai(cfg["data_dir"], [("Ember camera", [("human", "orbit")]), ("Holiday plan", [("human", "beach")])])
    before_rows = history.classify(cfg, runner=_runner)
    before_chunks = [(c.id, c.hash) for c in history.all_chunks(cfg)]
    before_titles = history.titles(cfg["data_dir"], [])
    on = cfgs(chatgpt=True, exclude_titles=[])
    gpt_import(on, tmp_path, [gpt_conv("g1", "Shop backend", "x")])
    after = [r for r in history.classify(on, runner=_runner) if not r["id"].startswith("chatgpt:")]
    assert after == before_rows
    assert [(c.id, c.hash) for c in history.all_chunks(on) if c.source == "claude-ai"] == before_chunks
    assert history.titles(on["data_dir"], []) == before_titles


def test_import_prints_review_count(tmp_path, cfgs, capsys):
    cfg = cfgs(chatgpt=True, exclude_titles=[])
    gpt_import(cfg, tmp_path, [gpt_conv("g1", "Shop backend", "x"), gpt_conv("g2", "Secret title", "y")])
    out = capsys.readouterr().out
    assert "review: 2 of 2 chats not reviewed (kept out of search until reviewed); run: mozuk history classify" in out
    assert "Secret title" not in out
    write_review(cfg["data_dir"], [{"id": "chatgpt:g1", "label": "dev"}])
    gpt_import(cfg, tmp_path, [gpt_conv("g1", "Shop backend", "x"), gpt_conv("g2", "Secret title", "y")])
    assert "review: 1 of 2 chats not reviewed" in capsys.readouterr().out
