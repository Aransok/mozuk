# SPDX-License-Identifier: AGPL-3.0-or-later
"""A3b: `mozuk hook stop`. After each turn the Stop hook indexes the new transcript lines at once: chunk + chunk_fts
rows only (keyword-searchable now, no embedding, no network). The daily sync() embeds the session and replaces
these rows. The hook itself only checks for new bytes and spawns a detached worker (python start + the heavy
imports would not fit 200 ms); it never raises. Only stdlib is imported at module level so the foreground stays fast."""
import json
import os
import re
import sys
import time
from pathlib import Path

LIVE = "live"  # archive_path of a live row
EMBED_BATCH = 32  # N1: live rows embedded per run
EMBED_EVERY = 60  # seconds between runs, unless a full batch is already waiting
LINE_BUDGET = 2.0  # seconds of scrubbing per transcript line; a slower line is left to the daily archive


def _state_path(data_dir, sid):
    return Path(data_dir) / "live" / f"{sid}.json"


def _read_state(data_dir, sid):
    try:
        off, lines = json.loads(_state_path(data_dir, sid).read_text("utf-8"))
        return int(off), int(lines)
    except (OSError, ValueError, TypeError):
        return 0, 0


def _write_state(data_dir, sid, off, lines):
    p = _state_path(data_dir, sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps([off, lines]), "utf-8")
    tmp.replace(p)


def _valid(sid, path):
    return bool(re.fullmatch(r"[\w-]{1,80}", sid or "")) and bool(path) and os.path.isfile(path)


def _queued(data_dir):
    from mozuk import heldout
    return [" ".join(x["q"].split()).casefold() for x in heldout.load(data_dir) if x.get("q", "").strip()]


def new_chunks(cfg, sid, path, project, off, lines):
    """(chunks, new offset, new line count) for the transcript lines past `off`. Only whole lines are read."""
    from dataclasses import replace

    from mozuk.scrub import ScrubTimeout
    from mozuk import history
    from mozuk.forge.parse import user_request_text

    size = os.path.getsize(path)
    if size < off:  # the file was rewritten: start over
        off, lines = 0, 0
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read()
    end = data.rfind(b"\n") + 1  # a half-written last line waits for the next call
    hc = history.history_config(cfg)
    if sid.lower() in hc["exclude_sessions"] or not hc["sources"]["code"]:
        return [], off + end, lines + data[:end].count(b"\n")
    review = history.read_review(cfg["data_dir"]) or {}
    rx = history.name_rx([*hc["scrub_names"], *(n for r in review.values() for n in history._names(r.get("names")))])
    queued = _queued(cfg["data_dir"])
    out, reply, reply_line, reply_ts, skip = [], [], 0, "", False

    def emit(role, ts, line, text):
        try:
            chunks = list(history._chunks("code", sid, project, ts, role, LIVE, line, text, rx, LINE_BUDGET))
        except ScrubTimeout:  # never indexed half scrubbed; never the text in the log
            print(f"mozuk: live: session {sid} line {line} skipped ({len(text)} chars), scrub over {LINE_BUDGET}s", file=sys.stderr)
            return
        for c in chunks:
            if any(q in " ".join(c.text.split()).casefold() for q in queued):
                continue  # leak guard: a chunk that holds a queued eval question never enters the index
            out.append(replace(c, id="live" + c.id[:12]))

    def flush():
        if reply:
            emit("assistant", reply_ts, reply_line, "\n\n".join(reply))
            reply.clear()

    n = lines
    for raw in data[:end].splitlines():
        n += 1
        try:
            obj = json.loads(raw) if raw.strip() else None
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("type") == "user":
            text = user_request_text(obj)
            if text:
                flush()
                skip = False
                emit("user", obj.get("timestamp"), n, text)
            elif history._injected(obj):
                flush()
                skip = True
        elif obj.get("type") == "assistant":
            text = history._assistant_text(obj)
            if text and not skip:
                if not reply:
                    reply_line, reply_ts = n, obj.get("timestamp") or ""
                reply.append(text)
    flush()
    return out, off + end, n


def append(cfg, sid, path, project):
    """Index the new lines of one transcript. Returns the number of chunks added. Safe to call twice."""
    from mozuk import history_index

    data_dir = cfg["data_dir"]
    off, lines = _read_state(data_dir, sid)
    chunks, off, lines = new_chunks(cfg, sid, path, project, off, lines)
    conn = history_index.open_db(data_dir)
    added = 0
    try:
        with conn:
            for c in chunks:
                cur = conn.execute("INSERT OR IGNORE INTO chunk(id, source, doc_id, project, ts, role, lang, "
                                   "archive_path, line, part, text, hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (c.id, c.source, c.doc_id, c.project, c.ts, c.role, c.lang, c.archive_path,
                                    c.line, c.part, c.text, c.hash))
                if cur.rowcount:
                    conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)",
                                 (cur.lastrowid, c.text, c.project))
                    added += 1
    finally:
        conn.close()
    _write_state(data_dir, sid, off, lines)
    return added


