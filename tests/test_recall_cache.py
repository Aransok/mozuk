"""specs/f5-auto-recall.md addendum A2/A3: a live append keeps the in-process caches, a sync drops them, and the MCP
server fills them at start and again after a sync."""
import numpy as np
from test_history_index import CONVS, Fake, _cfg, _data

from mozuk import history_index as hi
from mozuk import mcp_server


def _built(tmp_path):
    cfg = _cfg(_data(tmp_path, CONVS))
    hi.sync(cfg, embedder=Fake())
    hi._CACHE.clear()
    return cfg


def _live_append(cfg, i):
    conn = hi.open_db(cfg["data_dir"])
    with conn:
        cur = conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, lang, archive_path, line, part, text, hash)"
                           " VALUES(?,'code','live-doc','p','2026-12-18T10:00:00','user','en','live',?,0,'live words','h')",
                           (f"live{i}", i))
        conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)", (cur.lastrowid, "live words", "p"))
    conn.close()


def test_a_live_append_keeps_the_caches(tmp_path):
    cfg = _built(tmp_path)
    hi.warm_all(cfg)
    before = dict(hi._CACHE)
    assert before
    _live_append(cfg, 1)
    hi.warm_all(cfg)
    assert hi._CACHE.keys() == before.keys()  # same keys: nothing was rebuilt
    assert all(hi._CACHE[k] is before[k] for k in before)


def test_a_sync_or_a_new_vector_drops_them(tmp_path):
    cfg = _built(tmp_path)
    hi.warm_all(cfg)
    before = dict(hi._CACHE)
    conn = hi.open_db(cfg["data_dir"])
    with conn:
        conn.execute("DELETE FROM vec WHERE id=(SELECT id FROM vec LIMIT 1)")
    conn.close()
    hi.warm_all(cfg)
    assert any(hi._CACHE.get(k) is not before[k] for k in before if k in hi._CACHE) or not (hi._CACHE.keys() & before.keys())
    hi.sync(cfg, embedder=Fake())
    hi.warm_all(cfg)
    assert np.asarray(hi._CACHE[next(k for k in hi._CACHE if k[0] == "mat")][1]).shape[0] == hi._table_key(
        hi.open_db(cfg["data_dir"]), "vec")[0]


def test_warm_all_fills_vocab_and_quote_too(tmp_path):
    cfg = _built(tmp_path)
    hi.warm_all(cfg)
    kinds = {k[0] if isinstance(k[0], str) else k[0][0] for k in hi._CACHE}
    assert {"mat", "pos", "decay", "vocab", "quote"} <= kinds


def test_the_server_warms_at_start_and_again_after_a_sync(tmp_path, monkeypatch):
    cfg = _built(tmp_path)
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    calls = []
    real = hi.warm_all
    monkeypatch.setattr(hi, "warm_all", lambda c: calls.append(1) or real(c))

    def sleep(_):
        if len(calls) == 1:  # between rounds: a quiet minute, then a sync adds a vector
            _live_append(cfg, 9)  # a live append must not trigger a second warm
        elif len(calls) == 2:
            pass
    mcp_server._warm(rounds=2, sleep=sleep)
    assert len(calls) == 1  # round 2 saw the same generation
    conn = hi.open_db(cfg["data_dir"])
    with conn:
        conn.execute("DELETE FROM vec WHERE id=(SELECT id FROM vec LIMIT 1)")
    conn.close()
    mcp_server._warm(rounds=1, sleep=lambda _: None)
    assert len(calls) == 2


def test_the_server_survives_a_missing_index(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server, "load_config", lambda: {"data_dir": tmp_path / "none"})
    mcp_server._warm(rounds=2, sleep=lambda _: None)  # no raise
