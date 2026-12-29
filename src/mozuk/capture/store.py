# SPDX-License-Identifier: AGPL-3.0-or-later
"""Archive, index and forget captured chats. Same path as a claude.ai export: every string scrubbed before the archive
write (importers.base.bounded_line), one zstd frame per save under the archive lock, then the chat review decides what
reaches the index (history.claude_ai_chunks). A captured chat is a claude.ai chat: chunk source "claude-ai", doc id the
chat id from the URL, so a later export of the same chat is the same document (newest wins, see history.py)."""
import difflib
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone

import zstandard

from mozuk import capture
from mozuk.archive import _recover, _step, ensure_schema
from mozuk.claude_ai import ARCHIVE_PATH as EXPORT_PATH, SOURCE as EXPORT_SRC, _key
from mozuk.hook import _take_lock, drop_lock, lock_path
from mozuk.importers.base import bounded_line
from mozuk.index_db import open_index
from mozuk.scrub import ScrubTimeout

TABLE = "capture_record"
LOCK_TRIES = 25  # x 0.2 s: an archive run holds the lock; the extension retries later on "busy"
FORGOTTEN = b'{"type": "forgotten"}'  # replaces a removed line, so every other line keeps its number (chunk ids)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _lock(data_dir):
    lock = lock_path(data_dir)
    for _ in range(LOCK_TRIES):
        if _take_lock(lock):
            return lock
        time.sleep(0.2)
    return None


def sender(role):
    return "human" if role == "user" else "assistant"


def record(chat, count, m, captured_at):
    rec = {"source": EXPORT_SRC, "origin": "capture", "type": "message",
           "conversation": {"uuid": chat["id"], "name": chat["title"], "kind": chat["kind"],
                            "captured_at": captured_at, "count": count},
           "message": {"index": m["index"], "sender": sender(m["role"]),
                       "text": m["text"], "created_at": m["time"], "captured_at": captured_at,
                       "time_source": m.get("source", "page") if m["time"] else "none"}}
    if m.get("id"):
        rec["message"]["id"] = m["id"]
    return rec


def identity(chat_id, who, text, msg_id=None):
    """Which message this is. The page's message id when it has one (it survives edits); else sender and text, since
    the index is only the place on screen when a long chat is rendered in part."""
    return (chat_id, "id", msg_id) if msg_id else (chat_id, who, text)


def msg_key(chat_id, who, text, msg_id=None, api=False):
    """One saved version of a message: saved again only when its text changed, never because the chat grew or
    scrolled. The same text with claude.ai's own index and time (api) is a better version and is saved once more."""
    return _key("capture", *identity(chat_id, who, text, msg_id), text, *(("api",) if api else ()))


def save(cfg, msg):
    """msg passed host.validate. Returns the reply: counts only."""
    data_dir = cfg["data_dir"]
    chat = msg["chat"]
    if chat["id"] in capture.blocked(data_dir):
        return {"ok": False, "error": "blocked"}
    lock = _lock(data_dir)
    if lock is None:
        return {"ok": False, "error": "busy"}
    captured_at = now_iso()
    try:
        conn = open_index(data_dir)
        try:
            ensure_schema(conn)
            conn.execute(f"CREATE TABLE IF NOT EXISTS {TABLE}(key TEXT PRIMARY KEY)")
            arch_root = data_dir / "archive"
            _recover(conn, arch_root, capture.SRC)
            zc = zstandard.ZstdCompressor().compressobj()
            chunks, keys, raw, slow, seen = [], [], 0, 0, 0
            for m in msg["messages"]:
                api = m.get("source") == "api"
                key = msg_key(chat["id"], sender(m["role"]), m["text"], m.get("id"), api)
                better = msg_key(chat["id"], sender(m["role"]), m["text"], m.get("id"), True) if m.get("id") and not api else None
                if key in keys or conn.execute(f"SELECT 1 FROM {TABLE} WHERE key=?", (key,)).fetchone() or (
                        better and conn.execute(f"SELECT 1 FROM {TABLE} WHERE key=?", (better,)).fetchone()):
                    seen += 1
                    continue
                try:
                    line = bounded_line(record(chat, msg["count"], m, captured_at))  # scrubbed before any write
                except ScrubTimeout:
                    slow += 1
                    continue
                raw += len(line)
                chunks.append(zc.compress(line))
                keys.append(key)
            if keys:
                with conn:
                    conn.execute("INSERT OR IGNORE INTO file VALUES(?,?,?,?,?,0,0,'',0,1)",
                                 (capture.SRC, capture.SRC, capture.SRC, capture.ARCHIVE_PATH, capture.SRC))
                row = conn.execute("SELECT * FROM file WHERE src_path=?", (capture.SRC,)).fetchone()
                _step(conn, arch_root, row, b"".join(chunks) + zc.flush(), row["src_bytes_done"] + raw, "",
                      time.time(), also=lambda c: c.executemany(f"INSERT INTO {TABLE} VALUES(?)", [(k,) for k in keys]))
        finally:
            conn.close()
        indexed = index_chat(cfg, chat["id"]) if keys else 0  # still locked: captures write the index one at a time
    finally:
        drop_lock(lock)
    return {"ok": True, "saved": len(keys), "unchanged": seen, "too_slow": slow, "indexed": indexed}


