"""T5 first case (live test 2026-12-06): "was the router hook approved and installed" must surface the later OFF
decision, newest first, with a contradiction flag. Synthetic text modelled on the real messages."""
import json

import zstandard
from test_history_index import Fake
from conftest import unframed
from mozuk import history, history_index, mcp_server

MSGS = [  # (date, sender, text)
    ("2026-11-20", "human", "Next: install the router hook and test it on 3 real prompts."),
    ("2026-11-21", "assistant", "The router hook is approved and installed in settings.json."),
    ("2026-11-22", "human", "my wifi router needs a driver install"),
    ("2026-12-04", "assistant", "Questions: 1. Turn the router hook off? (y/n)"),
    ("2026-12-04", "human", "1. y. Turn the router hook off and unload the embedder after it."),
    ("2026-12-05", "assistant", "Done: the router hook is removed and bge-m3 is unloaded."),
]


def _cfg(tmp_path, msgs=None, one_chat=False):
    data = tmp_path / "data"
    lines = [json.dumps({"type": "message", "conversation": {"uuid": "c0" if one_chat else f"c{i}", "name": f"chat {i}"},
                         "message": {"uuid": "m", "sender": s, "text": t, "content": [{"type": "text", "text": t}],
                                     "created_at": f"{d}T10:00:00Z"}}) for i, (d, s, t) in enumerate(msgs or MSGS)]
    p = data / "archive" / history.CLAUDE_AI_PATH
    p.parent.mkdir(parents=True)
    p.write_bytes(zstandard.ZstdCompressor().compress(("\n".join(lines) + "\n").encode()))
    cfg = {"data_dir": data, "history": {"sources": {"code": False, "rules": False}, "exclude_titles": []}}
    history_index.sync(cfg, embedder=Fake())
    return cfg


Q = "was the router hook approved and installed"


def test_router_hook_off_found_newest_first_and_flagged(tmp_path):
    cfg = _cfg(tmp_path)
    assert history_index.is_decision_question(Q)
    assert history_index.topic_terms(Q) == ["router", "hook"]
    hits, _, flag = history_index.decision_hits(cfg, Q, emb=Fake())
    texts = [h["text"] for h in hits]
    assert texts[0].startswith("Done: the router hook is removed")
    assert any("y. Turn the router hook off" in t for t in texts)
    assert all("wifi" not in t for t in texts)  # names "router" but not the topic
    assert [h["ts"] for h in hits if h["stance"]] == sorted((h["ts"] for h in hits if h["stance"]), reverse=True)
    assert flag.startswith("CONTRADICTION: newest says OFF (2026-12-05") and "older says ON" in flag
    stances = {h["text"][:20]: h["stance"] for h in hits}
    assert stances["Questions: 1. Turn t"] == ""  # a question is not a decision
    assert stances["The router hook is a"] == "on"


def test_no_flag_when_all_agree(tmp_path):
    cfg = _cfg(tmp_path)
    hits, _, flag = history_index.decision_hits(cfg, "what did we decide about unloading the embedder", emb=Fake())
    assert flag == "" and hits


def test_intent_and_stance_rules():
    d = history_index.is_decision_question
    assert d("what did we decide about the Ember camera") and d("is the router hook on") and d("какво решихме за хостинга")
    assert not d("find the chat about the sticker design")
    assert history_index.stance("We will turn the hook off now.", ["hook"]) == "off"
    assert history_index.stance("Hook stays on. Then we turned it off? maybe", ["hook"]) == "on"


def test_mcp_history_routes_decisions_and_guards_empty_query(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "cached", lambda c: Fake())
    out = unframed(mcp_server.mozuk_history(Q))
    assert out.startswith("CONTRADICTION: newest says OFF") and "[off reconfirmed]" in out and "[off decided]" in out
    assert "DECISION: OFF, decided 2026-12-04" in out and "reconfirmed 2026-12-05" in out
    out = unframed(mcp_server.mozuk_decisions("router hook"))
    assert out.startswith("no approved decision rows") and "CONTRADICTION" in out
    assert "needs query" in mcp_server.mozuk_history("  ")
    assert history_index._tokens(out) <= history_index.HIT_TOKENS + 60


