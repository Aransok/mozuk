# SPDX-License-Identifier: AGPL-3.0-or-later
"""Embedder Protocol, registry, Ollama backend (stdlib HTTP, localhost only) and cached wrapper."""
import json
import subprocess
import time
import urllib.error
import urllib.request
from typing import Protocol

import numpy as np

from .cache import EmbedCache, cache_key, write_lock

DEFAULT_MODEL = "bge-m3"  # T5 bake-off, chosen by Doan 2026-12-03: recall 1.00 bg and cross-language
# 127.0.0.1, not localhost: on Windows localhost tries IPv6 first and costs about 2 s per call.
DEFAULT_URL = "http://127.0.0.1:11434"
BATCH = 32
GPU_MAX_USED = 0.80  # above this share of GPU memory used by other work, embed on the CPU

# EmbeddingGemma task prefixes, plain text prepended to the input. Exact strings from the model card
# (gemma.ai/models/embeddinggemma/model-card-v1, "Prompt Instructions"). mode -> (doc prefix, query prefix).
GEMMA_PREFIXES = {
    "off": ("", ""),
    "retrieval": ("title: none | text: ", "task: search result | query: "),
    "clustering": ("task: clustering | query: ", "task: clustering | query: "),
}


def prefixes_for(name, mode="retrieval"):
    """Other models get no prefix. Unknown mode is an error, never a silent 'off'."""
    if mode not in GEMMA_PREFIXES:
        raise EmbedError(f"unknown embed_prefix {mode!r}; use one of: {', '.join(GEMMA_PREFIXES)}")
    return GEMMA_PREFIXES[mode] if name.startswith("embeddinggemma") else ("", "")


DIGEST_TTL = 600  # seconds; a re-pulled model is noticed within 10 minutes
_DIGESTS = {}  # (url, model) -> (digest, when): per process


class EmbedError(RuntimeError):
    pass


