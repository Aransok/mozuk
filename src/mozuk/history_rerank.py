# SPDX-License-Identifier: AGPL-3.0-or-later
"""Optional cross-encoder rerank of search candidates (Phase 4b E1).

Off unless [history] rerank_url points at a running reranker with a llama.cpp-style /rerank endpoint (the
llama-server Ollama ships can serve one with `--rerank`). Off, unreachable, slow or broken: the hits come back
unchanged, so Mozuk works exactly as without it. Stance questions keep their newest-first decision order.
"""
import json
import sys
import time
import urllib.request

from mozuk import history_index as hx

POOL = 20  # candidates rescored; E1b compares 15, 20 and 30
TIMEOUT = 1.0  # seconds; past it the fused order is kept, so a hung reranker adds at most this to a search (p95 limit 1.58 s)
HEALTH_LIMIT = 1.0  # seconds for one tiny pair; slower means the server runs on the CPU
CPU_WARNING = "reranker on CPU, add Ollama CUDA dir to PATH or disable rerank"
_health = {}  # url -> True (usable) / False (disabled for this process)
_clock = time.perf_counter


def settings(cfg):
    """url from the rerank step of mozuk.models ([models] rerank, else [history] rerank_url); "" means off."""
    from mozuk import models
    h = cfg.get("history", {})
    try:
        url = models.rerank_url(cfg)
    except models.ModelError as e:  # a bad [models] value: the search goes on without rerank
        print(f"mozuk: {e}; rerank off", file=sys.stderr)
        url = ""
    return {"url": url, "pool": int(h.get("rerank_pool", POOL))}


def on(cfg):
    return bool(settings(cfg)["url"])


def _scores(url, query, texts):
    body = json.dumps({"query": query, "documents": texts}).encode()
    req = urllib.request.Request(url.rstrip("/") + "/rerank", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        res = json.loads(r.read())["results"]
    out = [None] * len(texts)
    for x in res:
        out[x["index"]] = float(x["relevance_score"])
    if None in out:
        raise ValueError("reranker skipped a document")
    return out


def healthy(url):
    """Once per process and url: rerank one tiny pair. Slower than HEALTH_LIMIT (a CPU-only server) or failing turns
    rerank off for this run, with a warning on stderr."""
    if url not in _health:
        t = _clock()
        try:
            _scores(url, "health check", ["a", "b"])
            ok, why = _clock() - t <= HEALTH_LIMIT, CPU_WARNING
        except (OSError, ValueError, KeyError, TypeError) as e:
            ok, why = False, f"reranker unreachable ({type(e).__name__}); rerank off"
        if not ok:
            print(f"mozuk: {why}", file=sys.stderr)
        _health[url] = ok
    return _health[url]


def rerank(cfg, query, hits, pool=None):
    """hits with the first `pool` reordered by the reranker's score (stable on ties), the rest after them unchanged.
    Stance questions keep their newest-first order but still get the scores: they are the evidence for "no clear record"."""
    s = settings(cfg)
    if not s["url"] or not hits or not healthy(s["url"]):
        return hits
    head, tail = hits[:pool or s["pool"]], hits[pool or s["pool"]:]
    try:
        sc = _scores(s["url"], query, [h["text"] for h in head])
    except (OSError, ValueError, KeyError, TypeError):
        return hits
    order = range(len(head)) if hx.is_stance_question(query) else sorted(range(len(head)), key=lambda i: (-sc[i], i))
    return [{**head[i], "rerank": sc[i]} for i in order] + tail
