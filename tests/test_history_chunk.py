"""Phase 3 T1: history chunker (P1, P3, P13). Synthetic fixtures only."""
import csv
import json
import os
import random
import string
import subprocess
import sys

import zstandard
from conftest import PROJ, text_reply, tool_result, tool_use, user, write_jsonl
from mozuk import history
from mozuk.archive import archive_tree
from mozuk.forge.parse import parse_archive

SID = "bbbbbbbb-0000-0000-0000-000000000001"


def _session(tmp_path, objs):
    root = tmp_path / "projects"
    write_jsonl(root / PROJ / f"{SID}.jsonl", objs)
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    return data


def _claude_ai(data, convs):
    lines = []
    for title, msgs in convs:
        conv = {"uuid": f"c-{title}", "name": title, "created_at": "2026-03-01T00:00:00Z"}
        for i, (sender, text) in enumerate(msgs):
            lines.append(json.dumps({"source": "claude-ai", "type": "message", "conversation": conv,
                                     "message": {"uuid": f"m-{title}-{i}", "sender": sender, "text": text,
                                                 "content": [{"type": "text", "text": text}],
                                                 "created_at": "2026-03-01T10:00:00Z"}}))
    p = data / "archive" / history.CLAUDE_AI_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(zstandard.ZstdCompressor().compress(("\n".join(lines) + "\n").encode()))


def test_split_text_paragraph_bounds():
    paras = ["a" * 300, "b" * 300, "c" * 300]
    parts = history.split_text("\n\n".join(paras))
    assert parts == ["a" * 300 + "\n\n" + "b" * 300, "c" * 300]
    assert all(len(p) <= history.MAX_CHARS for p in history.split_text("x" * 4000))
    assert "".join(history.split_text("x" * 4000)) == "x" * 4000


def test_a_long_bullet_list_is_cut_between_bullets():
    bullets = [f"- point {i}: " + "word " * 30 for i in range(12)]  # one paragraph, no blank line, about 2000 chars
    parts = history.split_text("Intro line\n" + "\n".join(bullets))
    assert len(parts) >= 3 and all(len(p) <= history.MAX_CHARS for p in parts)
    assert all(p.startswith(("Intro", "- point")) for p in parts)  # no bullet is cut in the middle
    assert sum(p.count("- point") for p in parts) == 12


def test_session_chunks_skip_tools_sidechain_harness(tmp_path):
    s = SID
    objs = [user(s, "fix the camera in ember"),
            text_reply(s, "Looking at the camera code."),
            tool_use(s, "t1", "read the camera file"),
            tool_result(s, "t1", "SECRET FILE CONTENT"),
            text_reply(s, "Camera fixed: lerp factor 0.1."),
            user(s, "<system-reminder>noise</system-reminder>"),
            user(s, "side text", agent="agent-1"),
            text_reply(s, "subagent text", agent="agent-1"),
            user(s, "thanks, now the tire images thing")]
    data = _session(tmp_path, objs)
    chunks = list(history.all_chunks({"data_dir": data}))
    texts = [(c.role, c.text) for c in chunks]
    assert texts == [("user", "fix the camera in ember"),
                     ("assistant", "Looking at the camera code.\n\nCamera fixed: lerp factor 0.1."),
                     ("user", "thanks, now the tire images thing")]
    c = chunks[1]
    assert c.source == "code" and c.doc_id == SID and c.line == 2 and c.archive_path.endswith(".zst")
    assert c.lang == "en" and c.ts


def test_excluded_session_never_indexed(tmp_path):
    data = _session(tmp_path, [user(SID, "hello there"), text_reply(SID, "hi")])
    assert len(list(history.all_chunks({"data_dir": data}))) == 2
    cfg = {"data_dir": data, "history": {"exclude_sessions": [SID.upper()]}}
    assert list(history.all_chunks(cfg)) == []


def test_chunk_ids_stable(tmp_path):
    data = _session(tmp_path, [user(SID, "hello there"), text_reply(SID, "hi")])
    a = [(c.id, c.hash) for c in history.all_chunks({"data_dir": data})]
    b = [(c.id, c.hash) for c in history.all_chunks({"data_dir": data})]
    assert a == b and len({i for i, _ in a}) == 2


