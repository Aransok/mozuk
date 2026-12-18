"""Asset vault meaning search (specs/asset-vault.md V3, V6, V12): keyword + vector ranks fused with RRF, keyword
only when the embedder is down. Fake bag-of-words embedder with a small synonym table; no Ollama, never reads the
real Mozuk config."""
import hashlib
import time

import numpy as np
import pytest
from mozuk import assets

from test_assets import _part, _script, _seed

SYN = {"cask": "barrel", "oak": "wooden", "automobile": "car", "tyre": "tire", "coach": "bus"}


class Fake:
    """Hashed bag-of-words vectors after a synonym map, so a synonym means similarity. Counts calls."""
    name = "fake-bow"
    dim = 256

    def __init__(self, fail=False):
        self.docs, self.queries, self.fail = 0, 0, fail

    def _vec(self, t):
        v = np.zeros(self.dim, dtype=np.float32)
        for w in t.lower().split():
            w = SYN.get(w, w)
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.dim] += 1
        return v

    def embed_docs(self, texts):
        if self.fail:
            raise OSError("ollama down")
        self.docs += len(texts)
        return np.stack([self._vec(t) for t in texts])

    def embed_query(self, text):
        if self.fail:
            raise OSError("ollama down")
        self.queries += 1
        return self._vec(text)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    return {"data_dir": tmp_path / "data", "assets": {"enabled": True, "compress": False}}


def _ids(hits):
    return [m["id"] for m in hits]


def test_synonym_query_found_by_meaning_not_by_keyword(cfg, tmp_path):
    barrel, _ = _part(cfg, tmp_path, "wooden barrel", ["barrel", "wood"])
    _part(cfg, tmp_path, "traffic cone", ["cone", "orange"])
    assert assets.find(cfg, "oak cask", emb=Fake(fail=True)) == []  # keyword search misses
    assert _ids(assets.find(cfg, "oak cask", emb=Fake()))[:1] == [barrel]  # meaning finds it
    assert assets.find(cfg, "zzz nothing", emb=Fake()) == []  # under the similarity floor: no match


def test_vector_stored_at_add_and_backfilled_at_find(cfg, tmp_path):
    f = Fake()
    aid, _ = assets.add(cfg, _script(tmp_path, "a.py"), "wooden barrel", ["barrel"],
                        out=lambda *_: None, emb=f)
    assert f.docs == 1
    _part(cfg, tmp_path, "traffic cone", ["cone"])  # Ollama down in tests: stored without a vector
    g = Fake()
    assets.find(cfg, "cone", emb=g)
    assert g.docs == 1  # only the cone is backfilled
    assets.find(cfg, "cone", emb=g)
    assert g.docs == 1  # nothing left to embed
    assets.add(cfg, _script(tmp_path, "b.py"), from_id=aid, description="oak cask",
               out=lambda *_: None, emb=g)
    assert g.docs == 2  # a new version gets a new vector


def test_embedder_down_gives_keyword_only_results(cfg, tmp_path):
    _seed(cfg, tmp_path)
    for q in ("rubber wheel", "bus", "bus wheel", "glass door", "blue seat", "headlight", "zzz nothing"):
        assert _ids(assets.find(cfg, q, emb=Fake(fail=True))) == _ids(assets.find(cfg, q))


def test_fused_ranking_keeps_parts_and_assemblies_rule(cfg, tmp_path):
    ids = _seed(cfg, tmp_path)
    f = Fake()
    assert assets.find(cfg, "rubber wheel", emb=f)[0]["id"] == ids["wheel"]
    assert assets.find(cfg, "bus", emb=f)[0]["id"] == ids["bus"]
    assert assets.find(cfg, "bus wheel", emb=f)[0]["id"] == ids["bus"]  # V12: names a whole
    assert assets.find(cfg, "coach", emb=f)[0]["id"] == ids["bus"]  # synonym, keyword misses
    assert assets.find(cfg, "glass door", emb=f)[0]["id"] == ids["door"]


def test_no_model_call_when_the_vault_is_off(cfg, tmp_path, monkeypatch):
    _seed(cfg, tmp_path)
    cfg["assets"]["enabled"] = False

    def boom(*a, **kw):
        raise AssertionError("a model was called with the vault off")

    from mozuk.forge import embed
    monkeypatch.setattr(embed, "cached", boom)
    f = Fake()
    assert assets.find(cfg, "bus", emb=f) and f.queries == 0 and f.docs == 0


def test_find_fast_and_small_on_500_assets(cfg, tmp_path):
    """V6: under 300 ms p95 on 500 assets with the fake embedder; the answer stays under 4,096 B."""
    words = ["wheel", "door", "seat", "crate", "barrel", "lamp", "sign", "shelf", "cone", "bench", "roof", "pipe"]
    f = Fake()
    for i in range(500):
        tag = words[i % len(words)]
        aid, _ = assets.add(cfg, _script(tmp_path, f"s{i}.py", f"import bpy\n# {tag} {i}\n"),
                            f"{tag} model {i}", [tag, words[(i * 7) % len(words)]], description=f"a {tag} for scene {i}",
                            glb=None, out=lambda *_: None, emb=f)
    queries = ["wooden wheel", "oak cask", "blue seat", "street lamp", "glass door", "crate box", "orange cone",
               "metal pipe", "shop sign", "park bench"]
    assets.find(cfg, "warm up", emb=f)
    times = []
    for _ in range(3):
        for q in queries:
            t = time.perf_counter()
            hits = assets.find(cfg, q, emb=f)
            out = assets.format_find(cfg, q, hits)
            times.append(time.perf_counter() - t)
            assert len(out.encode()) < 4096
    times.sort()
    p95 = times[int(len(times) * 0.95) - 1]
    print(f"V6 find p95 {p95 * 1000:.1f} ms, max {times[-1] * 1000:.1f} ms on 500 assets")
    assert p95 < 0.3
