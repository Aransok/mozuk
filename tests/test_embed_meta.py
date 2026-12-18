"""R3 of specs/safety-0.1.x.md: the index records its embedding model and size, and refuses to mix."""
import numpy as np

from mozuk import history_index
from test_history_index import CONVS, Fake, _cfg, _data  # same folder: the helpers are not copied


class Named(Fake):
    def __init__(self, name, dim):
        super().__init__()
        self.name, self.dim = name, dim

    def _vec(self, t):
        v = np.zeros(self.dim, dtype=np.float32)
        v[hash(t) % self.dim] = 1.0
        return v


def _lose_one_vector(data):
    """A chunk without a vector is what a sync would embed next (new text, or low RAM last time)."""
    conn = history_index.open_db(data)
    with conn:
        conn.execute("DELETE FROM vec WHERE id=(SELECT id FROM vec LIMIT 1)")
    conn.close()


def _meta(data):
    conn = history_index.open_db(data)
    try:
        return dict(conn.execute("SELECT k, v FROM meta").fetchall())
    finally:
        conn.close()


def test_first_vectors_record_model_and_size(tmp_path):
    data = _data(tmp_path, CONVS)
    r = history_index.sync(_cfg(data), embedder=Named("bge-m3", 32))
    assert r["embedded"] > 0
    assert _meta(data) == {"embed_model": "bge-m3", "embed_dim": "32"}


def test_another_model_is_refused_with_one_line_and_keyword_search_still_works(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Named("bge-m3", 32))
    _lose_one_vector(data)
    r = history_index.sync(cfg, embedder=Named("other-model", 16))
    assert "bge-m3" in r["reason"] and "other-model" in r["reason"] and "--rebuild-vectors" in r["reason"]
    assert "\n" not in r["reason"]
    assert _meta(data)["embed_model"] == "bge-m3"  # nothing was mixed in
    hits, note = history_index.search(cfg, "broffice login", k=3, include_old=True, emb=Named("other-model", 16))
    assert "bge-m3" in note and "other-model" in note and "Keyword results only" in note
    assert hits  # the keyword side still answers


def test_same_name_other_size_is_also_refused(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Named("bge-m3", 32))
    _lose_one_vector(data)
    assert "16" in history_index.sync(cfg, embedder=Named("bge-m3", 16))["reason"]


def test_old_index_without_meta_is_adopted_as_bge_m3_with_its_stored_size(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Named("bge-m3", 32))
    conn = history_index.open_db(data)
    with conn:
        conn.execute("DELETE FROM meta")  # what an index built before this change looks like
    conn.close()
    assert _meta(data) == {"embed_model": "bge-m3", "embed_dim": "32"}  # first open adopts it, nothing re-embedded
    assert history_index.sync(cfg, embedder=Named("bge-m3", 32))["embedded"] == 0


def test_rebuild_vectors_accepts_the_new_model(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Named("bge-m3", 32))
    history_index.rebuild_vectors(cfg)
    r = history_index.sync(cfg, embedder=Named("other-model", 16))
    assert r["reason"] == "" and r["embedded"] > 0
    assert _meta(data) == {"embed_model": "other-model", "embed_dim": "16"}