class Embedder(Protocol):
    name: str
    digest: str
    dim: int

    def embed_docs(self, texts: list[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...


_REGISTRY = {}


def register(name, factory):
    """factory(cfg) -> Embedder."""
    _REGISTRY[name] = factory


def get_embedder(cfg):
    from mozuk import models
    name = models.resolve(cfg, "embed")["model"]  # [models] embed, else `embedder`, else DEFAULT_MODEL
    if name not in _REGISTRY:
        raise EmbedError(f"unknown embedder {name!r}; known: {', '.join(sorted(_REGISTRY))}. Set `embedder` in config.toml")
    return _REGISTRY[name](cfg)


def gpu_memory():
    """(used, total) bytes of the first NVIDIA GPU, or None when nvidia-smi can't say."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5, check=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        used, total = (int(x) * 1024 * 1024 for x in out.splitlines()[0].split(","))
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    return used, total


class OllamaEmbedder:
    def __init__(self, name, url=DEFAULT_URL, retries=2, timeout=120, prefix="retrieval", gpu_max=GPU_MAX_USED):
        self.gpu_max = gpu_max
        self.name, self.url, self.retries, self.timeout = name, url.rstrip("/"), retries, timeout
        self.doc_prefix, self.query_prefix = prefixes_for(name, prefix)
        self._digest = None
        self.digest_ttl = 0  # search sets DIGEST_TTL; indexing always asks Ollama, so a re-pulled model is seen at once
        self._dim = None
        self.query_keep_alive = None  # e.g. "10m": sent with query embeds only; None leaves Ollama's own setting
        self.doc_keep_alive = None  # same for doc embeds; 0 unloads the model after each request (the live queue)

    def _call(self, path, body=None):
        req = urllib.request.Request(self.url + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise EmbedError(f"model {self.name!r} not found in Ollama. Fix: ollama pull {self.name}") from None
                if e.code < 500 or attempt == self.retries:
                    raise EmbedError(f"Ollama HTTP {e.code} on {path}") from None
            except (urllib.error.URLError, OSError) as e:
                if attempt == self.retries:
                    raise EmbedError(f"Ollama not reachable at {self.url} ({e}). Fix: start it with `ollama serve`") from None
            time.sleep(0.2 * (attempt + 1))

    @property
    def digest(self):
        """The model's digest, which keys the embed cache. Asked from Ollama (/api/tags, ~200 ms on Windows). With
        digest_ttl set (search only), a digest seen in this process within that many seconds is reused: a search makes
        a new embedder each time, and the F5 hook has 300 ms."""
        if self._digest is None:
            key = (self.url, self.name)
            hit = _DIGESTS.get(key)
            if hit and self.digest_ttl and time.monotonic() - hit[1] < self.digest_ttl:
                self._digest = hit[0]
                return self._digest
            want = {self.name, self.name + ":latest"}
            for m in self._call("/api/tags").get("models", []):
                if m.get("name") in want or m.get("model") in want:
                    self._digest = m["digest"]
                    _DIGESTS[key] = (self._digest, time.monotonic())
                    break
            else:
                raise EmbedError(f"model {self.name!r} not found in Ollama. Fix: ollama pull {self.name}")
        return self._digest

    @property
    def dim(self):
        if self._dim is None:
            self._dim = self._embed(["dimension probe"]).shape[1]
        return self._dim

    def embed_docs(self, texts):
        return self._embed([self.doc_prefix + t for t in texts], keep_alive=self.doc_keep_alive)

    def embed_query(self, text):
        return self._embed([self.query_prefix + text], keep_alive=self.query_keep_alive)[0]

    def _device(self):
        """Extra request fields: CPU when other work fills the GPU. Our own loaded model does not count,
        or the choice would flip on every call."""
        mem = gpu_memory()
        if not mem or mem[0] <= self.gpu_max * mem[1]:
            return {}
        want = {self.name, self.name + ":latest"}
        own = sum(m.get("size_vram", 0) for m in self._call("/api/ps").get("models", [])
                  if m.get("name") in want or m.get("model") in want)
        return {"options": {"num_gpu": 0}} if mem[0] - own > self.gpu_max * mem[1] else {}

    def _embed(self, texts, keep_alive=None):
        rows = []
        extra = {"keep_alive": keep_alive} if keep_alive is not None else {}  # 0 is a real value: unload now
        for i in range(0, len(texts), BATCH):
            part = texts[i:i + BATCH]
            vecs = self._call("/api/embed", {"model": self.name, "input": part, **extra, **self._device()}).get("embeddings")
            if not vecs or len(vecs) != len(part):
                raise EmbedError(f"Ollama returned {len(vecs or [])} vectors for {len(part)} texts")
            rows.extend(vecs)
        if not rows:
            return np.zeros((0, self._dim or 0), dtype=np.float32)
        a = np.asarray(rows, dtype=np.float32)
        if self._dim is None:
            self._dim = a.shape[1]
        elif a.shape[1] != self._dim:
            raise EmbedError(f"wrong dimension: got {a.shape[1]}, expected {self._dim} for {self.name!r}. "
                             f"Fix: delete <data_dir>/forge/embed_cache.sqlite and re-run, or check the model tag")
        return a


class CachedEmbedder:
    """Wraps an Embedder; a cache hit makes no backend call. A new digest gives new keys."""

    def __init__(self, inner, data_dir):
        self.inner, self.data_dir, self.cache = inner, data_dir, EmbedCache(data_dir)
        self.name = inner.name

    @property
    def digest(self):
        return self.inner.digest

    @property
    def dim(self):
        return self.inner.dim

    def embed_docs(self, texts):
        return self._cached(texts, getattr(self.inner, "doc_prefix", ""), self.inner.embed_docs)

    def embed_query(self, text):
        return self._cached([text], getattr(self.inner, "query_prefix", ""),
                            lambda ts: np.stack([self.inner.embed_query(t) for t in ts]))[0]

    def _cached(self, texts, prefix, embed):
        digest = self.inner.digest
        keys = [cache_key(self.name, digest, prefix + t) for t in texts]  # prefix in the key: no mix-up
        hit = self.cache.get_many(list(set(keys)))
        todo = {}  # key -> text, deduped
        for k, t in zip(keys, texts):
            if k not in hit:
                todo[k] = t
        if todo:
            new = embed(list(todo.values()))
            self.cache.put_many(list(zip(todo, new)))
            hit.update(zip(todo, new))
            write_lock(self.data_dir, self.name, digest, int(new.shape[1]))
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        return np.stack([hit[k] for k in keys])


def cached(cfg, inner=None):
    return CachedEmbedder(inner or get_embedder(cfg), cfg["data_dir"])


for _m in (DEFAULT_MODEL, "embeddinggemma:300m", "embeddinggemma-2:270m", "embeddinggemma-2:440m",
           "qwen3-embedding:0.6b", "nomic-embed-text"):
    register(_m, lambda cfg, _m=_m: OllamaEmbedder(_m, cfg.get("ollama_url", DEFAULT_URL),
                                                    prefix=cfg.get("embed_prefix", "retrieval"),
                                                    gpu_max=cfg.get("embed_gpu_max", GPU_MAX_USED)))
