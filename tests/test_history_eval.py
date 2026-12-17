"""P10 scorer: ranks, MRR, recall, per-tag counts and the three modes. Fake embedder, synthetic data."""
from test_history_index import CONVS, Fake, _cfg, _data
from mozuk import history_eval, history_index


def _setup(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    conn = history_index.open_db(data)
    try:
        row = conn.execute("SELECT doc_id, line FROM chunk WHERE text LIKE '%login module%'").fetchone()
    finally:
        conn.close()
    return cfg, row["doc_id"], row["line"]


def test_score_hit_mrr_recall_and_tags(tmp_path):
    cfg, doc, line = _setup(tmp_path)
    qs = [{"id": 1, "q": "login module broffice", "tags": ["code"], "gold": [{"source": "claude-ai", "doc_id": doc, "line": line}]},
          {"id": 2, "q": "login module broffice", "tags": ["code", "vague"], "gold": [{"source": "claude-ai", "doc_id": "nope", "line": None}]},
          {"id": 3, "q": "login module broffice", "tags": ["x"], "gold": [{"source": "claude-ai", "doc_id": doc, "line": line + 500}]}]
    r = history_eval.score(cfg, qs, emb=Fake())
    assert [row[2] > 0 for row in r["rows"]] == [True, False, True]   # doc hit
    assert [row[3] > 0 for row in r["rows"]] == [True, False, False]  # location hit needs the line within slack
    assert r["hit"] == 2 and r["loc"] == 1
    assert r["mrr"] == round((1 / r["rows"][0][2] + 1 / r["rows"][2][2]) / 3, 3)
    assert r["recall"] == round(2 / 3, 3)
    assert history_eval.by_tag(r) == {"code": [2, 1, 1], "vague": [1, 0, 0], "x": [1, 1, 0]}


def test_modes_differ_on_an_identifier(tmp_path):
    cfg, doc, line = _setup(tmp_path)
    q = [{"id": 1, "q": "broffice", "tags": ["identifier-tool"], "gold": [{"source": "claude-ai", "doc_id": doc, "line": None}]}]
    for mode in history_eval.MODES:
        assert history_eval.score(cfg, q, mode, emb=Fake())["hit"] == 1
    assert history_index.search(cfg, "broffice", mode="keyword", emb=Fake(fail=True))[1] == ""  # no model, no note


def test_write_sheet_shows_gold_text_title_date_scrubbed_and_cut(tmp_path):
    import json
    cfg, doc, line = _setup(tmp_path)
    qdir = cfg["data_dir"] / "eval"
    qdir.mkdir()
    secret = "ghp_" + "a1B2c3D4e5" * 4  # built at runtime; must not reach the sheet
    conn = history_index.open_db(cfg["data_dir"])
    try:
        conn.execute("UPDATE chunk SET text=? WHERE doc_id=? AND line=?", ("pipe | here " + secret + " " + "x" * 400, doc, line))
        conn.commit()
    finally:
        conn.close()
    qs = [{"id": 1, "q": "login | code", "tags": ["code"], "gold": [{"source": "claude-ai", "doc_id": doc, "line": line},
                                                                 {"source": "claude-ai", "doc_id": doc, "line": None}]}]
    (qdir / "history_questions.json").write_text(json.dumps(qs), encoding="utf-8")
    text = history_eval.write_sheet(cfg).read_text("utf-8")
    row = [ln for ln in text.splitlines() if ln.startswith("| 1 |")][0]
    assert "Broffice login" in row and "2026-03-01" in row and "whole chat" in row
    assert secret not in text and "pipe ¦ here" in text
    assert len(max(row.split(" <br> "), key=len)) < 400 and row.endswith("| |")


def test_a_chunk_that_contains_a_queued_question_is_ignored(monkeypatch):
    from mozuk import history_eval

    hits = [{"doc_id": "leak", "line": 1, "text": "I asked:  What was the LAST change?  today"},
            {"doc_id": "gold", "line": 5, "text": "the last change was the banner"}]
    monkeypatch.setattr(history_eval.history_index, "lookup", lambda *a, **k: hits)
    qs = [{"id": 1, "q": "something else", "gold": [{"doc_id": "leak", "line": 1}, {"doc_id": "gold", "line": 5}]}]
    r = history_eval.score({}, qs, queued=["what was the last change?"])
    assert r["rows"][0][2] == 1 and r["hit"] == 1  # the leaked chunk is gone, so the gold chunk ranks first
    only_leak = [{"id": 2, "q": "x", "gold": [{"doc_id": "leak", "line": 1}]}]
    assert history_eval.score({}, only_leak, queued=["what was the last change?"])["hit"] == 0


def test_an_excluded_chat_never_counts_in_held_out_scoring(monkeypatch, tmp_path):
    import json

    from mozuk import heldout
    hits = [{"doc_id": "report-chat", "line": 1, "text": "the gold sheet, pasted"}, {"doc_id": "gold", "line": 5, "text": "the answer"}]
    monkeypatch.setattr(history_index, "lookup", lambda *a, **kw: hits)
    qs = [{"id": 1, "q": "x", "gold": [{"doc_id": "gold", "line": 5}]}]
    assert history_eval.score({}, qs)["mrr"] == 0.5
    assert heldout.excluded(tmp_path) == set()
    (tmp_path / "eval").mkdir()
    (tmp_path / "eval" / "heldout_exclude.json").write_text(json.dumps(["report-chat"]))
    assert history_eval.score({}, qs, skip_docs=heldout.excluded(tmp_path))["mrr"] == 1.0


def test_a_question_skips_its_own_asking_chat_only(monkeypatch):
    hits = [{"doc_id": "ask", "line": 1, "text": "the question, as typed"}, {"doc_id": "gold", "line": 5, "text": "answer"}]
    monkeypatch.setattr(history_index, "lookup", lambda *a, **kw: hits)
    qs = [{"id": 1, "q": "x", "gold": [{"doc_id": "gold", "line": 5}], "skip": ["ask"]},
          {"id": 2, "q": "y", "gold": [{"doc_id": "ask", "line": 1}]}]  # another question's asking chat is its gold
    assert [r[2] for r in history_eval.score({}, qs)["rows"]] == [1, 1]


def test_answer_recall_asks_the_judge_only_for_questions_with_an_answer(monkeypatch):
    hits = [{"doc_id": "a", "line": 1, "text": "we picked Oracle Cloud Always Free"}, {"doc_id": "b", "line": 2, "text": "other"}]
    monkeypatch.setattr(history_index, "lookup", lambda *a, **kw: hits)
    qs = [{"id": "H1", "q": "x", "tags": ["by:doan"], "gold": [{"doc_id": "z", "line": 1}], "answer": "Oracle Cloud Always Free"},
          {"id": "H2", "q": "y", "tags": ["by:claude"], "gold": [], "answer": ""}]
    r = history_eval.score({}, qs)
    prompts = []

    def judge(p):
        prompts.append(p)
        return "Yes" if "Oracle" in p.split("[1]")[1] else "no"
    flags = history_eval.answered(r, qs, judge)
    assert flags == [1, 0] and len(prompts) == 2  # judged twice; no call for the question with no expected answer
    assert r["hit"] == 0  # the doc is not gold, the answer is still there: the two metrics differ
    assert history_eval.answer_by_tag(r, flags) == {"by:claude": [1, 0], "by:doan": [1, 1]}


def test_vote_judges_twice_and_breaks_a_tie_with_a_third_call():
    replies = iter(["yes", "Yes.", "no", "yes", "no", "no", "no"])
    calls = []

    def judge(p):
        calls.append(p)
        return next(replies)
    assert history_eval.vote(judge, "p") == (1, 2)  # agree: two calls
    assert history_eval.vote(judge, "p") == (0, 3)  # no, yes, then no breaks the tie
    assert history_eval.vote(judge, "p") == (0, 2)
    assert len(calls) == 7 and history_eval.yes(" YES ") == 1 and history_eval.yes("") == 0
