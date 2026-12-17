"""Phase 3 T3: index and hybrid search (P2, P4, P12). Fake embedder: no Ollama needed."""
import hashlib
import json

import numpy as np
import pytest
import zstandard
from mozuk import history, history_index
from mozuk.forge.playbook import rrf


class Fake:
    """Hashed bag-of-words vectors, so overlap means similarity. Counts embedded texts."""
    dim = 64

    def __init__(self, fail=False):
        self.embedded, self.fail = 0, fail

    def _vec(self, t):
        v = np.zeros(self.dim, dtype=np.float32)
        for w in t.lower().split():
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.dim] += 1
        return v

    def embed_docs(self, texts):
        if self.fail:
            raise OSError("ollama down")
        self.embedded += len(texts)
        return np.stack([self._vec(t) for t in texts])

    def embed_query(self, text):
        if self.fail:
            raise OSError("ollama down")
        return self._vec(text)


def _data(tmp_path, convs):
    data = tmp_path / "data"
    lines = []
    for title, msgs in convs:
        conv = {"uuid": f"c-{title}", "name": title}
        for i, (sender, text) in enumerate(msgs):
            lines.append(json.dumps({"type": "message", "conversation": conv,
                                     "message": {"uuid": f"m{i}", "sender": sender, "text": text,
                                                 "content": [{"type": "text", "text": text}],
                                                 "created_at": "2026-03-01T10:00:00Z"}}))
    p = data / "archive" / history.CLAUDE_AI_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(zstandard.ZstdCompressor().compress(("\n".join(lines) + "\n").encode()))
    return data


CONVS = [("QR sticker idea", [("human", "idea for a QR sticker on the bike tire"),
                              ("assistant", "Put the QR code on the inside of the tire rim")]),
         ("Ember camera", [("human", "the camera in ember follows the player"),
                           ("assistant", "Lower the camera lerp factor to 0.1")]),
         ("Broffice login", [("human", "where is the login code in broffice"),
                             ("assistant", "auth lives in the login module of broffice")])]


def _cfg(data):
    return {"data_dir": data, "history": {"sources": {"code": False}, "exclude_titles": []}}


def _ids(data):
    conn = history_index.open_db(data)
    try:
        return [r[0] for r in conn.execute("SELECT id FROM chunk ORDER BY id")]
    finally:
        conn.close()