def test_claude_ai_chunks_and_exclude(tmp_path):
    data = tmp_path / "data"
    _claude_ai(data, [("QR sticker idea", [("human", "идея за QR стикер"), ("assistant", "Good idea.")]),
                      ("Pocket Ledger", [("human", "my balance")]),
                      ("My savings plan", [("human", "save 200")])])
    cfg = {"data_dir": data, "history": {"sources": {"code": False}}}
    chunks = list(history.all_chunks(cfg))
    assert [(c.project, c.role, c.lang) for c in chunks] == [("QR sticker idea", "user", "bg"),
                                                             ("QR sticker idea", "assistant", "en")]
    assert chunks[0].doc_id == "c-QR sticker idea" and chunks[0].line == 1
    rows = history.titles(data, history.DEFAULT_EXCLUDE)
    assert rows == [("My savings plan", 1, "exclude", "-"), ("Pocket Ledger", 1, "exclude", "-"),
                    ("QR sticker idea", 2, "include", "-")]
    # dropping the exclude list brings the chat in
    cfg["history"]["exclude_titles"] = []
    assert len(list(history.all_chunks(cfg))) == 4


def test_planted_secrets_never_in_chunks(tmp_path):
    r = random.SystemRandom()
    al = string.ascii_letters + string.digits
    secrets = []
    for i in range(10):
        secrets.append("sk-ant-api03-" + "".join(r.choice(al) for _ in range(90)))
        secrets.append("ghp_" + "".join(r.choice(al) for _ in range(36)))
    data = tmp_path / "data"
    # bypass the import scrub on purpose: the chunker must scrub again (P3)
    _claude_ai(data, [(f"chat{i}", [("human", f"key {s} here")]) for i, s in enumerate(secrets)])
    out = "\n".join(c.text for c in history.all_chunks({"data_dir": data, "history": {"sources": {"code": False}}}))
    assert out.count("key ") == 20
    assert not any(s in out for s in secrets)


# ---- review round: filter proof, utf-8 output, classifier, override, names

def _cfg(data, **hist):
    return {"data_dir": data, "history": {"sources": {"code": False}, **hist}}


def test_default_patterns_exclude_money_and_pari(tmp_path):
    data = tmp_path / "data"
    _claude_ai(data, [("Monthly money check", [("human", "a")]), ("пари за хостинг", [("human", "b")]),
                      ("Ember camera", [("human", "c")])])
    rows = history.titles(data, history.history_config(_cfg(data))["exclude_titles"])
    assert {t: v for t, _, v, _ in rows} == {"Monthly money check": "exclude", "пари за хостинг": "exclude",
                                            "Ember camera": "include"}
    assert [c.project for c in history.all_chunks(_cfg(data))] == ["Ember camera"]


def test_titles_output_utf8_when_redirected(tmp_path):
    data = tmp_path / "data"
    _claude_ai(data, [("JBL earbuds under €100 проверка", [("human", "x")])])
    env = {**os.environ, "MOZUK_DATA": str(data), "PYTHONIOENCODING": "cp1252", "MOZUK_CONFIG": str(tmp_path / "none.toml")}
    env.pop("PYTHONUTF8", None)
    r = subprocess.run([sys.executable, "-m", "mozuk", "history", "titles"], env=env, capture_output=True)
    assert r.returncode == 0, r.stderr
    assert "€100 проверка" in r.stdout.decode("utf-8")


def _runner(prompt):
    out = []
    for line in prompt.split("\n\n", 1)[1].split("\n"):
        i, title = line.split(". ", 1)
        t = title.casefold()
        label = ("automation" if "morning brief" in t else "health" if "doctor" in t else
                 "personal" if "casino" in t or "shopping" in t else "work" if "cv" in t else "dev")
        out.append({"i": int(i), "label": label, "names": ["Ivan Petrov"] if "follow-up" in t else []})
    return "noise " + json.dumps(out)