def _index_db(data_dir):
    from mozuk.history_index import index_file, open_db
    return open_db(data_dir) if index_file(data_dir).is_file() else None


def _drop_rows(conn, ids):
    for cid in ids:
        row = conn.execute("SELECT rowid, text, project FROM chunk WHERE id=?", (cid,)).fetchone()
        if row:
            conn.execute("INSERT INTO chunk_fts(chunk_fts, rowid, text, project) VALUES('delete',?,?,?)",
                         (row["rowid"], row["text"], row["project"]))
            conn.execute("DELETE FROM chunk WHERE id=?", (cid,))
            conn.execute("DELETE FROM vec WHERE id=?", (cid,))


def index_chat(cfg, chat_id):
    """Keyword rows for one chat right away, with the ids and hashes the daily sync would give them, so that sync only
    adds the vectors. Only what the chat review lets through is written: an unreviewed or personal chat gets none, and
    rows it had before are removed. No index file yet: nothing to do, the first sync builds it."""
    from mozuk import history
    data_dir = cfg["data_dir"]
    conn = _index_db(data_dir)
    if conn is None:
        return 0
    try:
        hc = history.history_config(cfg)
        review = history.read_review(data_dir) or {}
        rx = history.name_rx([*hc["scrub_names"], *(n for r in review.values() for n in history._names(r.get("names")))])
        chunks = [] if not hc["sources"]["claude-ai"] else [
            c for c in history.claude_ai_chunks(data_dir, hc["exclude_titles"], history.verdicts(data_dir, hc["exclude_titles"]),
                                                rx, only=chat_id)]
        with conn:
            have = {r["id"]: r["hash"] for r in conn.execute(
                "SELECT id, hash FROM chunk WHERE source=? AND doc_id=? AND role != 'summary' AND archive_path IS NOT 'live'",
                (EXPORT_SRC, chat_id))}
            new = [c for c in chunks if have.get(c.id) != c.hash]
            _drop_rows(conn, (set(have) - {c.id for c in chunks}) | {c.id for c in new})
            for c in new:
                cur = conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, lang, archive_path, line, part, "
                                   "text, hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (c.id, c.source, c.doc_id, c.project, c.ts, c.role, c.lang, c.archive_path, c.line,
                                    c.part, c.text, c.hash))
                conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)", (cur.lastrowid, c.text, c.project))
        return len(chunks)
    finally:
        conn.close()


def _conv_id(line):
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    conv = rec.get("conversation") if isinstance(rec, dict) else None
    return conv.get("uuid") if isinstance(conv, dict) else None


def _drop_chat(conn, arch_root, src_path, rel, chat_id):
    """Rewrite one archive file without the chat's lines (rescrub's swap: temp file, index, replace)."""
    from mozuk.rescrub import _read
    p = arch_root / rel
    row = conn.execute("SELECT * FROM file WHERE src_path=?", (src_path,)).fetchone()
    if row is None or not p.is_file():
        return 0
    lines, dropped = _read(p).split(b"\n"), 0
    for i, ln in enumerate(lines):
        if ln.strip() and chat_id.encode() in ln and _conv_id(ln) == chat_id:
            lines[i], dropped = FORGOTTEN, dropped + 1
    if not dropped:
        return 0
    _swap(conn, p, src_path, lines, "forget_before_replace")
    return dropped


def _swap(conn, p, src_path, lines, hook):
    """Replace an archive file with these lines: temp file, index row, then the rename (_recover ends a stopped swap)."""
    from mozuk.archive import _hook
    data = b"\n".join(lines)
    frame = zstandard.ZstdCompressor().compress(data)
    tmp = p.with_name(p.name + ".rescrub")
    with open(tmp, "wb") as f:
        f.write(frame)
        f.flush()
        os.fsync(f.fileno())
    with conn:  # index first: _recover finishes the swap if we stop before it
        conn.execute("UPDATE file SET archive_bytes=?, src_bytes_done=? WHERE src_path=?", (len(frame), len(data), src_path))
    _hook(hook)
    os.replace(tmp, p)


