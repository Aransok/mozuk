"""Backfill: claude.ai's message list as fingerprints gives archived messages their real index and time. Synthetic text."""
import json

import pytest

from mozuk.capture import host, store
from mozuk.config import load_config
from mozuk.rescrub import _read

CHAT = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
U1 = "11111111-aaaa-4aaa-8aaa-000000000001"
U2 = "11111111-aaaa-4aaa-8aaa-000000000002"
U3 = "11111111-aaaa-4aaa-8aaa-000000000003"
CH = {"id": CHAT, "kind": "chat", "title": "Zebra garden"}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    cfg_file = tmp_path / "c.toml"
    cfg_file.write_text("[history.sources]\ncode = false\ncommit = false\nrules = false\n", "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg_file))
    return load_config()


def save(cfg, rows):
    """rows: (page index, role, text, time or None, id or None)"""
    msgs = [{"index": i, "role": r, "text": t, "time": tm, **({"id": mid} if mid else {})} for i, r, t, tm, mid in rows]
    reply = store.save(cfg, {"chat": CH, "count": 10, "messages": msgs})
    assert reply["ok"] is True
    return reply


def entry(uid, sender, index, text, time="2026-12-17T10:00:00Z"):
    return {"id": uid, "sender": sender, "index": index, "time": time, "fp": store._fp(text), "head": store._head(text),
            "size": len(store.plain(text))}


def ask(cfg, entries):
    obj = {"v": 1, "type": "backfill", "chat": CH, "count": 3000, "entries": entries}
    assert host.validate(obj) is None
    return host.handle(cfg, json.dumps(obj).encode())


def lines(cfg):
    p = cfg["data_dir"] / "archive" / "capture" / "records.jsonl.zst"
    out = []
    for ln in _read(p).split(b"\n"):
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if rec.get("type") == "message":
            out.append(rec["message"])
    return out


def final(cfg):
    store.dedupe(cfg)
    return lines(cfg)


def test_match_gives_an_old_record_its_real_index_and_time(cfg):
    save(cfg, [(0, "user", "zebra question about gardens", "2026-12-17T12:00:00Z", None)])  # an old, no-id, flush-timed record
    r = ask(cfg, [entry(U1, "human", 2081, "zebra question about gardens", "2026-12-17T05:22:02.662Z")])
    assert (r["matched"], r["upgraded"], r["need"]) == (1, 1, [])
    (m,) = [x for x in final(cfg) if x["text"]]
    assert (m["time_source"], m["index"], m["created_at"], m["id"]) == ("api", 2081, "2026-12-17T05:22:02.662Z", U1)


def test_markdown_against_plain_still_matches(cfg):
    save(cfg, [(0, "assistant", "plant the zebra grass in spring", None, None)])
    r = ask(cfg, [entry(U2, "assistant", 7, "**Plant** the `zebra` grass in spring")])
    assert r["matched"] == 1 and r["need"] == []


def test_no_match_asks_for_the_text_and_changes_nothing(cfg):
    save(cfg, [(0, "user", "zebra question about gardens", None, None)])
    r = ask(cfg, [entry(U1, "human", 5, "a different message that is not saved")])
    assert (r["matched"], r["upgraded"], r["need"], r["unmatched_records"]) == (0, 0, [U1], 1)
    assert [m["time_source"] for m in lines(cfg)] == ["none"]


def test_same_text_in_two_turns_matches_by_order(cfg):
    save(cfg, [(0, "user", "ok thanks", None, "pageid-one"), (1, "user", "ok thanks", None, "pageid-two")])
    r = ask(cfg, [entry(U2, "human", 40, "ok thanks"), entry(U1, "human", 10, "ok thanks")])  # list order is not index order
    assert (r["matched"], r["need"]) == (2, [])
    got = {m["id"]: m["index"] for m in final(cfg) if m.get("time_source") == "api"}
    assert got == {U1: 10, U2: 40}  # the first saved record got the lower index


def test_one_record_two_turns_gives_the_earlier_turn_and_asks_for_the_other(cfg):
    save(cfg, [(0, "user", "ok thanks", None, None)])
    r = ask(cfg, [entry(U1, "human", 10, "ok thanks"), entry(U2, "human", 40, "ok thanks")])
    assert (r["matched"], r["need"]) == (1, [U2])
    assert [m["index"] for m in final(cfg) if m.get("time_source") == "api"] == [10]


def test_a_record_with_the_page_id_matches_by_id_and_a_second_run_is_a_no_op(cfg):
    save(cfg, [(0, "user", "page text of the turn", "2026-12-17T12:00:00Z", U1)])
    first = ask(cfg, [entry(U1, "human", 3, "claude.ai text that differs a lot")])
    assert (first["matched"], first["upgraded"]) == (1, 1)
    second = ask(cfg, [entry(U1, "human", 3, "claude.ai text that differs a lot")])
    assert (second["matched"], second["upgraded"], second["already"]) == (0, 0, 1)


def test_the_other_sender_never_matches(cfg):
    save(cfg, [(0, "user", "zebra question about gardens", None, None)])
    r = ask(cfg, [entry(U1, "assistant", 5, "zebra question about gardens")])
    assert (r["matched"], r["need"]) == (0, [U1])


def test_entries_carry_no_text_and_a_bad_entry_is_refused():
    base = {"v": 1, "type": "backfill", "chat": CH, "count": 5, "entries": [entry(U1, "human", 1, "zebra")]}
    assert host.validate(base) is None
    bad = json.loads(json.dumps(base))
    bad["entries"][0]["text"] = "zebra"
    assert host.validate(bad) == "entry"
    bad = json.loads(json.dumps(base))
    bad["entries"][0]["fp"] = "not hex"
    assert host.validate(bad) == "entry"
    assert host.validate({**base, "entries": []}) == "entries"


def test_blocked_chat_is_refused(cfg, monkeypatch):
    from mozuk import capture
    monkeypatch.setattr(capture, "blocked", lambda d: {CHAT})
    assert ask(cfg, [entry(U1, "human", 1, "zebra")]) == {"ok": False, "error": "blocked", "type": "backfill"}


def test_counts_say_how_each_record_was_matched(cfg):
    save(cfg, [(0, "user", "zebra question about gardens", None, None),            # by exact text
               (1, "assistant", "plant the zebra grass in spring and water it twice every single week", None, None),  # by head: claude.ai's text is a bit longer
               (2, "user", "an id'd message", None, U3)])                            # by id
    r = ask(cfg, [entry(U1, "human", 1, "zebra question about gardens"),
                  entry(U2, "assistant", 2, "plant the zebra grass in spring and water it twice every single week ok"),
                  entry(U3, "human", 3, "an id'd message")])
    assert (r["matched"], r["by_id"], r["by_fp"], r["by_head"]) == (3, 1, 1, 1)


def test_the_host_log_line_carries_the_counts_and_no_text(cfg):
    save(cfg, [(0, "user", "zebra question about gardens", None, None)])
    ask(cfg, [entry(U1, "human", 1, "zebra question about gardens")])
    log = (cfg["data_dir"] / "capture" / "host.log").read_text("utf-8")
    line = next(ln for ln in log.splitlines() if " backfill " in ln)
    assert "matched=1 by_id=0 by_fp=1 by_head=0" in line and "zebra" not in log
