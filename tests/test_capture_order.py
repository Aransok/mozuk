"""Captured messages keep claude.ai's own index and time; order and twin merge. Synthetic text only."""
import json

import pytest

from mozuk import capture, history
from mozuk.capture import host, layout, store
from mozuk.config import load_config
from mozuk.rescrub import _read

CHAT = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    cfg_file = tmp_path / "c.toml"
    cfg_file.write_text("[history.sources]\ncode = false\ncommit = false\nrules = false\n", "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg_file))
    return load_config()


def batch(rows, count=10, chat=CHAT):
    """rows: (index, text, time, source, id)"""
    ms = []
    for i, text, t, src, mid in rows:
        m = {"index": i, "role": "user", "text": text, "time": t}
        if src:
            m["source"] = src
        if mid:
            m["id"] = mid
        ms.append(m)
    return {"v": 1, "type": "capture", "chat": {"id": chat, "kind": "chat", "title": "Zebra garden"}, "count": count,
            "messages": ms}


def lines(cfg):
    p = cfg["data_dir"] / "archive" / capture.ARCHIVE_PATH
    return [json.loads(x) for x in _read(p).split(b"\n") if x.strip()]


def test_validate_source_and_apistate():
    ok = batch([(0, "zebra one", "2026-01-01T10:00:00Z", "api", None)])
    assert host.validate(ok) is None
    ok["messages"][0]["source"] = "dom"
    assert host.validate(ok) == "message-source"
    assert host.validate({"v": 1, "type": "apistate", "state": "ok"}) is None
    assert host.validate({"v": 1, "type": "apistate", "state": "fallback", "reason": "shape"}) is None
    for bad in ({"state": "fallback"}, {"state": "fallback", "reason": "x"}, {"state": "ok", "reason": "http"},
                {"state": "up"}, {"state": "ok", "extra": 1}):
        assert host.validate({"v": 1, "type": "apistate", **bad}) is not None


def test_claude_ai_index_may_pass_count_but_a_page_index_may_not():
    # a 2334-message chat whose claude.ai index runs to 2335 (gaps from edited turns): the batch was rejected whole
    assert host.validate(batch([(2335, "zebra late", "2026-01-01T10:00:00Z", "api", None)], count=2334)) is None
    assert host.validate(batch([(2335, "zebra late", "2026-01-01T10:00:00Z", "page", None)], count=2334)) == "message"
    assert host.validate(batch([(2335, "zebra late", None, None, None)], count=2334)) == "message"


def test_apistate_logs_one_line_per_change_and_no_content(cfg):
    def send(**kw):
        return host.handle(cfg, json.dumps({"v": 1, "type": "apistate", **kw}).encode())
    assert send(state="fallback", reason="http")["ok"] is True
    send(state="fallback", reason="http")
    send(state="ok")
    log = (capture.state_dir(cfg["data_dir"]) / "host.log").read_text("utf-8").splitlines()
    assert [ln.split(" ", 1)[1] for ln in log] == ["apistate state=fallback reason=http", "apistate state=ok"]
    assert layout.read_api(cfg)["state"] == "ok"


def test_apistate_ok_carries_the_list_time_and_logs_it_every_time(cfg):
    def send(**kw):
        return host.handle(cfg, json.dumps({"v": 1, "type": "apistate", **kw}).encode())
    assert send(state="ok", ms=4210)["ok"] is True
    assert send(state="ok", ms=3900)["ok"] is True
    for bad in ({"state": "ok", "ms": -1}, {"state": "ok", "ms": "4210"}, {"state": "ok", "ms": True},
                {"state": "fallback", "reason": "http", "ms": 5}):
        assert host.validate({"v": 1, "type": "apistate", **bad}) is not None
    log = (capture.state_dir(cfg["data_dir"]) / "host.log").read_text("utf-8").splitlines()
    assert [ln.split(" ", 1)[1] for ln in log] == ["apistate state=ok ms=4210", "apistate state=ok ms=3900"]


def test_record_fields_for_api_page_and_no_time():
    chat = {"id": CHAT, "title": "t", "kind": "chat"}
    base = {"index": 0, "role": "user", "text": "zebra"}

    def r(**kw):
        return store.record(chat, 3, {**base, **kw}, "2026-12-17T00:00:00Z")["message"]

    a = r(time="2026-01-01T10:00:00Z", source="api")
    assert (a["created_at"], a["captured_at"], a["time_source"]) == ("2026-01-01T10:00:00Z", "2026-12-17T00:00:00Z", "api")
    assert r(time="2026-01-01T10:00:00Z")["time_source"] == "page"
    n = r(time=None)
    assert (n["created_at"], n["time_source"]) == (None, "none")


def test_interleaved_flushes_read_in_api_order_with_own_times(cfg):
    odd = [(i, f"zebra {i}", f"2026-01-01T10:0{i}:00Z", "api", f"idodd{i:04d}") for i in (1, 3, 5)]
    even = [(i, f"zebra {i}", f"2026-01-01T10:0{i}:00Z", "api", f"ideven{i:03d}") for i in (2, 4, 6)]
    assert store.save(cfg, batch(even, count=7))["saved"] == 3  # the earlier save holds 2,4,6
    assert store.save(cfg, batch(odd, count=7))["saved"] == 3
    recs = [r for _, r in history.captured_chats(cfg["data_dir"])[CHAT]["records"]]
    assert [r["message"]["text"] for r in recs] == [f"zebra {i}" for i in range(1, 7)]
    assert all(r["message"]["created_at"].startswith("2026-01-01T10:0") for r in recs)
    assert len({r["conversation"]["captured_at"] for r in recs}) == 2  # each keeps its own captured_at
    assert all(r["message"]["captured_at"] == r["conversation"]["captured_at"] for r in recs)


def test_null_created_at_falls_back_to_captured_at_for_ts(cfg):
    rec = store.record({"id": CHAT, "title": "t", "kind": "chat"}, 1,
                       {"index": 0, "role": "user", "text": "zebra", "time": None}, "2026-12-17T00:00:00Z")
    assert history.captured_time(rec) == "2026-12-17T00:00:00Z"
    old = {"conversation": {"captured_at": "A"}, "message": {"created_at": "B"}}
    assert history.captured_time(old) == "B"


def dedupe_with(cfg, rows):
    """rows: (text, id or None) saved one by one, in order, as chat messages 0..n"""
    for n, (text, mid) in enumerate(rows):
        store.save(cfg, batch([(n, text, None, None, mid)], count=len(rows)))
    return store.dedupe(cfg)


OLD = "Steps to plant zebra grass in the garden:\nstep one dig a hole\nstep two add seed\nstep three water it well"
NEW = "Steps to plant zebra grass in the garden:\n\n- **step one** dig a hole\n- **step two** add seed\n- **step three** water it well"


def alive(cfg):
    return [r["message"]["text"] for r in lines(cfg) if r.get("type") == "message"]


def test_old_plain_record_merges_into_its_markdown_twin_and_is_idempotent(cfg):
    r = dedupe_with(cfg, [(OLD, None), (NEW, "idnew00001")])
    assert (r["before"], r["after"], r["merged_twins"]) == (2, 1, 1)
    assert alive(cfg) == [NEW]
    assert store.dedupe(cfg)["merged_twins"] == 0


def test_twin_with_a_small_text_difference_merges(cfg):
    r = dedupe_with(cfg, [(OLD, None), (NEW.replace("add seed", "add the seed"), "idnew00004")])
    assert (r["after"], r["merged_twins"]) == (1, 1)


def test_messages_that_only_share_an_opening_do_not_merge(cfg):
    other = "Steps to plant zebra grass in the garden: " + "then it rained for a week and nothing grew at all. " * 4
    r = dedupe_with(cfg, [(OLD, None), (other, "idnew00002")])
    assert (r["after"], r["merged_twins"]) == (2, 0)


def test_no_id_record_without_an_id_twin_stays(cfg):
    r = dedupe_with(cfg, [(OLD, None), ("a different message about birds", "idnew00003")])
    assert (r["after"], r["merged_twins"]) == (2, 0)


def test_same_length_different_text_does_not_merge(cfg):
    """Same opening and the same length is not enough: the rest of the text must be close too."""
    old = "Plan for today: " + "a" * 200
    new = "Plan for today: " + "b" * 200
    r = dedupe_with(cfg, [(old, None), (new, "idnew00004")])
    assert (r["after"], r["merged_twins"]) == (2, 0)


def test_cyrillic_twins_merge(cfg):
    old = "Готово. Пуснах тестовете и всички минаха, после качих промените в клона."
    twin = "**Готово.** Пуснах тестовете и всички минаха, после качих промените в клона."
    r = dedupe_with(cfg, [(old, None), (twin, "idnew00005")])
    assert r["merged_twins"] == 1


def test_different_cyrillic_messages_do_not_merge(cfg):
    old = "Готово. Пуснах тестовете и всички минаха, после качих промените в клона."
    other = "Съвсем друго съобщение за времето утре и за влака до София."
    r = dedupe_with(cfg, [(old, None), (other, "idnew00006")])
    assert (r["after"], r["merged_twins"]) == (2, 0)


def test_same_text_arriving_with_claude_ai_time_is_saved_once_more_and_never_replaced_by_page_time(cfg):
    page = batch([(0, "zebra one", None, None, "idapi00001")])
    api = batch([(77, "zebra one", "2026-12-16T10:00:00Z", "api", "idapi00001")])
    assert store.save(cfg, page)["saved"] == 1
    assert store.save(cfg, page)["unchanged"] == 1
    assert store.save(cfg, api)["saved"] == 1   # same text, now with claude.ai's index and time
    assert store.save(cfg, api)["unchanged"] == 1
    assert store.save(cfg, page)["unchanged"] == 1  # a page-only resend must not bury the api version
    r = store.dedupe(cfg)
    assert r["after"] == 1
    assert store.save(cfg, api)["unchanged"] == 1 and store.save(cfg, page)["unchanged"] == 1  # keys survive dedupe
    msgs = [x["message"] for x in lines(cfg) if x.get("type") == "message"]
    assert [(m["index"], m["created_at"], m["time_source"]) for m in msgs] == [(77, "2026-12-16T10:00:00Z", "api")]
