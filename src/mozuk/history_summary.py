# SPDX-License-Identifier: AGPL-3.0-or-later
"""Session summaries.

Sessions are summarized by a small local model (Ollama, qwen2.5:3b) or by Haiku, cached in the index (table
`summary`) and indexed as one more chunk (role "summary", line 0) of that session, so later searches can find the
session through its summary. Off unless the summary step is on: [history] summary "ollama", "haiku" or "sonnet",
or [models] (preset or summary key, see mozuk.models).
When: in the background, by the daily `mozuk archive` (new or changed sessions, at most PER_RUN a run). A search only
uses summaries that exist; it makes one at query time only with [history] summary_on_demand = true.
The model sees scrubbed text only. Any failure leaves the session without a summary: nothing breaks because of it.
"""
import datetime
import hashlib
import json
import re
import time
import urllib.request

import numpy as np

from mozuk.scrub import scrub_text

DEFAULT_MODEL = "qwen2.5:3b"
TIMEOUT = 90  # seconds; a cold 3B load is the slow part
MAX_NEW = 3  # on-demand only: summaries made inside one search call, so a call never waits on more than this many
PER_RUN = 40  # summaries made by one daily archive run
MIN_CHUNKS = 4  # a shorter session is its own summary
RAM_FLOOR = 3 * 1024 ** 3  # the daily run skips the index and summaries below this much free RAM
IN_CHARS = 6000  # what the model reads of a session
FIRST_USER, LAST_USER, SAMPLES = 4, 2, 8
MAX_OUT_WORDS = 90
TEMPERATURE = 0.2  # a little freedom in wording; the facts come from the scrubbed input

PROMPT = """Below are parts of one chat between a user and an AI assistant. Write a summary of this chat for a search index.
3 or 4 plain sentences, at most {words} words: what the user wanted, what was built, fixed or decided, and the names of
the projects, tools, files and people involved. Write in the language the user mostly writes in. No preamble, no
opinions, no list formatting.

CHAT:
{chat}

SUMMARY:"""


ON = ("ollama", "haiku", "sonnet")  # modes that make summaries


def settings(cfg):
    """mode: off, ollama, haiku or sonnet, from the summary step of mozuk.models (preset or per-step key)."""
    from mozuk import models
    h = cfg.get("history", {})
    r = models.resolve(cfg, "summary")
    mode = r["model"] if r["backend"] == "claude" else r["backend"]
    return {"mode": mode, "model": r["model"] or DEFAULT_MODEL,
            "on_demand": bool(h.get("summary_on_demand", False)), "per_run": int(h.get("summary_per_run", PER_RUN)),
            "url": cfg.get("ollama_url", "http://127.0.0.1:11434")}


def key(source, doc_id):
    return f"{source}:{doc_id}"


def _clip(text, n):
    return " ".join(str(text).split())[:n]


def session_text(conn, source, doc_id):
    """The first user messages, a few evenly spaced messages and the last user messages, scrubbed, at most IN_CHARS."""
    rows = conn.execute("SELECT role, text FROM chunk WHERE source=? AND doc_id=? AND role IN ('user','assistant') "
                        "ORDER BY line, part", (source, doc_id)).fetchall()
    if not rows:
        return ""
    users = [r for r in rows if r["role"] == "user"]
    picked = users[:FIRST_USER]
    rest = rows[len(rows) // (SAMPLES + 1)::max(1, len(rows) // (SAMPLES + 1))][:SAMPLES]
    picked += [r for r in rest if r not in picked] + [r for r in users[-LAST_USER:] if r not in picked]
    out = "\n".join(f"{r['role']}: {_clip(r['text'], 500)}" for r in picked)
    return scrub_text(out[:IN_CHARS])[0]


def _ollama(s, prompt):
    body = json.dumps({"model": s["model"], "prompt": prompt, "stream": False, "keep_alive": "10m",
                       "options": {"temperature": TEMPERATURE, "num_predict": 200}}).encode()
    req = urllib.request.Request(s["url"] + "/api/generate", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 - the configured local Ollama
        j = json.loads(r.read())
    return j["response"], int(j.get("prompt_eval_count", 0)) + int(j.get("eval_count", 0))


def _haiku(s, prompt):
    """Haiku or Sonnet (s["mode"]) through the user's own `claude` CLI."""
    if s["mode"] == "haiku":
        from mozuk.forge.tags import haiku_runner
        reply = haiku_runner(prompt)
    else:
        from mozuk import models
        reply = models.claude_call(s["mode"], prompt)
    return reply, (len(prompt) + len(reply or "")) // 4  # an estimate: the CLI does not report tokens here


def _clean(text):
    t = " ".join((text or "").split())
    t = re.sub(r"^(?:summary|chat summary)\s*:\s*", "", t, flags=re.I)
    return " ".join(t.split()[:MAX_OUT_WORDS + 30])


def summarize(cfg, text, runner=None):
    """(summary, tokens), or ("", 0) when off, empty or failed."""
    s = settings(cfg)
    if s["mode"] not in ON or not text.strip():
        return "", 0
    prompt = PROMPT.format(words=MAX_OUT_WORDS, chat=text)
    try:
        reply, tokens = runner(prompt) if runner else (_ollama if s["mode"] == "ollama" else _haiku)(s, prompt)
    except Exception:  # noqa: BLE001 - any failure means no summary
        return "", 0
    return _clean(reply), tokens


def get(conn, source, doc_id):
    r = conn.execute("SELECT text FROM summary WHERE key=?", (key(source, doc_id),)).fetchone()
    return r["text"] if r else ""


def store(conn, emb, source, doc_id, text, model, secs, tokens):
    """Cache the summary and index it as the session's chunk of role "summary" (line 0). Replaces an older one."""
    first = conn.execute("SELECT project, ts, lang, archive_path FROM chunk WHERE source=? AND doc_id=? "
                         "AND role!='summary' ORDER BY ts, line LIMIT 1", (source, doc_id)).fetchone()
    if first is None:
        return False
    cid = "sum-" + hashlib.sha1(key(source, doc_id).encode()).hexdigest()[:20]
    h = hashlib.sha256(text.encode()).hexdigest()[:16]
    vec = np.asarray(emb.embed_docs([text])[0], dtype=np.float32)
    with conn:
        old = conn.execute("SELECT rowid, text, project FROM chunk WHERE id=?", (cid,)).fetchone()
        if old:
            conn.execute("INSERT INTO chunk_fts(chunk_fts, rowid, text, project) VALUES('delete',?,?,?)",
                         (old["rowid"], old["text"], old["project"]))
            conn.execute("DELETE FROM chunk WHERE id=?", (cid,))
        cur = conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, lang, archive_path, line, part, "
                           "text, hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                           (cid, source, doc_id, first["project"], first["ts"], "summary", first["lang"],
                            first["archive_path"], 0, 0, text, h))
        conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)", (cur.lastrowid, text, first["project"]))
        conn.execute("INSERT OR REPLACE INTO vec(id, hash, v) VALUES(?,?,?)", (cid, h, vec.tobytes()))
        conn.execute("INSERT OR REPLACE INTO summary(key, text, model, ts, secs, tokens) VALUES(?,?,?,?,?,?)",
                     (key(source, doc_id), text, model, datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      round(secs, 2), tokens))
    return True