def embed_pending(cfg, now=None, emb=None, free=None):
    """N1: embed live rows that have no vec row, one batch (EMBED_BATCH) per call. Returns the number embedded.
    A quiet no-op, with the rows left for the daily sync, when: the switch is off, free RAM is under
    [history] live_embed_min_ram_gb, the last run was under EMBED_EVERY seconds ago (and no full batch waits),
    another worker holds the embed lock, or Ollama or the model is missing."""
    import numpy as np
    from mozuk import history, history_index, ram
    from mozuk.forge.embed import EmbedError, cached
    from mozuk.hook import _take_lock
    hc = history.history_config(cfg)
    if not hc["live_embed"] or (free or ram.free_ram)() < hc["live_embed_min_ram_gb"] * 1024 ** 3:
        return 0
    now = time.time() if now is None else now
    data_dir = Path(cfg["data_dir"])
    conn = history_index.open_db(data_dir)
    try:
        rows = conn.execute("SELECT c.id, c.text FROM chunk c LEFT JOIN vec v ON v.id = c.id "
                            "WHERE c.archive_path = ? AND v.id IS NULL ORDER BY c.ts, c.line, c.part LIMIT ?",
                            (LIVE, EMBED_BATCH)).fetchall()
        state = data_dir / "live" / "embed.json"
        try:
            last = float(json.loads(state.read_text("utf-8")))
        except (OSError, ValueError, TypeError):
            last = 0.0
        if not rows or (len(rows) < EMBED_BATCH and now - last < EMBED_EVERY):
            return 0
        lock = data_dir / "live" / "embed.lock"
        if not _take_lock(lock):
            return 0
        try:
            state.write_text(json.dumps(now), "utf-8")  # a failed run also waits EMBED_EVERY before the next try
            try:
                e = emb or cached(cfg)
                if hasattr(getattr(e, "inner", None), "doc_keep_alive"):
                    e.inner.doc_keep_alive = 0  # bge-m3 unloads after each batch; the RAM goes back at once
                arr = e.embed_docs([r["text"] for r in rows])
            except (EmbedError, OSError, ConnectionError, RuntimeError, ValueError):
                return 0
            from mozuk import history_index as hi
            if hi.embed_conflict(conn, hi.model_of(e), np.asarray(arr).shape[-1]):
                return 0  # another model than the stored vectors: the daily sync reports it, a live row stays keyword-only
            with conn:
                hi.record_embed(conn, hi.model_of(e), np.asarray(arr).shape[-1])
                for r, v in zip(rows, arr):  # a row the daily sync removed meanwhile gets no vector
                    conn.execute("INSERT OR REPLACE INTO vec(id, hash, v) SELECT id, hash, ? FROM chunk WHERE id = ?",
                                 (np.asarray(v, dtype=np.float32).tobytes(), r["id"]))
            return len(rows)
        finally:
            lock.unlink(missing_ok=True)
    finally:
        conn.close()


def work(sid, path, project):
    """Worker body: one worker per session at a time; a missed run is caught up by the next Stop (offsets)."""
    from mozuk.config import load_config
    from mozuk.hook import _take_lock
    from mozuk.paths import canon
    project = canon(project) if project else project  # one spelling per repo in the index

    cfg = load_config()
    from mozuk.hook import _lock_is_live, lock_path
    if _lock_is_live(lock_path(Path(cfg["data_dir"]))):
        return 0  # an archive run, a rescrub or `mozuk migrate-markers --apply` holds the archive lock: the next Stop catches up
    lock = Path(cfg["data_dir"]) / "live" / f"{sid}.lock"
    if not _take_lock(lock):
        return 0
    try:
        append(cfg, sid, path, project)
    finally:
        lock.unlink(missing_ok=True)
    embed_pending(cfg)  # after the session lock is released: a slow embed never makes the next Stop skip its append
    return 0


def _spawn(data_dir, sid, path, project):
    import subprocess  # here, not at module level: the foreground hook pays for it only when it spawns

    cmd = [sys.executable, "-m", "mozuk.live", sid, path, project]
    log_dir = Path(data_dir) / "live"
    log_dir.mkdir(parents=True, exist_ok=True)
    with open(log_dir / "hook.log", "ab") as log:
        kw = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True)
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP  # hidden console: its children never flash a window
        else:
            kw["start_new_session"] = True
        return subprocess.Popen(cmd, **kw)


def stop(stdin=None):
    """Foreground Stop hook. Reads the hook JSON, spawns the detached worker when the transcript grew. Always 0."""
    try:
        evt = json.loads((stdin or sys.stdin).read() or "{}")
        sid, path = evt.get("session_id") or "", evt.get("transcript_path") or ""
        if _valid(sid, path):
            from mozuk.config import load_config
            data_dir = load_config()["data_dir"]
            if os.path.getsize(path) != _read_state(data_dir, sid)[0]:
                _spawn(data_dir, sid, path, evt.get("cwd") or "")
    except Exception as e:
        print(f"mozuk: hook warning: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(work(*sys.argv[1:4]))
    except Exception as e:
        print(f"mozuk: live worker warning: {e}", file=sys.stderr)
        sys.exit(0)