MENTIONS = [
    ("2026-12-04", "assistant", "Questions: 1. Turn the router hook off? (y/n)"),
    ("2026-12-04", "human", "1. y. Turn the router hook off and unload the embedder after it."),
    ("2026-12-06", "assistant", "| newer | older | topic |\n|---|---|---|\n| 2026-12-04 | 2026-11-20 | router hook turned off |\n"
                                "| 2026-12-05 | 2026-11-21 | router hook disabled |"),
    ("2026-12-06", "human", '<pasted_content id="x1">Recall check: the router hook decision (turn the router hook off) '
                            'is not in the table.</pasted_content>'),
    ("2026-12-06", "assistant", "Should we look at the router hook again next week?"),
]


def test_plain_mentions_quotes_and_tables_never_outrank_the_statement(tmp_path):
    cfg = _cfg(tmp_path, MENTIONS)
    hits, _, flag = history_index.decision_hits(cfg, Q, k=6, emb=Fake())
    texts = [h["text"] for h in hits]
    assert texts[0].startswith("1. y. Turn the router hook off")  # the only chunk that states a stance leads
    assert hits[0]["stance"] == "off" and flag == ""
    assert len(hits) == 5  # the question, the table, the pasted recall and the new question are still found, after it
    assert all(h["stance"] == "" for h in hits[1:])  # and are not presented as decisions
    assert history_index.decision_hits(cfg, Q, k=1, emb=Fake())[0][0]["text"] == texts[0]


def test_a_judged_decision_in_pasted_text_is_a_statement(tmp_path):
    import csv

    from mozuk import decisions
    msgs = [("2026-12-04", "assistant", "Questions: 1. Turn the router hook off? (y/n)"),
            ("2026-12-04", "human", '<pasted_content id="be9a">1. y. Turn the router hook off now.</pasted_content>'),
            ("2026-12-06", "assistant", "Reminder: the router hook discussion goes on, router hook status pending.")]
    cfg = _cfg(tmp_path, msgs, one_chat=True)
    decisions.sync(cfg)
    path = decisions.review_path(cfg["data_dir"])
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [r["around"][:10] for r in rows] == ["[question]"]
    rows[0]["real"] = "y"
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    decisions.sync(cfg)  # loads the verdict into the decision table
    top = history_index.decision_hits(cfg, Q, k=1, emb=Fake())[0][0]
    assert "Turn the router hook off now" in top["text"] and top["stance"] == "off"


def test_what_counts_as_a_statement():
    h = {"doc_id": "d", "line": 5, "role": "user",
         "text": '<pasted_content id="a">1. y. Turn the router hook off now.</pasted_content>'}
    keys, none = ["router hook"], (set(), set())
    assert not history_index._states(h, keys, none)  # pasted material is a mention until Doan judges it real
    assert history_index._states(h, keys, ({("d", 5)}, set()))
    plain = {"doc_id": "d", "line": 6, "role": "assistant", "text": "We turned the router hook off today."}
    assert history_index._states(plain, keys, none)
    assert not history_index._states(plain, keys, (set(), {("d", 6)}))  # judged not real
    table = {**plain, "text": "| a | b |\n|---|---|\n| router hook turned off | x |"}
    assert not history_index._states(table, keys, none)
    assert not history_index._states({**plain, "text": "Should we turn the router hook off?"}, keys, none)


def _judge_questions_real(cfg):
    import csv

    from mozuk import decisions
    decisions.sync(cfg)
    path = decisions.review_path(cfg["data_dir"])
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["real"] = "y" if r["around"].startswith("[question]") else ""
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    decisions.sync(cfg)


def test_a_judged_decision_outranks_newer_narration_with_a_stance_phrase(tmp_path):
    msgs = [("2026-12-04", "assistant", "Questions: 1. Turn the router hook off? (y/n)"),
            ("2026-12-04", "human", "1. y. Turn the router hook off and unload the embedder after it."),
            ("2026-12-06", "assistant", "Recap of the miner work: earlier the router hook was turned off, and the "
                                        "recall check now finds it.")]
    cfg = _cfg(tmp_path, msgs, one_chat=True)
    before = history_index.decision_hits(cfg, Q, emb=Fake())[0]
    assert before[0]["text"].startswith("Recap of the miner work")  # unjudged: newest stance statement leads
    _judge_questions_real(cfg)
    hits, _, flag = history_index.decision_hits(cfg, Q, emb=Fake())
    assert hits[0]["text"].startswith("1. y. Turn the router hook off")  # judged real: tier 1
    assert hits[1]["text"].startswith("Recap of the miner work") and flag == ""  # both say OFF


