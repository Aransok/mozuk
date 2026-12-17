import json
import sqlite3

import numpy as np
import pytest

from mozuk.forge import bakeoff as B

BG = "Този тест трябва да мине без грешки номер"


def _brain(tmp_path, n_bg=40, n_en=40, n_other=320, name="sessions.brain"):
    p = tmp_path / name
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE request(id INTEGER PRIMARY KEY, session_id TEXT, text TEXT)")
    rows = [(f"b{i}", f"{BG} {i}") for i in range(n_bg)]
    rows += [(f"e{i}", f"please fix the failing test in module number {i} and explain it") for i in range(n_en)]
    rows += [(f"d{i}", f"another ordinary request about topic number {i} for the distractor pool") for i in range(n_other)]
    con.executemany("INSERT INTO request(session_id, text) VALUES(?,?)", rows)
    con.commit()
    con.close()
    return p


def test_lang_and_usable():
    assert B.lang_of(BG) == "bg"
    assert B.lang_of("please fix the failing test now") == "en"
    assert B.lang_of(BG[:10] + " mostly english words here that dominate the text") is None  # below the share
    assert B.lang_of(BG[:10] + " english") == "bg"  # code-switched Bulgarian counts
    assert B.lang_of("12345 !!!") is None
    assert B.usable("please fix the failing test in the parser module now")
    assert not B.usable("short one")
    assert not B.usable("<pasted_content> some long enough wrapped text that should be skipped here")
    assert not B.usable("see https://example.com/page for the long enough text with many words in it")


def test_build_eval_set_counts_determinism_and_disjoint(tmp_path):
    p = _brain(tmp_path)
    es = B.build_eval_set(p)
    langs = [it["lang"] for it in es["items"]]
    assert langs.count("bg") == 30 and langs.count("en") == 30
    assert len(es["distractors"]) == 300
    en_sessions = [it["session_id"] for it in es["items"] if it["lang"] == "en"]
    assert len(set(en_sessions)) == 30  # English: one per session
    texts = {it["text"] for it in es["items"]}
    assert not texts & set(es["distractors"]) and len(set(es["distractors"])) == 300
    assert B.build_eval_set(p) == es
    assert B.build_eval_set(p, seed=8) != es


def test_build_eval_set_fails_loudly_when_short(tmp_path):
    with pytest.raises(ValueError, match="missing"):
        B.build_eval_set(_brain(tmp_path, n_bg=10))
    with pytest.raises(ValueError, match="distractors"):
        B.build_eval_set(_brain(tmp_path, n_other=5, name="b2.brain"))


def _chat(prompt):
    head, body = prompt.split("\n\n", 1)
    if prompt.startswith("Rewrite"):
        out = (BG + " x") if "Bulgarian" in head else "PARA " + body
    else:
        out = BG if "into Bulgarian" in prompt else "TRANS " + body
    return f"<think>x</think>  \"{out}\" "


def test_generate_variants_cleans_and_checks_language():
    es = {"items": [{"id": 0, "lang": "bg", "text": "aaa"}, {"id": 1, "lang": "en", "text": "bbb"}]}
    B.generate_variants(es, chat=_chat)
    a, b = es["items"]
    assert a["paraphrase"] == BG + " x" and a["translation"] == "TRANS aaa"
    assert b["paraphrase"] == "PARA bbb" and b["translation"] == BG


def test_unusable_variants_are_retried_stricter_then_item_fails_or_is_dropped():
    calls = []

    def echo_then_ok(prompt):
        calls.append(prompt)
        return "aaa" if len(calls) == 1 else "different"
    es = {"items": [{"id": 0, "lang": "en", "text": "aaa", "translation": BG}]}
    B.generate_variants(es, chat=echo_then_ok)
    assert es["items"][0]["paraphrase"] == "different" and len(calls) == 2
    assert "entirely in English" in calls[1] and "entirely" not in calls[0]
    wrong_lang = {"items": [{"id": 3, "lang": "bg", "text": BG, "paraphrase": BG + " x"}]}
    with pytest.raises(RuntimeError, match="no usable translation for item 3"):
        B.generate_variants(wrong_lang, chat=lambda p: BG + " still cyrillic")  # translation into English kept Cyrillic
    two = {"items": [{"id": 4, "lang": "bg", "text": BG, "paraphrase": BG + " x"},
                     {"id": 5, "lang": "en", "text": "bbb", "paraphrase": "p", "translation": BG}]}
    B.generate_variants(two, chat=lambda p: BG + " still cyrillic", skip_failed=True)
    assert [i["id"] for i in two["items"]] == [5] and two["dropped"] == [4]