_MARKS = re.compile(r"^```\w*$|^#+ |^\s*(?:[-*]|\d+\.) |\*\*|`|^Copied?$", re.M)


def plain(text):
    """The words of a message without Markdown marks, code-block labels or spacing: old captures were plain text."""
    return " ".join(_MARKS.sub(" ", text).split())


def _message(line):
    """(chat id, sender, text, message id or None) of a captured message line, else None (placeholders, other
    types)."""
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    if not isinstance(rec, dict) or rec.get("type") != "message":
        return None
    conv, m = rec.get("conversation"), rec.get("message")
    if not (isinstance(conv, dict) and isinstance(m, dict) and isinstance(conv.get("uuid"), str)
            and isinstance(m.get("sender"), str) and isinstance(m.get("text"), str)):
        return None
    return conv["uuid"], m["sender"], m["text"], m.get("id") if isinstance(m.get("id"), str) else None


def _is_api(line):
    """True for a captured line that carries claude.ai's own index and time."""
    try:
        return json.loads(line)["message"].get("time_source") == "api"
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def _words(text, n=10):
    return tuple(re.findall(r"[^\W_]+", plain(text).lower())[:n])  # any script: Cyrillic chats too


def _same_text(a, b):
    """Close enough to be one message in two saves (plain text against Markdown): difflib ratio >= 0.9."""
    a, b = plain(a), plain(b)
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.9  # a small text diff, not just a similar length


def dedupe(cfg):
    """One record per message in the capture archive (see identity: the page's message id, else sender and text): the
    newest line wins, older ones become the FORGOTTEN placeholder (line numbers, and so chunk ids, stay). The
    saved-message keys are rebuilt from what is left, so the next capture does not add them again. Counts only."""
    from mozuk.rescrub import _read
    data_dir = cfg["data_dir"]
    lock = _lock(data_dir)
    if lock is None:
        return {"ok": False, "error": "busy"}
    chats = set()
    try:
        conn = open_index(data_dir)
        try:
            ensure_schema(conn)
            conn.execute(f"CREATE TABLE IF NOT EXISTS {TABLE}(key TEXT PRIMARY KEY)")
            arch_root = data_dir / "archive"
            _recover(conn, arch_root, capture.SRC)
            p = arch_root / capture.ARCHIVE_PATH
            if conn.execute("SELECT 1 FROM file WHERE src_path=?", (capture.SRC,)).fetchone() is None or not p.is_file():
                return {"ok": True, "before": 0, "after": 0, "chats": 0}
            lines = _read(p).split(b"\n")
            found = {i: m for i, m in ((i, _message(ln)) for i, ln in enumerate(lines)) if m}
            newest = {}
            for i, (chat_id, who, text, msg_id) in found.items():
                newest[identity(chat_id, who, text, msg_id)] = i  # later line = newer capture
            # an old line without a message id is the same message as a newer one with an id and the same words (old
            # lines were saved as plain text, new ones as Markdown)
            has_id = {(c, w, plain(t)) for c, w, t, mid in found.values() if mid}
            keep = {i for i in newest.values()
                    if found[i][3] or (found[i][0], found[i][1], plain(found[i][2])) not in has_id}
            # one-time merge of the rest: an old line with no id folds into a newer line with an id (same chat, same
            # sender, same first 10 words, small text difference); the id'd line wins
            twins = {}
            for i, (c, w, t, mid) in found.items():
                if mid and i in keep:
                    twins.setdefault((c, w, _words(t)), []).append(i)
            for i in sorted(keep):
                c, w, t, mid = found[i]
                if not mid and _words(t) and any(j > i and _same_text(t, found[j][2]) for j in twins.get((c, w, _words(t)), ())):
                    keep.discard(i)
            merged = sum(1 for i in newest.values() if not found[i][3] and i not in keep)  # both rules
            for i, (chat_id, _who, _text, _id) in found.items():
                if i not in keep:
                    lines[i] = FORGOTTEN
                    chats.add(chat_id)
            if chats:
                _swap(conn, p, capture.SRC, lines, "dedupe_before_replace")
            with conn:
                conn.execute(f"DELETE FROM {TABLE}")
                conn.executemany(f"INSERT OR IGNORE INTO {TABLE} VALUES(?)",
                                 [(msg_key(*found[i], api=_is_api(lines[i])),) for i in sorted(keep)])
        finally:
            conn.close()
        for chat_id in sorted(chats):
            index_chat(cfg, chat_id)
    finally:
        drop_lock(lock)
    return {"ok": True, "before": len(found), "after": len(keep), "merged_twins": merged,
            "chats": len(chats)}