def test_contradiction_flag_compares_dates_across_tiers(tmp_path):
    msgs = [("2026-12-04", "assistant", "Questions: 1. Turn the router hook off? (y/n)"),
            ("2026-12-04", "human", "1. y. Turn the router hook off and unload the embedder after it."),
            ("2026-12-08", "human", "We turned the router hook back on today, the new prompts need it.")]
    cfg = _cfg(tmp_path, msgs, one_chat=True)
    _judge_questions_real(cfg)
    hits, _, flag = history_index.decision_hits(cfg, Q, emb=Fake())
    assert hits[0]["text"].startswith("1. y.")  # the judged decision leads the list
    assert flag.startswith("CONTRADICTION: newest says ON (2026-12-08")  # but the newer stance still raises the flag


def test_a_session_never_gets_its_own_chunks_back(tmp_path, monkeypatch):
    from mozuk import decisions
    msgs = [("2026-12-04", "assistant", "Questions: 1. Turn the router hook off? (y/n)"),
            ("2026-12-04", "human", "1. y. Turn the router hook off and unload the embedder after it.")]
    cfg = _cfg(tmp_path, msgs, one_chat=True)
    _judge_questions_real(cfg)
    assert history_index.decision_hits(cfg, Q, emb=Fake())[0]
    assert decisions.query(cfg, "router hook")
    assert history_index.search(cfg, "router hook", emb=Fake(), include_old=True)[0]
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "c0")  # the caller is that very chat
    assert history_index.decision_hits(cfg, Q, emb=Fake())[0] == []
    assert decisions.query(cfg, "router hook") == []
    assert history_index.search(cfg, "router hook", emb=Fake(), include_old=True)[0] == []
    assert history_index.lookup(cfg, Q, emb=Fake()) == []  # the path mozuk_history and the eval use


def test_unknown_session_skips_code_sessions_touched_in_the_last_30_minutes(tmp_path):
    import datetime
    conn = history_index.open_db(tmp_path)
    now = datetime.datetime(2026, 12, 6, 12, 0, tzinfo=datetime.timezone.utc)
    rows = [("a", "code", "fresh", "2026-12-06T11:45:00.000Z"), ("b", "code", "old", "2026-12-06T10:00:00.000Z"),
            ("c", "claude-ai", "chat", "2026-12-06T11:59:00.000Z")]
    for cid, src, doc, ts in rows:
        conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, lang, archive_path, line, part, text, "
                     "hash) VALUES(?,?,?,'p',?,'user','en','x',1,0,'t','h')", (cid, src, doc, ts))
    assert history_index.own_docs(conn, session="", now=now) == {"fresh"}  # claude.ai chats are never the caller
    assert history_index.own_docs(conn, session="abc", now=now) == {"abc"}
    conn.close()


def test_a_judged_decision_is_found_by_its_own_words(tmp_path):
    msgs = [("2026-11-17", "assistant", "Open points:\n1. Scanner: plain text scanning or the cloud model?\n"
                                        "2. Keep the old index?"),
            ("2026-11-17", "human", "1 try plain text scanning first and add the cloud model later when it fails 2 y")]
    cfg = _cfg(tmp_path, msgs, one_chat=True)
    q = "the scanning thing, first plain then cloud"
    conn = history_index.open_db(cfg["data_dir"])
    allowed = {r[0] for r in conn.execute("SELECT id FROM chunk")}
    answer = conn.execute("SELECT id FROM chunk WHERE role='user'").fetchone()[0]
    assert history_index._decision_ids(conn, q, allowed) == []  # no decision table yet
    conn.close()
    _judge_questions_real(cfg)
    conn = history_index.open_db(cfg["data_dir"])
    assert history_index._decision_ids(conn, q, allowed) == [answer]
    assert history_index._decision_ids(conn, "the old printer driver", allowed) == []  # shares one word only
    assert history_index._decision_ids(conn, q, allowed - {answer}) == []  # a filtered-out chunk stays out
    conn.close()
    hits, _ = history_index.search(cfg, q, k=1, mode="keyword", include_old=True)
    assert hits[0]["id"] == answer