def test_recall_at_1():
    docs = np.eye(4, dtype=np.float32)
    q = np.array([[1, 0.1, 0, 0], [0, 1, 0, 0.2], [0.1, 0, 0, 1], [0, 0, 1, 0]], dtype=np.float32)
    assert B.recall_at_1(docs, q, [0, 1, 3, 3]) == 0.75
    assert B.recall_at_1(docs, np.zeros((0, 4)), []) == 0.0


def _row(model, mode, bg, cross, ms):
    return {"model": model, "mode": mode, "bg_mono": bg, "cross": cross, "ms_per_text": ms}


def test_select_winner_rule_size_and_speed():
    rows = [_row("embeddinggemma-2:270m", "off", 0.80, 0.9, 5), _row("embeddinggemma-2:270m", "retrieval", 0.90, 0.8, 6),
            _row("embeddinggemma-2:440m", "off", 0.95, 0.95, 9), _row("bge-m3", "off", 0.99, 0.99, 12)]
    assert B.select_winner(rows)["model"] == "embeddinggemma-2:270m"  # smallest that passes on its best mode
    assert B.select_winner(rows)["mode"] == "retrieval"
    assert B.select_winner([_row("embeddinggemma-2:270m", "off", 0.84, 0.9, 5), _row("bge-m3", "off", 0.9, 0.69, 5)]) is None
    tie = [_row("a", "off", 0.9, 0.9, 9), _row("b", "off", 0.9, 0.9, 3)]
    assert B.select_winner(tie, sizes={"a": 100, "b": 100})["model"] == "b"
    assert B.select_winner(tie, sizes={"a": 50, "b": 100})["model"] == "a"


class _Fake:
    def __init__(self):
        self.query_prefix = self.doc_prefix = ""

    def _v(self, t):
        v = np.zeros(64, dtype=np.float32)
        for w in t.lower().split():
            v[sum(map(ord, w)) % 64] += 1
        return v

    def embed_docs(self, texts):
        return np.stack([self._v(t) for t in texts])

    def embed_query(self, t):
        return self._v(t)


def test_run_candidate_with_fake_embedder():
    items = [{"id": i, "lang": "bg" if i < 2 else "en", "text": f"alpha{i} beta{i} gamma{i}",
              "paraphrase": f"alpha{i} beta{i} gamma{i}", "translation": f"alpha{i} beta{i} gamma{i}"} for i in range(4)]
    es = {"items": items, "distractors": [f"zzz{i} qqq{i}" for i in range(10)]}
    r = B.run_candidate(es, "fake", "off", embedder=_Fake())
    assert r["bg_mono"] == r["en_mono"] == r["cross"] == 1.0 and r["dim"] == 64
    assert set(r) >= {"model", "mode", "ms_per_text", "cross_bg_to_en", "cross_en_to_bg"}
    json.dumps(r)


def test_bulgarian_uses_what_exists_down_to_the_minimum(tmp_path):
    es = B.build_eval_set(_brain(tmp_path, n_bg=25, name="b25.brain"))
    assert [it["lang"] for it in es["items"]].count("bg") == 25
    with pytest.raises(ValueError, match="bg"):
        B.build_eval_set(_brain(tmp_path, n_bg=19, name="b19.brain"))
    con = sqlite3.connect(tmp_path / "multi.brain")  # several Bulgarian requests from one session are allowed
    con.execute("CREATE TABLE request(id INTEGER PRIMARY KEY, session_id TEXT, text TEXT)")
    con.executemany("INSERT INTO request(session_id, text) VALUES(?,?)",
                    [("one", f"{BG} {i}") for i in range(25)]
                    + [(f"e{i}", f"please fix the failing test in module number {i} and explain it") for i in range(30)]
                    + [(f"d{i}", f"another ordinary request about topic number {i} for the distractor pool") for i in range(300)])
    con.commit()
    con.close()
    assert [it["lang"] for it in B.build_eval_set(tmp_path / "multi.brain")["items"]].count("bg") == 25
