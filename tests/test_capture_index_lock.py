# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser starts one host process per message, so captures run side by side. Each must write the search index while it
still holds the archive lock, and 20 at once must end with a clean keyword index. Synthetic chats only."""
import csv
import json
import struct
import subprocess
import sys

import pytest

from mozuk import history
from mozuk.capture import store
from mozuk.config import load_config
from mozuk.history_index import fts_ghosts, open_db
from mozuk.hook import lock_path

COLS = ["id", "title", "messages", "label", "names", "default", "override", "final"]
CHATS = [f"0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c{n:02d}" for n in range(10)]
HOST = ("import sys; from mozuk.capture import host; from mozuk.config import load_config; "
        "sys.exit(host.serve(load_config(), sys.stdin.buffer, sys.stdout.buffer))")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    cfg_file = tmp_path / "c.toml"  # never the user's real config
    cfg_file.write_text("[history.sources]\ncode = false\ncommit = false\nrules = false\n", "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg_file))
    cfg = load_config()
    p = history.review_path(cfg["data_dir"])
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        for cid in CHATS:
            w.writerow({c: {"id": cid, "title": "t", "label": "dev", "override": "include"}.get(c, "") for c in COLS})
    open_db(cfg["data_dir"]).close()  # an index must exist, else captures skip it
    return cfg


def capture_msg(chat_id, word, messages=8):
    return {"v": 1, "type": "capture", "chat": {"id": chat_id, "kind": "chat", "title": "planner"}, "count": messages,
            "messages": [{"index": i, "role": "user" if i % 2 == 0 else "assistant", "id": f"{chat_id}-{i}",
                          "text": f"{word} message number {i} about the shared garden plan", "time": None}
                         for i in range(messages)]}


def run_together(msgs):
    """One host process per message, all started before any gets its input. Returns the replies."""
    procs = [subprocess.Popen([sys.executable, "-c", HOST], stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in msgs]
    for p, m in zip(procs, msgs):
        d = json.dumps(m).encode()
        p.stdin.write(struct.pack("<I", len(d)) + d)
        p.stdin.close()
    replies = []
    for p in procs:
        out = p.stdout.read()
        assert p.wait(timeout=120) == 0
        replies.append(json.loads(out[4:4 + struct.unpack("<I", out[:4])[0]]))
    return replies


def test_twenty_captures_at_once_leave_a_clean_index(cfg):
    # every chat twice with different words: the second write of a chat deletes and rewrites the rows of the first
    todo = [capture_msg(cid, word) for word in ("first", "second") for cid in CHATS]
    for _ in range(5):  # "busy" is a normal answer, the extension sends again later
        replies = run_together(todo)
        bad = [r for r in replies if not (r["ok"] or r.get("error") == "busy")]
        assert not bad, bad
        todo = [m for m, r in zip(todo, replies) if not r["ok"]]
        if not todo:
            break
    assert not todo
    conn = open_db(cfg["data_dir"])
    try:
        assert fts_ghosts(conn) == 0
        docs = {r[0] for r in conn.execute("SELECT DISTINCT doc_id FROM chunk")}
        rows = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
        indexed = conn.execute("SELECT COUNT(*) FROM chunk_fts_docsize").fetchone()[0]
    finally:
        conn.close()
    assert docs == set(CHATS) and rows == indexed


def test_index_is_written_while_the_lock_is_held(cfg, monkeypatch):
    held = []
    real_index, real_drop = store.index_chat, store._drop_rows
    lock = lock_path(cfg["data_dir"])

    monkeypatch.setattr(store, "index_chat", lambda *a: held.append(("index", lock.exists())) or real_index(*a))
    store.save(cfg, capture_msg(CHATS[0], "first"))
    edited = capture_msg(CHATS[0], "second")
    store.save(cfg, edited)
    store.dedupe(cfg)
    monkeypatch.setattr(store, "_drop_rows", lambda *a: held.append(("drop", lock.exists())) or real_drop(*a))
    store.forget(cfg, CHATS[0])

    assert [kind for kind, _ in held] == ["index", "index", "index", "drop"]
    assert all(there for _, there in held), held