def test_stance_trigger_is_narrow():
    s = history_index.is_stance_question
    assert s("what did we decide about the camera") and s("was the hook approved") and s("turn the hook off") and s("какво решихме за хостинга")
    assert not s("what did we try with the scanner") and not s("why did we drop the old app") and not s("where did we talk about ocr")
    assert history_index.is_decision_question("what did we try with the scanner")  # still decision-shaped, so it is merged


RECALL = [  # (date, sender, text)
    ("2026-11-01", "human", "the scanner software should sort every scanned page by type and by year"),
    ("2026-11-02", "assistant", "Scan sorter plan: read the page, find the type, file it under the year"),
    ("2026-11-03", "human", "unrelated: the garden hose is leaking again"),
    ("2026-11-04", "human", "we drop the old garden app, it never worked"),
]


def test_recall_question_merges_decisions_and_search(tmp_path):
    cfg = _cfg(tmp_path, RECALL)
    q = "what did we try with the scanner software that sorts pages"
    assert history_index.is_decision_question(q) and not history_index.is_stance_question(q)
    hits = history_index.lookup(cfg, q, k=3, emb=Fake())
    assert any("scanner software should sort" in h["text"] for h in hits[:2])
    assert len({h["id"] for h in hits}) == len(hits)  # no repeats when both lists return the same chunk
    ids = [h["id"] for h in hits]
    assert [h["id"] for h in history_index.merged_hits(cfg, q, k=3, emb=Fake())] == ids


def test_a_judged_decision_still_goes_first_in_a_merged_answer(tmp_path):
    cfg = _cfg(tmp_path, RECALL)
    q = "why did we drop the old garden app"
    hits = history_index.merged_hits(cfg, q, k=3, emb=Fake())
    assert hits and "drop the old garden app" in hits[0]["text"]  # the stance statement is first
    assert hits[0].get("tier", 2) < 2


def test_decision_date_is_the_first_statement_and_restatements_are_reconfirmed(tmp_path):
    msgs = MSGS + [("2026-12-06", "assistant", "Recap: the router hook stays off, as decided."),
                   ("2026-12-07", "human", "ok the router hook stays off")]
    cfg = _cfg(tmp_path, msgs)
    hits, note, flag = history_index.decision_hits(cfg, Q, k=2, emb=Fake())  # k=2: the origin would be cut by date
    origin = [h for h in hits if h.get("dstate") == "decided"]
    assert len(origin) == 1 and origin[0]["ts"].startswith("2026-12-04") and "Turn the router hook off" in origin[0]["text"]
    assert origin[0]["reconfirmed"] == ["2026-12-05", "2026-12-06", "2026-12-07"]
    out = history_index.format_decisions(hits, note, flag, Q)
    assert "DECISION: OFF, decided 2026-12-04" in out and "reconfirmed 2026-12-05, 2026-12-06, 2026-12-07" in out
    assert "decided 2026-12-07" not in out  # the newest restatement is not the decision date


def _add_commit(cfg, cid, doc_id, repo, ts, text):
    conn = history_index.open_db(cfg["data_dir"])
    try:
        cur = conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, lang, archive_path, line, part, text, hash) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (cid, "commit", doc_id, repo, ts, "assistant", "en",
                                                               f"commit:{repo}", 1, 0, text, cid))
        conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)", (cur.lastrowid, text, repo))
        conn.commit()
    finally:
        conn.close()


def test_a_commit_joins_a_decision_only_by_session_or_same_day_and_repo(tmp_path):
    cfg = _cfg(tmp_path)
    _add_commit(cfg, "k-other", "session_other", "example-lab", "2026-12-06T13:00:00Z",
                "Commit 3904350 in example-lab: say how many router hook rows are hidden; turn the router hook off display")
    _add_commit(cfg, "k-same", "c4", "example-lab", "2026-12-09T09:00:00Z",
                "Commit abc1234 in example-lab: turn the router hook off")
    ids = {h["id"] for h in history_index.decision_hits(cfg, Q, emb=Fake())[0]}
    assert "k-other" not in ids  # names the topic, but another session on another day
    assert "k-same" in ids  # same session as the decision
    anchor = {"doc_id": "s1", "ts": "2026-12-06T10:00:00Z", "project": "c:\work space\example-lab"}
    commit = {"doc_id": "session_x", "ts": "2026-12-06T18:00:00Z", "project": "example-lab"}
    assert history_index._commit_linked(commit, [anchor])  # same day and repo
    assert not history_index._commit_linked({**commit, "project": "broffice-app"}, [anchor])
