import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest

from mozuk.forge import embed
from mozuk.forge.embed import CachedEmbedder, EmbedError, OllamaEmbedder, get_embedder, register


class Fake:
    name, digest, dim = "fake-model", "d1", 3

    def __init__(self):
        self.calls = 0

    def embed_docs(self, texts):
        self.calls += 1
        return np.array([[len(t), 1, 2] for t in texts], dtype=np.float32)

    def embed_query(self, text):
        return self.embed_docs([text])[0]


def test_registry_fake_and_unknown():
    f = Fake()
    register("fake-model", lambda cfg: f)
    assert get_embedder({"embedder": "fake-model"}) is f
    with pytest.raises(EmbedError, match="unknown embedder 'nope'"):
        get_embedder({"embedder": "nope"})
    assert isinstance(get_embedder({}), OllamaEmbedder)  # default model


@pytest.fixture
def server():
    st = {"embed_calls": [], "fail_next": 0, "dim": 4, "digest": "sha-a", "models": ["m1:latest"], "tags_calls": 0}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            st["tags_calls"] += 1
            self._send(200, {"models": [{"name": n, "model": n, "digest": st["digest"]} for n in st["models"]]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if body["model"] not in st["models"] and body["model"] + ":latest" not in st["models"]:
                return self._send(404, {"error": "not found"})
            if st["fail_next"]:
                st["fail_next"] -= 1
                return self._send(500, {"error": "boom"})
            st["embed_calls"].append(body["input"])
            self._send(200, {"embeddings": [[float(len(t))] * st["dim"] for t in body["input"]]})

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    st["url"] = f"http://127.0.0.1:{srv.server_port}"
    yield st
    srv.shutdown()


def test_ollama_batches_and_retries(server, monkeypatch):
    monkeypatch.setattr(embed.time, "sleep", lambda s: None)
    e = OllamaEmbedder("m1", server["url"])
    server["fail_next"] = 1
    out = e.embed_docs([str(i) for i in range(70)])
    assert out.shape == (70, 4) and out.dtype == np.float32
    assert [len(c) for c in server["embed_calls"]] == [32, 32, 6]
    assert e.dim == 4 and e.digest == "sha-a"


def test_ollama_errors(server):
    with pytest.raises(EmbedError, match="ollama pull nomodel"):
        OllamaEmbedder("nomodel", server["url"]).embed_docs(["x"])
    with pytest.raises(EmbedError, match="ollama pull nomodel"):
        OllamaEmbedder("nomodel", server["url"]).digest
    with pytest.raises(EmbedError, match="ollama serve"):
        OllamaEmbedder("m1", "http://127.0.0.1:1", retries=0).embed_docs(["x"])
    e = OllamaEmbedder("m1", server["url"])
    e.embed_docs(["a"])
    server["dim"] = 7
    with pytest.raises(EmbedError, match="wrong dimension: got 7, expected 4"):
        e.embed_docs(["b"])


def test_cache_hit_and_new_digest(server, tmp_path):
    e = OllamaEmbedder("m1", server["url"])
    c = CachedEmbedder(e, tmp_path)
    texts = ["alpha", "beta", "alpha", "gamma"]
    a = c.embed_docs(texts)
    n = len(server["embed_calls"])
    assert sum(len(x) for x in server["embed_calls"]) == 3  # deduped
    b = c.embed_docs(texts)
    assert len(server["embed_calls"]) == n and np.array_equal(a, b)
    lock = json.loads((tmp_path / "forge" / "models.lock").read_text("utf-8"))
    assert lock["m1"] == {"digest": "sha-a", "dim": 4}
    # new digest: fresh embedder sees the changed digest, nothing reused
    server["digest"] = "sha-b"
    c2 = CachedEmbedder(OllamaEmbedder("m1", server["url"]), tmp_path)
    c2.embed_docs(texts)
    assert sum(len(x) for x in server["embed_calls"]) == 6
    assert json.loads((tmp_path / "forge" / "models.lock").read_text("utf-8"))["m1"]["digest"] == "sha-b"


def test_cache_with_fake_zero_calls(tmp_path):
    f = Fake()
    c = CachedEmbedder(f, tmp_path)
    c.embed_docs(["a", "bb"])
    c.embed_docs(["bb", "a"])
    assert f.calls == 1
    f.digest = "d2"
    c.embed_docs(["a"])
    assert f.calls == 2


def test_gemma_prefixes_are_the_model_card_strings(server):
    from mozuk.forge.embed import DEFAULT_URL
    assert "localhost" not in DEFAULT_URL  # localhost costs about 2 s per call on Windows
    server["models"].append("embeddinggemma:300m")
    e = OllamaEmbedder("embeddinggemma:300m", server["url"])
    e.embed_docs(["hello"])
    e.embed_query("hello")
    OllamaEmbedder("embeddinggemma:300m", server["url"], prefix="clustering").embed_docs(["hello"])
    OllamaEmbedder("embeddinggemma:300m", server["url"], prefix="off").embed_docs(["hello"])
    OllamaEmbedder("m1", server["url"]).embed_query("hello")  # other models: no prefix
    assert server["embed_calls"] == [["title: none | text: hello"], ["task: search result | query: hello"],
                                     ["task: clustering | query: hello"], ["hello"], ["hello"]]
    with pytest.raises(EmbedError, match="embed_prefix"):
        OllamaEmbedder("embeddinggemma:300m", server["url"], prefix="nope")


def test_cache_keeps_doc_and_query_vectors_apart(server, tmp_path):
    server["models"].append("embeddinggemma:300m")
    c = CachedEmbedder(OllamaEmbedder("embeddinggemma:300m", server["url"]), tmp_path)
    d = c.embed_docs(["hello"])[0]
    q = c.embed_query("hello")
    assert d[0] != q[0] and len(server["embed_calls"]) == 2
    c.embed_docs(["hello"])
    c.embed_query("hello")
    assert len(server["embed_calls"]) == 2  # both are cache hits now


def test_default_embedder_is_the_t5_choice():
    assert embed.DEFAULT_MODEL == "bge-m3"
    assert embed.get_embedder({}).name == "bge-m3"
    assert (embed.get_embedder({}).doc_prefix, embed.get_embedder({}).query_prefix) == ("", "")


def test_search_embedders_reuse_the_digest_indexing_never_does(server, tmp_path):
    from mozuk.forge import embed
    embed._DIGESTS.clear()
    q1 = OllamaEmbedder("m1", server["url"])
    q1.digest_ttl = embed.DIGEST_TTL
    assert q1.digest == "sha-a"
    q2 = OllamaEmbedder("m1", server["url"])
    q2.digest_ttl = embed.DIGEST_TTL
    server["digest"] = "sha-b"
    assert q2.digest == "sha-a"  # a search within the TTL reuses it: no round trip
    assert OllamaEmbedder("m1", server["url"]).digest == "sha-b"  # indexing (ttl 0) always asks
    embed._DIGESTS.clear()
