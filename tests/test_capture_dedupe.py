"""Captured chats keep one record per message. A message is the page's message id when it has one, else its sender and
text: the index is only the place on screen when claude.ai renders a long chat in part. dedupe() folds an archive that
already has repeats (newest wins). Synthetic text only."""
import json

import pytest

from mozuk import capture
from mozuk.capture import store
from mozuk.config import load_config
from mozuk.rescrub import _read

CHAT = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
TEXTS = ["zebra one", "zebra two", "zebra three", "zebra four", "zebra five", "zebra six"]
IDS = [f"aaaaaaaa-0000-4000-8000-00000000000{i}" for i in range(6)]


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    cfg_file = tmp_path / "c.toml"  # never the user's real config
    cfg_file.write_text("[history.sources]\ncode = false\ncommit = false\nrules = false\n", "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg_file))
    return load_config()


def msg(lo, hi, ids=False, texts=TEXTS, index_from_zero=False):
    """Messages lo..hi-1 of the chat as the page shows them. index_from_zero: the old layout, where the index was the
    place on screen."""
    roles = ("user", "assistant")
    ms = []
    for n, i in enumerate(range(lo, hi)):
        m = {"index": n if index_from_zero else i, "role": roles[i % 2], "text": texts[i], "time": None}
        if ids:
            m["id"] = IDS[i]
        ms.append(m)
    return {"v": 1, "type": "capture", "chat": {"id": CHAT, "kind": "chat", "title": "Zebra garden"},
            "count": max(hi, len(ms)), "messages": ms}


def texts(cfg):
    p = cfg["data_dir"] / "archive" / capture.ARCHIVE_PATH
    out = []
    for ln in _read(p).split(b"\n"):
        if ln.strip():
            r = json.loads(ln)
            if r.get("type") == "message":
                out.append(r["message"]["text"])
    return out


def test_growing_chat_captured_three_times_gives_one_record_per_message(cfg):
    for hi in (2, 4, 6):
        assert store.save(cfg, msg(0, hi))["ok"] is True
    assert sorted(texts(cfg)) == sorted(TEXTS)


@pytest.mark.parametrize("ids", [True, False])
def test_shifting_rendered_range_gives_one_record_per_message(cfg, ids):
    """A long chat rendered in part: each capture shows another window, indexed from 0 on screen."""
    for lo, hi in ((0, 4), (2, 6), (1, 5)):
        assert store.save(cfg, msg(lo, hi, ids=ids, index_from_zero=True))["ok"] is True
    assert sorted(texts(cfg)) == sorted(TEXTS)


def test_message_id_and_place_survive_into_the_record(cfg):
    store.save(cfg, msg(2, 4, ids=True))
    p = cfg["data_dir"] / "archive" / capture.ARCHIVE_PATH
    recs = [json.loads(ln)["message"] for ln in _read(p).split(b"\n") if ln.strip()]
    assert [(m["index"], m["id"]) for m in recs] == [(2, IDS[2]), (3, IDS[3])]


def test_edited_message_with_an_id_keeps_the_newest_text_after_dedupe(cfg):
    store.save(cfg, msg(0, 2, ids=True))
    edited = TEXTS[:1] + ["zebra two, edited"] + TEXTS[2:]
    store.save(cfg, msg(0, 2, ids=True, texts=edited))
    assert texts(cfg) == ["zebra one", "zebra two", "zebra two, edited"]
    r = store.dedupe(cfg)
    assert (r["before"], r["after"], r["chats"]) == (3, 2, 1)
    assert texts(cfg) == ["zebra one", "zebra two, edited"]
    store.save(cfg, msg(0, 2, ids=True, texts=edited))  # keys were rebuilt: nothing added
    assert texts(cfg) == ["zebra one", "zebra two, edited"]
    assert store.dedupe(cfg)["chats"] == 0


def test_dedupe_folds_old_repeats_and_an_old_line_without_id_into_the_one_with_id(cfg):
    store.save(cfg, msg(0, 2))
    store.save(cfg, msg(0, 2, ids=True))  # the same two messages, now with ids
    assert len(texts(cfg)) == 4
    assert store.dedupe(cfg)["after"] == 2
    assert sorted(texts(cfg)) == ["zebra one", "zebra two"]


def test_dedupe_folds_an_old_plain_text_line_into_the_new_markdown_one(cfg):
    old = ["zebra one", "Paste this:\n\nCopied\n\nstep one\nstep two"]
    new = ["zebra one", "Paste this:\n\n```\nstep one\nstep two\n```"]
    store.save(cfg, msg(0, 2, texts=old))
    store.save(cfg, msg(0, 2, ids=True, texts=new))
    store.dedupe(cfg)
    assert texts(cfg) == new


def test_dedupe_keeps_line_numbers(cfg):
    store.save(cfg, msg(0, 2))
    store.save(cfg, msg(0, 2, ids=True))
    p = cfg["data_dir"] / "archive" / capture.ARCHIVE_PATH
    before = len(_read(p).split(b"\n"))
    store.dedupe(cfg)
    assert len(_read(p).split(b"\n")) == before


def test_dedupe_with_no_archive_is_a_no_op(cfg):
    assert store.dedupe(cfg) == {"ok": True, "before": 0, "after": 0, "chats": 0}
