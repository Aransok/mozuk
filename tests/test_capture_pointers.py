"""After the capture archive is rewritten (dedupe), every chunk still points at its own message and mozuk_get returns it."""
import csv
import json

import pytest

from mozuk import capture, history, history_index
from mozuk.capture import store
from mozuk.config import load_config
from mozuk.rescrub import _read

CHAT = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
TEXTS = ["zebra question one", "zebra answer one", "zebra question two", "zebra answer two"]
IDS = [f"aaaaaaaa-0000-4000-8000-00000000000{i}" for i in range(4)]


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    cfg_file = tmp_path / "c.toml"
    cfg_file.write_text("[history.sources]\ncode = false\ncommit = false\nrules = false\n", "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg_file))
    return load_config()


def send(cfg, lo, hi, ids):
    msgs = [{"index": i, "role": ("user", "assistant")[i % 2], "text": TEXTS[i], "time": None,
             **({"id": IDS[i]} if ids else {})} for i in range(lo, hi)]
    store.save(cfg, {"chat": {"id": CHAT, "kind": "chat", "title": "Zebra garden"}, "count": hi, "messages": msgs})


def test_get_returns_the_right_text_after_the_archive_is_rewritten(cfg):
    history_index.open_db(cfg["data_dir"]).close()
    p = history.review_path(cfg["data_dir"])
    p.parent.mkdir(parents=True, exist_ok=True)
    cols = ["id", "title", "messages", "label", "names", "default", "override", "final"]
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerow({"id": CHAT, "label": "dev"})
    send(cfg, 0, 4, ids=False)   # an old, plain line for each message
    send(cfg, 0, 4, ids=True)    # the same messages again with claude.ai's ids: dedupe must fold the old lines away
    arc = cfg["data_dir"] / "archive" / capture.ARCHIVE_PATH
    before = len(_read(arc).split(b"\n"))
    assert store.dedupe(cfg)["after"] == 4
    assert len(_read(arc).split(b"\n")) == before  # rewritten, same line count
    history_index.sync(cfg, min_free=1 << 62, free=lambda: 0)  # keyword rows, as the daily sync without RAM
    conn = history_index.open_db(cfg["data_dir"])
    try:
        rows = conn.execute("SELECT id, text, archive_path, line FROM chunk WHERE source='claude-ai'").fetchall()
    finally:
        conn.close()
    assert sorted(r["text"] for r in rows) == sorted(TEXTS)
    lines = _read(arc).split(b"\n")
    for r in rows:
        assert json.loads(lines[r["line"] - 1])["message"]["text"] == r["text"]  # the pointer (1-based) is its own message
        got = history_index.get_chunk(cfg, r["id"], 0)
        assert r["text"] in got and f"{r['archive_path']}:{r['line']}" in got