def test_sync_idempotent_and_rebuild_equal(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    f = Fake()
    first = history_index.sync(cfg, embedder=f)
    assert first["added"] == 6 and f.embedded == 6
    f2 = Fake()
    assert history_index.sync(cfg, embedder=f2)["added"] == 0 and f2.embedded == 0  # P2
    ids1 = _ids(data)
    history_index.index_file(data).unlink()
    history_index.sync(cfg, embedder=Fake())
    assert _ids(data) == ids1 and len(ids1) == 6  # rebuild gives the same ids


def test_removed_chat_leaves_index(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    cfg["history"]["exclude_titles"] = ["*ember*"]  # excluded later: its chunks must go
    r = history_index.sync(cfg, embedder=Fake())
    assert r["removed"] == 2
    hits, _ = history_index.search(cfg, "camera lerp", emb=Fake())
    assert all(h["project"] != "Ember camera" for h in hits)


def test_search_finds_keyword_and_vector_hits(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    hits, note = history_index.search(cfg, "login code broffice", k=3, emb=Fake())
    assert note == "" and hits[0]["project"] == "Broffice login"
    assert len(hits) <= 3


def test_filters(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    hits, _ = history_index.search(cfg, "camera", emb=Fake(), project="ember")
    assert hits and {h["project"] for h in hits} == {"Ember camera"}
    hits, _ = history_index.search(cfg, "camera", emb=Fake(), since="2030-01-01")
    assert hits == []
    hits, _ = history_index.search(cfg, "camera", emb=Fake(), source="code")
    assert hits == []


def test_dead_embedder_gives_keyword_results_and_says_so(tmp_path):  # P12
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    hits, note = history_index.search(cfg, "QR sticker", emb=Fake(fail=True))
    assert hits and hits[0]["project"] == "QR sticker idea"
    assert "keyword results only" in note


def test_rrf_matches_brute_force_oracle(tmp_path):
    """Full ranked lists (no cut-off) fused by hand equal search()'s top k: checks fusion and truncation."""
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    q = "camera login tire"
    hits, _ = history_index.search(cfg, q, k=6, emb=Fake())
    conn = history_index.open_db(data)
    try:
        kw = history_index._keyword_ids(conn, q, {r[0] for r in conn.execute("SELECT id FROM chunk")})
        ids, m = history_index._matrix(conn)
        qv = Fake().embed_query(q)
        sims = m @ (qv / np.linalg.norm(qv))
        vec = [ids[i] for i in sorted(range(len(ids)), key=lambda i: (-sims[i], ids[i]))]
    finally:
        conn.close()
    def fuse(w):
        scores = {}
        for i, c in enumerate(kw[:history_index.TOP], 1):
            scores[c] = scores.get(c, 0) + rrf(i, None, w_fts=w)
        for i, c in enumerate(vec[:history_index.TOP], 1):
            scores[c] = scores.get(c, 0) + rrf(None, i)
        return scores

    scores = fuse(history_index.KW_WEIGHT_SHORT)  # 3 keyword terms: a short query, the keyword side counts more
    want = sorted(scores, key=lambda c: (-scores[c], c))[:6]
    assert [h["id"] for h in hits] == want
    assert [h["score"] for h in hits] == [round(scores[c], 6) for c in want]
    plain = fuse(1.0)  # the decision pool turns the boost off
    off, _ = history_index.search(cfg, q, k=6, emb=Fake(), short_boost=False)
    assert [h["score"] for h in off] == sorted((round(v, 6) for v in plain.values()), reverse=True)[:6]
    assert rrf(1, 1) == pytest.approx(2 / 61)


ORIG = ("The nightly backup of the shop server runs at two in the morning with restic, keeps seven daily and four weekly "
        "snapshots, and a verify job reads a random tenth of the data every Sunday so a broken snapshot is found early "
        "before anyone needs the restore")
COPY = f'<pasted_content id="a1">{ORIG}</pasted_content> is that still true?'
FRESH = ("We moved the shop server backups to restic at 02:00; snapshots are kept for a week and a month, and each "
         "Sunday a sample of the repository is checked to catch damage early")
QB = "shop server nightly backup restic snapshots verify"


def test_a_quote_collapses_into_its_original_but_a_restatement_does_not(tmp_path):
    data = _data(tmp_path, [("Backups", [("human", "set up the backup"), ("assistant", ORIG)]),
                            ("Pasted", [("human", COPY)]), ("Later", [("assistant", FRESH)])])
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    conn = history_index.open_db(data)
    ids = {r["text"]: r["id"] for r in conn.execute("SELECT id, text FROM chunk")}
    links = dict(conn.execute("SELECT id, original FROM quote").fetchall())
    conn.close()
    orig, copy, fresh = ids[ORIG], ids[COPY], ids[FRESH]
    assert links == {copy: orig}  # the paste links to the original; the restatement in fresh words links to nothing

    raw, _ = history_index.search(cfg, QB, k=6, emb=Fake(), include_old=True, collapse=False)
    assert {orig, copy, fresh} <= {h["id"] for h in raw}
    hits, _ = history_index.search(cfg, QB, k=6, emb=Fake(), include_old=True)
    got = [h["id"] for h in hits]
    assert orig in got and fresh in got and copy not in got
    before = {h["id"]: h["score"] for h in raw}
    assert {h["id"]: h["score"] for h in hits}[orig] == max(before[orig], before[copy])  # the group's best rank


def test_a_copy_stays_when_its_original_is_filtered_out(tmp_path):
    data = _data(tmp_path, [("Backups", [("human", "set up the backup"), ("assistant", ORIG)]),
                            ("Pasted", [("human", COPY)])])
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    hits, _ = history_index.search(cfg, QB, k=6, emb=Fake(), include_old=True, source="claude-ai",
                                   project="Pasted")  # only the paste is visible
    assert [h["text"] for h in hits] == [COPY]


def test_sync_drops_a_link_when_the_original_leaves(tmp_path):
    data = _data(tmp_path, [("Backups", [("assistant", ORIG)]), ("Pasted", [("human", COPY)])])
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    cfg["history"]["exclude_titles"] = ["Backups"]
    history_index.sync(cfg, embedder=Fake())
    conn = history_index.open_db(data)
    assert conn.execute("SELECT COUNT(*) FROM quote").fetchone()[0] == 0  # the paste is now the only copy
    conn.close()


BG = [("Хостинг за брошура", [("human", "Какъв хостинг да вземем за брошурата на сервиза"),
                              ("assistant", "Избрахме суперхостинг, защото планът е евтин и сайтът е малък")]),
      ("Рутер", [("human", "колко адреса има рутерът вкъщи"), ("assistant", "Рутерът раздава двеста адреса")]),
      *CONVS]


def test_latin_letter_bulgarian_finds_the_cyrillic_chat(tmp_path):
    data = _data(tmp_path, BG)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    conn = history_index.open_db(data)
    try:
        kq = history_index.latin_bg(conn, data, "kakav hosting izbrahme li za brosurata")
        assert {"какъв", "хостинг", "избрахме"} <= set(kq.split())
        assert "брошурата" in kq.split() or "брошура" in kq.split()  # the article form or its stem, whichever is indexed
        for english in ("where is the login code in broffice", "camera lerp factor", "docker compose restart"):
            assert history_index.latin_bg(conn, data, english) == english  # English stays as typed
        assert history_index.latin_bg(conn, data, "какъв хостинг избрахме") == "какъв хостинг избрахме"
    finally:
        conn.close()
    hits, _ = history_index.search(cfg, "kakav hosting izbrahme li za brosurata", k=3, mode="keyword", include_old=True)
    assert hits and all(h["project"] == "Хостинг за брошура" for h in hits[:2])


def test_the_chat_title_counts_towards_the_keyword_terms(tmp_path):
    data = _data(tmp_path, [("Winter tyre storage", [("human", "where do we keep them over the summer"),
                                                      ("assistant", "On the top shelf of the garage, labelled by car")]),
                            *CONVS])
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    hits, _ = history_index.search(cfg, "winter tyre storage shelf", k=2, mode="keyword", include_old=True)
    assert hits and hits[0]["text"].startswith("On the top shelf")  # one word in the text, three in the title


def test_bulgarian_word_forms_match_by_stem(tmp_path):
    assert history_index._stem("брошурата") == ("брошур", True) and history_index._stem("брошури") == ("брошур", True)
    assert history_index._stem("hosting") == ("hosting", False) and history_index._stem("цена") == ("цена", False)
    data = _data(tmp_path, BG)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    hits, _ = history_index.search(cfg, "брошури", k=2, mode="keyword", include_old=True)  # the chat says "брошурата"
    assert hits and hits[0]["project"] == "Хостинг за брошура"


def _dated(tmp_path, convs):
    """Like _data, with a date per chat: [(title, date, [(sender, text)])]."""
    data = tmp_path / "data"
    lines = [json.dumps({"type": "message", "conversation": {"uuid": f"c-{title}", "name": title},
                         "message": {"uuid": f"m{i}", "sender": sender, "text": text,
                                     "content": [{"type": "text", "text": text}], "created_at": f"{day}T10:00:00Z"}})
             for title, day, msgs in convs for i, (sender, text) in enumerate(msgs)]
    p = data / "archive" / history.CLAUDE_AI_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(zstandard.ZstdCompressor().compress(("\n".join(lines) + "\n").encode()))
    return data


def test_a_last_or_latest_question_puts_the_newest_candidate_first(tmp_path):
    data = _dated(tmp_path, [("Shop colours one", "2026-03-01", [("human", "change the shop header colour to green header colour")]),
                             ("Shop colours two", "2026-06-01", [("human", "change the shop header to blue")]),
                             *[(f"Garden {i}", "2026-07-01", [("human", f"water the tomatoes in row {i} in the evening")])
                               for i in range(30)]])  # enough other chats that the shop words are rare
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    plain, _ = history_index.search(cfg, "shop header colour change", k=2, mode="keyword", include_old=True)
    assert plain[0]["ts"].startswith("2026-03")  # the older chat holds more of the words
    for q in ("last shop header colour change", "последната shop header colour change"):
        newest, _ = history_index.search(cfg, q, k=2, mode="keyword", include_old=True)
        assert newest[0]["ts"].startswith("2026-06"), q
        assert {h["ts"][:7] for h in newest} == {"2026-03", "2026-06"}  # only good candidates are reordered


def test_within_session_rerank_needs_a_clear_margin(tmp_path):
    data = _data(tmp_path, [("Courier", [("human", "the courier label printer is broken"),
                                         ("assistant", "We picked the pigeon courier api for the label export"),
                                         ("human", "ok and the courier price")])])
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    conn = history_index.open_db(data)
    try:
        ids = {r["text"][:6]: r["id"] for r in conn.execute("SELECT id, text FROM chunk")}
        allowed = set(ids.values())
        terms = ["pigeon", "courier", "api", "export"]
        assert history_index._best_line(conn, ids["ok and"], terms, {}, allowed) == ids["We pic"]  # 4 terms against 1
        assert history_index._best_line(conn, ids["the co"], ["courier", "label", "pigeon"], {}, allowed) == ids["the co"]  # 3 against 2
        assert history_index._best_line(conn, ids["ok and"], terms, {}, allowed - {ids["We pic"]}) == ids["ok and"]
        # one search counts each session once: the cache gives the same answer and holds the session's counts
        cache = {}
        for cid in ids.values():
            assert history_index._best_line(conn, cid, terms, {}, allowed, cache) == history_index._best_line(conn, cid, terms, {}, allowed)
        assert len(cache) == 1 and set(next(iter(cache.values()))) == allowed
    finally:
        conn.close()


# --- keyword-only indexing when embedding is not possible, and the backfill ---

def _vec_count(data):
    conn = history_index.open_db(data)
    try:
        return conn.execute("SELECT COUNT(*) FROM vec").fetchone()[0], history_index.needs_embedding(conn)
    finally:
        conn.close()


def test_ollama_down_indexes_by_keyword_and_marks_the_chunks(tmp_path, capsys):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    r = history_index.sync(cfg, embedder=Fake(fail=True))
    assert r["added"] == 6 and r["embedded"] == 0 and r["needs_embedding"] == 6 and r["reason"] == "Ollama unavailable"
    assert _vec_count(data) == (0, 6)
    assert "6 chunks are searchable by keyword only" in capsys.readouterr().err
    hits, note = history_index.search(cfg, "broffice login", k=3, emb=Fake(fail=True))
    assert any("login module" in h["text"] for h in hits) and "keyword results only" in note


def test_low_ram_indexes_by_keyword_and_never_calls_the_model(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    f = Fake()
    r = history_index.sync(cfg, embedder=f, min_free=3.8 * 1024 ** 3, free=lambda: 1 * 1024 ** 3)
    assert f.embedded == 0 and r["reason"] == "low RAM" and r["needs_embedding"] == 6 and r["embedded"] == 0
    assert history_index.search(cfg, "camera lerp", k=3, emb=Fake(fail=True))[0]


def test_backfill_embeds_the_marked_chunks_then_changes_nothing(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake(fail=True))
    f = Fake()
    r = history_index.sync(cfg, embedder=f, min_free=3.8 * 1024 ** 3, free=lambda: 8 * 1024 ** 3)
    assert r["added"] == 0 and r["embedded"] == 6 and r["needs_embedding"] == 0 and r["reason"] == "" and f.embedded == 6
    assert _vec_count(data) == (6, 0)
    f2 = Fake()
    r2 = history_index.sync(cfg, embedder=f2)
    assert r2["embedded"] == 0 and f2.embedded == 0 and _vec_count(data) == (6, 0)  # second backfill: nothing to do


def test_new_chunks_are_added_keyword_only_and_old_vectors_stay(tmp_path):
    data = _data(tmp_path, CONVS[:2])
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    assert _vec_count(data) == (4, 0)
    _data(tmp_path, CONVS)  # the archive now holds a third chat
    r = history_index.sync(cfg, embedder=Fake(fail=True))
    assert r["added"] == 2 and r["needs_embedding"] == 2 and _vec_count(data) == (4, 2)


# --- a tiny archive (one session, about six chunks) must return hits, by keyword and with vectors ---

TINY = [("Invoice export", [("human", "the pelican invoice export breaks on leap years, fix the date parser"),
                            ("assistant", "Fixed: parse_due now uses date.fromisoformat, and the pelican invoice export passes the Feb 29 test."),
                            ("human", "also the pelican invoice export should keep the old date format for tenants on v1"),
                            ("assistant", "Done: tenants on v1 keep the old date format, the new parser is used for the rest."),
                            ("human", "run the invoice export tests again before we merge"),
                            ("assistant", "All invoice export tests pass, including the leap year case.")])]


@pytest.mark.parametrize("fail", [True, False])
def test_one_session_of_six_chunks_returns_hits(tmp_path, fail):
    data = _data(tmp_path, TINY)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake(fail=fail))
    for q in ("pelican invoice leap year date parser", "what did we fix about the pelican invoice export on leap years"):
        hits, _ = history_index.search(cfg, q, k=4, emb=Fake(fail=fail), include_old=True)
        assert hits, f"no hits for {q!r} (embeddings {'off' if fail else 'on'})"
        assert any("pelican" in h["text"] for h in hits)
