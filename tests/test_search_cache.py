"""Search speed (F5 budget): the vector matrix and the decision flags live on disk between processes, grow with new
rows and rebuild after a delete. Results must not change."""
import datetime
import json

import numpy as np
import pytest
from mozuk import history_index as hi


def _add(conn, i, text="plain words here", role="assistant", ts="2026-01-01T10:00:00Z", vec=True):
    cur = conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, lang, archive_path, line, part, text, "
                       "hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (f"c{i}", "code", f"d{i // 5}", "/w/p", ts, role, "en",
                                                                "a.zst", i, 0, text, f"h{i}"))
    conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)", (cur.lastrowid, text, "/w/p"))
    if vec:
        conn.execute("INSERT INTO vec(id, hash, v) VALUES(?,?,?)",
                     (f"c{i}", f"h{i}", np.random.default_rng(i).standard_normal(8).astype(np.float32).tobytes()))


@pytest.fixture
def data(tmp_path):
    d = tmp_path / "data"
    conn = hi.open_db(d)
    with conn:
        for i in range(20):
            _add(conn, i)
    conn.close()
    hi._CACHE.clear()
    return d


def test_matrix_matches_the_database_and_grows_by_appending(data):
    conn = hi.open_db(data)
    ids, m = hi._disk_matrix(conn, data)
    ref_ids, ref = hi._matrix(conn)
    assert ids == ref_ids and np.allclose(m, ref)
    mtime = (hi.cache_dir(data) / "vec.npy").stat().st_mtime_ns
    assert hi._disk_matrix(conn, data)[0] == ids  # unchanged: read back, not rebuilt
    assert (hi.cache_dir(data) / "vec.npy").stat().st_mtime_ns == mtime
    with conn:
        _add(conn, 20)
        _add(conn, 21)
    ids2, m2 = hi._disk_matrix(conn, data)
    ref_ids, ref = hi._matrix(conn)
    assert ids2 == ref_ids and np.allclose(m2, ref) and ids2[:20] == ids
    conn.close()


def test_delete_or_replace_rebuilds(data):
    conn = hi.open_db(data)
    hi._disk_matrix(conn, data)
    with conn:
        conn.execute("DELETE FROM vec WHERE id='c3'")
        conn.execute("INSERT OR REPLACE INTO vec(id, hash, v) VALUES('c5', 'x', ?)",
                     (np.ones(8, dtype=np.float32).tobytes(),))
    ids, m = hi._disk_matrix(conn, data)
    ref_ids, ref = hi._matrix(conn)
    assert sorted(ids) == sorted(ref_ids) and "c3" not in ids
    assert np.allclose(m[ids.index("c5")], ref[ref_ids.index("c5")])
    conn.close()


def test_broken_cache_files_are_rebuilt(data):
    conn = hi.open_db(data)
    hi._disk_matrix(conn, data)
    (hi.cache_dir(data) / "vec_ids.json").write_text("[1, 2")
    ids, _m = hi._disk_matrix(conn, data)
    assert ids == hi._matrix(conn)[0]
    (hi.cache_dir(data) / "vec.json").write_text(json.dumps({"n": 20, "max": 999}))  # lies about its rows
    assert hi._disk_matrix(conn, data)[0] == hi._matrix(conn)[0]
    conn.close()


def test_decision_flags_are_computed_once_per_chunk(data, monkeypatch):
    conn = hi.open_db(data)
    with conn:
        _add(conn, 30, "We decided to use Postgres for the cart.")
    calls = []
    real = hi._has_decision
    monkeypatch.setattr(hi, "_has_decision", lambda t: calls.append(t) or real(t))
    assert "c30" in hi._decision_chunk_ids(conn, data)
    n = len(calls)
    assert "c30" in hi._decision_chunk_ids(conn, data) and len(calls) == n  # nothing new: no regex run
    with conn:
        _add(conn, 31, "We decided to drop the old cache.")
    assert "c31" in hi._decision_chunk_ids(conn, data) and len(calls) == n + 1  # only the new row
    conn.close()


def test_decay_set_same_with_and_without_the_cache(data):
    conn = hi.open_db(data)
    with conn:
        _add(conn, 40, "We decided to keep sqlite.", ts="2025-01-01T00:00:00Z")
        _add(conn, 41, "old chatter", ts="2025-01-01T00:00:00Z")
        _add(conn, 42, "last reply", ts="2025-01-01T00:00:00Z")
    day = datetime.date(2026, 12, 15)
    assert hi._decayed(conn, day) == hi._decayed(conn, day, data)
    conn.close()


def test_search_results_unchanged_by_the_cache(data):
    class E:
        def embed_query(self, q):
            return np.random.default_rng(3).standard_normal(8).astype(np.float32)
    cfg = {"data_dir": data, "history": {"expand": "off"}}
    first = [h["id"] for h in hi.search(cfg, "plain words", k=6, emb=E(), include_old=True)[0]]
    hi._CACHE.clear()  # a new process: reads the disk cache
    second = [h["id"] for h in hi.search(cfg, "plain words", k=6, emb=E(), include_old=True)[0]]
    assert first == second and len(first) == 6