def test_classify_writes_review_csv_and_applies_it(tmp_path):
    data = tmp_path / "data"
    _claude_ai(data, [("Morning brief", [("human", "a")]), ("Doctor visit notes", [("human", "b")]),
                      ("Casino email cleanup", [("human", "c")]), ("CV rewrite", [("human", "d")]),
                      ("Ember camera", [("human", "e")]),
                      ("Follow-up email to Ivan Petrov", [("human", "Ivan asked about Petrov Ltd, thanks Ivan")])])
    cfg = _cfg(data, exclude_titles=[])
    rows = history.classify(cfg, runner=_runner)
    assert history.label_counts(rows) == {"automation/exclude": 1, "dev/include": 2, "health/exclude": 1,
                                          "personal/exclude": 1, "work/include": 1}
    text = history.review_path(data).read_bytes()
    assert text.startswith(b"\xef\xbb\xbf")  # BOM so a spreadsheet reads UTF-8
    kept = {c.project for c in history.all_chunks(cfg)}
    assert kept == {"CV rewrite", "Ember camera", "Follow-up email to [person]"}
    chunk = next(c for c in history.all_chunks(cfg) if c.doc_id.endswith("Ivan Petrov"))
    assert chunk.text == "[person] asked about [person] Ltd, thanks [person]"


def test_override_beats_label_and_pattern_and_rerun_keeps_edits(tmp_path):
    data = tmp_path / "data"
    _claude_ai(data, [("Doctor visit notes", [("human", "b")]), ("Ember camera", [("human", "e")]),
                      ("Money tips for devs", [("human", "m")])])
    cfg = _cfg(data)  # default patterns exclude "money"
    history.classify(cfg, runner=_runner)
    p = history.review_path(data)
    rows = list(csv.DictReader(open(p, newline="", encoding="utf-8-sig")))
    for r in rows:
        r["override"] = {"Doctor visit notes": "include", "Ember camera": "exclude", "Money tips for devs": "include"}[r["title"]]
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    calls = []
    history.classify(cfg, runner=lambda pr: calls.append(pr) or "[]")  # nothing new: no Haiku call
    assert calls == []
    assert {c.project for c in history.all_chunks(cfg)} == {"Doctor visit notes", "Money tips for devs"}


def test_chat_missing_from_review_is_excluded(tmp_path):
    data = tmp_path / "data"
    _claude_ai(data, [("Ember camera", [("human", "e")])])
    cfg = _cfg(data)
    history.classify(cfg, runner=_runner)
    _claude_ai(data, [("Ember camera", [("human", "e")]), ("Brand new chat", [("human", "n")])])
    assert [c.project for c in history.all_chunks(cfg)] == ["Ember camera"]
    assert ("Brand new chat", 1, "exclude", "unclassified") in history.titles(data, [])


def test_failed_haiku_marks_unclassified_and_excludes(tmp_path):
    data = tmp_path / "data"
    _claude_ai(data, [("Ember camera", [("human", "e")])])
    rows = history.classify(_cfg(data), runner=lambda p: "not json")
    assert [(r["label"], r["final"]) for r in rows] == [("unclassified", "exclude")]


def test_reclassify_is_a_dry_run_that_skips_overridden_chats(tmp_path):
    import csv

    cols = ["id", "title", "messages", "label", "names", "default", "override", "final"]
    rows = [dict(zip(cols, ["a", "Shopping list from the shop app", "3", "personal", "", "exclude", "", "exclude"])),
            dict(zip(cols, ["b", "Movie night", "2", "personal", "", "exclude", "exclude", "exclude"])),
            dict(zip(cols, ["c", "Work thing", "2", "dev", "", "include", "", "include"]))]
    p = history.review_path(tmp_path)
    p.parent.mkdir(parents=True)
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows(rows)
    seen = []

    def runner(prompt):
        seen.append(prompt)
        return '[{"i":1,"label":"dev","names":[]}]'
    cfg = {"data_dir": tmp_path, "history": {"work_projects": ["shopapp", "ember"]}}
    assert history.reclassify(cfg, runner) == [("a", "Shopping list from the shop app", "personal", "dev")]
    assert "shopapp, ember" in seen[0] and "Movie night" not in seen[0] and "Work thing" not in seen[0]
    assert history.read_review(tmp_path)["a"]["label"] == "personal"  # nothing written
