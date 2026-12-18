# SPDX-License-Identifier: AGPL-3.0-or-later
"""Query expansion for the keyword side of history search.

A small local model (Ollama) or Haiku rewrites the question into extra keywords: other word forms, the same words in
the other language (Bulgarian or English) and the user's project names. The caller searches them as one more keyword
list next to the original query, which is always kept. Off unless the expand step is on ([history] expand or
[models] expand, see mozuk.models).
Any failure returns "": a search never waits on, or breaks because of, the model.
"""
import hashlib
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

DEFAULT_MODEL = "qwen2.5:3b"
TIMEOUT = 20  # seconds; a cold model load is the slow part
MAX_WORDS = 14

# No example words: a small model copies them into its answer. The shape is given with placeholders only.
PROMPT = """You help a search engine. Read the question and return extra search words for it.
Return JSON only, in this shape:
{{"keywords": ["<word>", "<word>"], "other_language": ["<word>", "<word>"]}}
keywords: 3 to 8 words or short names that a message answering the question would likely contain: the topic words,
other forms of them, close synonyms, and names from this list when the question is about one of them: {projects}
other_language: the topic words in the other language: Bulgarian (Cyrillic) if the question is English, English if the
question is Bulgarian or Bulgarian written in Latin letters.
Leave out question words (what, why, when, did, we, какво, защо) and do not answer the question.

Question: {question}
JSON:"""


ON = ("ollama", "haiku", "sonnet")  # modes that expand


def settings(cfg):
    """mode: off, ollama, haiku or sonnet, from the expand step of mozuk.models (per-step key; presets leave it)."""
    from mozuk import models
    h = cfg.get("history", {})
    r = models.resolve(cfg, "expand")
    mode = r["model"] if r["backend"] == "claude" else r["backend"]
    return {"mode": mode, "model": r["model"] or DEFAULT_MODEL,
            "projects": h.get("work_projects", []), "url": cfg.get("ollama_url", "http://127.0.0.1:11434")}


def cache_path(data_dir):
    return Path(data_dir) / "history" / "expansions.json"


def _key(mode, model, query):
    return hashlib.sha256(f"{mode}|{model}|{query}".encode()).hexdigest()[:20]


def _clean(text, query):
    """The words of the JSON answer: keywords then other_language, no repeats, none of the query's own words, at most
    MAX_WORDS. Anything that is not that JSON shape gives "", so garbage is skipped, not searched."""
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return ""
    items = [x for key in ("keywords", "other_language") for x in (data.get(key) or [])
             if isinstance(x, str) and not x.strip().startswith("<")]  # a placeholder copied back is not a word
    own = set(re.findall(r"\w+", query.lower()))
    words = [w for w in dict.fromkeys(re.findall(r"\w+", " ".join(items).lower())) if len(w) > 1 and w not in own]
    return " ".join(words[:MAX_WORDS])


def _ollama(s, prompt):
    body = json.dumps({"model": s["model"], "prompt": prompt, "stream": False, "keep_alive": "10m",
                       "format": "json", "options": {"temperature": 0, "num_predict": 96}}).encode()
    req = urllib.request.Request(s["url"] + "/api/generate", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 - the configured local Ollama
        return json.loads(r.read())["response"]


def _haiku(s, prompt):
    """Haiku or Sonnet (s["mode"]) through the user's own `claude` CLI."""
    if s["mode"] == "haiku":
        from mozuk.forge.tags import haiku_runner
        return haiku_runner(prompt)
    from mozuk import models
    return models.claude_call(s["mode"], prompt)


def expand(cfg, query, runner=None):
    """Extra keywords for the query, or "". Answers are cached on disk by (mode, model, query)."""
    from mozuk import models
    try:
        s = settings(cfg)
    except models.ModelError as e:  # a bad [models] value: said once per call, the search goes on unexpanded
        print(f"mozuk: {e}; expand off", file=sys.stderr)
        return ""
    if s["mode"] not in ON or not (query or "").strip():
        return ""
    path = cache_path(cfg["data_dir"])
    key = _key(s["mode"], s["model"], query)
    try:
        cache = json.loads(path.read_text("utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        cache = {}
    if key in cache:
        return cache[key]
    prompt = PROMPT.format(projects=", ".join(s["projects"]) or "none", question=query)
    try:
        raw = (runner or (_ollama if s["mode"] == "ollama" else _haiku))(s, prompt) if runner is None else runner(prompt)
    except Exception:  # noqa: BLE001 - any failure means no expansion
        return ""
    out = _clean(raw, query)
    if out:
        cache[key] = out
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
        tmp.replace(path)
    return out


def timed(cfg, query):
    """(keywords, seconds) for one call, for the latency report."""
    t = time.perf_counter()
    out = expand(cfg, query)
    return out, time.perf_counter() - t