def ensure(cfg, conn, emb, sessions, runner=None, limit=MAX_NEW):
    """Summarize up to `limit` of the (source, doc_id) sessions that have no summary yet.
    Returns {"made": n, "secs": model seconds, "tokens": n}; counts only."""
    s = settings(cfg)
    stats = {"made": 0, "secs": 0.0, "tokens": 0}
    if s["mode"] not in ON:
        return stats
    for source, doc_id in sessions:
        if stats["made"] >= limit:
            break
        if get(conn, source, doc_id):
            continue
        text = session_text(conn, source, doc_id)
        t = time.perf_counter()
        summary, tokens = summarize(cfg, text, runner)
        secs = time.perf_counter() - t
        if summary and store(conn, emb, source, doc_id, summary, s["model"], secs, tokens):
            stats["made"] += 1
            stats["secs"] = round(stats["secs"] + secs, 2)
            stats["tokens"] += tokens
    return stats


def due(conn, limit):
    """(source, doc_id) of sessions with MIN_CHUNKS or more chunks and no summary, or with a chunk newer than their
    summary, most recently active first."""
    rows = conn.execute(
        "SELECT c.source, c.doc_id FROM chunk c LEFT JOIN summary s ON s.key = c.source || ':' || c.doc_id "
        "WHERE c.role != 'summary' GROUP BY c.source, c.doc_id "
        "HAVING COUNT(*) >= ? AND (MAX(s.ts) IS NULL OR MAX(c.ts) > MAX(s.ts)) ORDER BY MAX(c.ts) DESC LIMIT ?",
        (MIN_CHUNKS, limit)).fetchall()
    return [(r[0], r[1]) for r in rows]


def backfill(cfg, conn, emb, runner=None, limit=None):
    """Summarize the sessions that are due (new or changed), at most `limit` (default [history] summary_per_run).
    A changed session gets a fresh summary in place of the old one."""
    s = settings(cfg)
    if s["mode"] not in ON:
        return {"made": 0, "secs": 0.0, "tokens": 0, "due": 0}
    todo = due(conn, limit or s["per_run"])
    conn.execute("DELETE FROM summary WHERE key IN (%s)" % ",".join("?" * len(todo)), [key(*t) for t in todo]) if todo else None
    conn.commit()
    return {**ensure(cfg, conn, emb, todo, runner=runner, limit=len(todo)), "due": len(todo)}


def daily(cfg, sync=None, embedder=None, runner=None, free=None):
    """The daily archive step: sync the index (so new sessions are in it), then backfill summaries. Counts only, or a
    reason it skipped. Never raises: the archive itself must not fail because of this step."""
    from mozuk import models
    try:
        mode = settings(cfg)["mode"]
        if mode in models.CLAUDE_MODELS and runner is None:
            models.claude_path("summary")  # no `claude` CLI: say so, never fall back
    except models.ModelError as e:
        return f"skipped: {e}"
    if mode not in ON:
        return "summaries off"
    from mozuk import history_index
    from mozuk.ram import free_ram
    if (free or free_ram)() < RAM_FLOOR:
        return "skipped: less than 3 GB free RAM"
    try:
        from mozuk.forge.embed import cached
        emb = embedder or cached(cfg)
        idx = (sync or history_index.sync)(cfg, embedder=emb)
        conn = history_index.open_db(cfg["data_dir"])
        try:
            st = backfill(cfg, conn, emb, runner=runner)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 - reported, never fatal
        return f"skipped: {type(e).__name__}"
    return (f"index added={idx['added']} removed={idx['removed']}; summaries made={st['made']}/{st['due']} "
            f"secs={st['secs']} tokens={st['tokens']}")