def _fp(text):
    return hashlib.sha256(plain(text).encode("utf-8")).hexdigest()[:16]


def _head(text):
    return hashlib.sha256(" ".join(_words(text)).encode("utf-8")).hexdigest()[:16]


def backfill(cfg, msg):
    """msg passed host.validate: claude.ai's message list for a chat as fingerprints (no text). Gives the chat's archived
    messages their real index and time (a new api version of the same text, the old line folds in at dedupe) and
    answers which list entries the archive lacks, so the extension sends their text. Counts and ids only."""
    from mozuk.rescrub import _read
    data_dir = cfg["data_dir"]
    chat = msg["chat"]
    if chat["id"] in capture.blocked(data_dir):
        return {"ok": False, "error": "blocked"}
    p = data_dir / "archive" / capture.ARCHIVE_PATH
    newest = {}
    if p.is_file():
        for i, ln in enumerate(_read(p).split(b"\n")):
            found = _message(ln)
            if found and found[0] == chat["id"]:
                newest[identity(*found)] = (i, json.loads(ln)["message"])  # a later line is a newer save
    records = [m for _i, m in sorted(newest.values(), key=lambda x: x[0])]  # capture order
    entries = sorted(msg["entries"], key=lambda e: e["index"])  # conversation order
    by_id = {e["id"]: e for e in entries}
    pairs, already, rest, used = [], 0, [], set()
    by = {"by_id": 0, "by_fp": 0, "by_head": 0}
    for m in records:
        e = by_id.get(m.get("id")) if m.get("id") else None
        if e and e["id"] not in used:  # the page's id is claude.ai's id: no guessing
            used.add(e["id"])
            if m.get("time_source") == "api":
                already += 1
            else:
                pairs.append((m, e))
                by["by_id"] += 1
        elif m.get("time_source") != "api":
            rest.append(m)
    left = [e for e in entries if e["id"] not in used]
    for near in (False, True):  # exact text first for every record, then the same start and about the same length
        todo = []
        for m in rest:
            who, text = m["sender"], m["text"]
            n = len(plain(text))
            if near:
                head = _head(text)
                hit = next((e for e in left if e["sender"] == who and e["head"] == head
                            and abs(e["size"] - n) <= 0.1 * max(n, 1)), None)
            else:
                fp = _fp(text)
                hit = next((e for e in left if e["sender"] == who and e["fp"] == fp), None)  # same text twice: by order
            if hit:
                left.remove(hit)
                pairs.append((m, hit))
                by["by_head" if near else "by_fp"] += 1
            else:
                todo.append(m)
        rest = todo
    saved = 0
    if pairs:
        upgraded = [{"index": e["index"], "role": "user" if e["sender"] == "human" else "assistant", "text": m["text"],
                     "time": e["time"], "id": e["id"], "source": "api"} for m, e in pairs]
        reply = save(cfg, {"chat": chat, "count": msg["count"], "messages": upgraded})
        if not reply.get("ok"):
            return reply
        saved = reply["saved"]
    return {"ok": True, "matched": len(pairs), **by, "upgraded": saved, "already": already, "unmatched_records": len(rest),
            "need": [e["id"] for e in left]}


def forget(cfg, chat_id):
    """"Don't save": block the chat first (so nothing can bring it back), then remove its lines from the capture and the
    export archive and its rows from the index."""
    data_dir = cfg["data_dir"]
    capture.add_blocked(data_dir, chat_id)
    lock = _lock(data_dir)
    if lock is None:
        return {"ok": False, "error": "busy"}
    removed = 0
    try:
        conn = open_index(data_dir)
        try:
            ensure_schema(conn)
            arch_root = data_dir / "archive"
            for src, rel in ((capture.SRC, capture.ARCHIVE_PATH), (EXPORT_SRC, EXPORT_PATH)):
                _recover(conn, arch_root, src)
                removed += _drop_chat(conn, arch_root, src, rel, chat_id)
        finally:
            conn.close()
        rows = 0
        ix = _index_db(data_dir)
        if ix is not None:
            try:
                with ix:
                    ids = [r[0] for r in ix.execute("SELECT id FROM chunk WHERE source=? AND doc_id=?", (EXPORT_SRC, chat_id))]
                    _drop_rows(ix, ids)
                rows = len(ids)
            finally:
                ix.close()
    finally:
        drop_lock(lock)
    return {"ok": True, "removed": removed, "index_rows": rows}
