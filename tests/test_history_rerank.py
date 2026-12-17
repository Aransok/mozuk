"""E1 reranker: optional, falls back to the fused order on any problem, keeps stance answers as they are."""
import io
import json

import pytest

from mozuk import history_rerank as rr


def hits(n):
    return [{"id": f"c{i}", "text": f"text {i}"} for i in range(n)]


def server(scores, seen=None):
    def fake(req, timeout=None):
        body = json.loads(req.data)
        if seen is not None:
            seen.append(body)
        return io.BytesIO(json.dumps({"results": [{"index": i, "relevance_score": s} for i, s in
                                                  enumerate(scores[:len(body["documents"])])]}).encode())
    return fake


ON = {"history": {"rerank_url": "http://127.0.0.1:1", "rerank_pool": 3}}


@pytest.fixture(autouse=True)
def fresh_health(monkeypatch):
    monkeypatch.setattr(rr, "_health", {})


def test_off_returns_hits_unchanged(monkeypatch):
    monkeypatch.setattr(rr.urllib.request, "urlopen", lambda *a, **k: 1 / 0)
    h = hits(5)
    assert rr.rerank({}, "how did we deploy", h) is h and not rr.on({})


def test_reorders_the_pool_and_keeps_the_tail(monkeypatch):
    seen = []
    monkeypatch.setattr(rr.urllib.request, "urlopen", server([0.1, 0.9, 0.5], seen))
    out = rr.rerank(ON, "how did we deploy", hits(5))
    assert [h["id"] for h in out] == ["c1", "c2", "c0", "c3", "c4"]
    assert [h.get("rerank") for h in out] == [0.9, 0.5, 0.1, None, None]  # the score rides along on the pool only
    assert seen[0]["documents"] == ["a", "b"]  # the one-time health check
    assert seen[-1]["documents"] == ["text 0", "text 1", "text 2"]  # only the pool is sent


def test_broken_or_slow_reranker_keeps_the_fused_order(monkeypatch):
    def down(*a, **k):
        raise TimeoutError("slow")
    for bad in (down, server([0.5])):  # timeout, and a reply that skips documents
        monkeypatch.setattr(rr.urllib.request, "urlopen", bad)
        assert [h["id"] for h in rr.rerank(ON, "how did we deploy", hits(4))] == ["c0", "c1", "c2", "c3"]


def test_stance_questions_keep_their_order_but_get_scores(monkeypatch):
    monkeypatch.setattr(rr.urllib.request, "urlopen", server([0.0, 1.0, 0.5]))
    out = rr.rerank(ON, "did we decide to turn the router hook off", hits(3))
    assert [h["id"] for h in out] == ["c0", "c1", "c2"] and [h["rerank"] for h in out] == [0.0, 1.0, 0.5]


def test_slow_health_check_turns_rerank_off_with_a_warning(monkeypatch, capsys):
    monkeypatch.setattr(rr.urllib.request, "urlopen", server([0.1, 0.9, 0.5]))
    ticks = iter([0.0, 1.5])  # the tiny pair took 1.5 s: a CPU-only server
    monkeypatch.setattr(rr, "_clock", lambda: next(ticks))
    out = rr.rerank(ON, "how did we deploy", hits(3))
    assert [h["id"] for h in out] == ["c0", "c1", "c2"]
    assert rr.CPU_WARNING in capsys.readouterr().err
    assert rr.rerank(ON, "how did we deploy", hits(3)) == out  # stays off for the run, no second check


def test_fast_health_check_keeps_rerank_on(monkeypatch):
    monkeypatch.setattr(rr.urllib.request, "urlopen", server([0.1, 0.9, 0.5]))
    ticks = iter([0.0, 0.05])
    monkeypatch.setattr(rr, "_clock", lambda: next(ticks))
    assert [h["id"] for h in rr.rerank(ON, "how did we deploy", hits(3))] == ["c1", "c2", "c0"]
