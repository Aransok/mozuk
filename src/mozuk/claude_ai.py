# SPDX-License-Identifier: AGPL-3.0-or-later
"""claude.ai data export import (R17): scrubbed, append-only, incremental.

Layout: <data_dir>/archive/claude-ai/records.jsonl.zst, one zstd frame per import that added
something. One record per message (a conversation without messages gets one record of its own).
Zip members are only read in memory, never extracted, and their names are never used or printed.
"""
import hashlib
import json
import re
import sys
import time
import zipfile

import zstandard

from mozuk.archive import _recover, _step, ensure_schema, take_writer
from mozuk.capture import blocked
from mozuk.hook import _take_lock, lock_path
from mozuk.index_db import open_index
from mozuk.scrub import scrub_text

SOURCE = "claude-ai"
ARCHIVE_PATH = "claude-ai/records.jsonl.zst"
# shortcut: each JSON member is parsed whole in memory; move to a streaming parser if real exports hit these caps
MAX_MEMBER = 1 << 30  # uncompressed bytes per zip member
MAX_TOTAL = 4 << 30  # uncompressed bytes over all zips of one run
MAX_MEMBERS = 100_000


class Refused(Exception):
    """Message is safe to print: it never holds content from the export."""


def _utf8(s):
    return s.encode("utf-8", "replace").decode("utf-8")  # a lone surrogate from \udxxx cannot be written


def _scrub_value(v):
    if isinstance(v, str):
        return scrub_text(_utf8(v))[0]
    if isinstance(v, list):
        return [_scrub_value(x) for x in v]
    if isinstance(v, dict):
        return {_scrub_value(k): _scrub_value(x) for k, x in v.items()}
    return v


def _line(record):
    """Every string scrubbed on its own, then the whole line as transcripts are (catches "api_key": "...")."""
    text = json.dumps(_scrub_value(record), ensure_ascii=False)
    return scrub_text(text)[0].encode("utf-8") + b"\n"


def _key(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _id(obj, fallback):
    uid = obj.get("uuid") if isinstance(obj, dict) else None
    return uid if isinstance(uid, str) and uid else fallback


def _day(message):
    v = message.get("created_at") if isinstance(message, dict) else None
    m = re.match(r"\d{4}-\d{2}-\d{2}", v) if isinstance(v, str) else None
    return m[0] if m else None


def _conversations(path, budget, key_names, skipped):
    """Yield conversation dicts from every *.json member. budget is [bytes left] shared by all zips."""
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        sizes = [i.file_size for i in infos]  # zipfile never returns more than the declared size
        budget[0] -= sum(sizes)
        if len(infos) > MAX_MEMBERS or max(sizes, default=0) > MAX_MEMBER or budget[0] < 0:
            raise Refused("zip is too large when uncompressed")
        if z.testzip() is not None:
            raise Refused("zip is corrupt (checksum mismatch)")
        for info in infos:
            if info.is_dir() or not info.filename.lower().endswith(".json"):
                skipped["members"] += not info.is_dir()
                continue
            data = json.loads(z.read(info).decode("utf-8-sig"))
            items = data if isinstance(data, list) else [data]
            found = [c for c in items if isinstance(c, dict) and isinstance(c.get("chat_messages"), list)]
            if found:
                skipped["items"] += len(items) - len(found)
                yield from found
            else:
                skipped["members"] += 1
                key_names.update(k for c in items if isinstance(c, dict) for k in c)


def _collect(paths, known, blocked=frozenset()):
    """Read every zip before anything is written. Only new records are kept, already compressed. Chats marked
    "don't save" in the capture extension (blocked) are never archived."""
    zc = zstandard.ZstdCompressor().compressobj()
    chunks, new_keys, convs, msgs, days = [], [], set(), set(), set()
    raw_bytes, budget, skipped = 0, [MAX_TOTAL], {"members": 0, "items": 0}

    def add(key, record):
        nonlocal raw_bytes
        if key in known:
            return
        known.add(key)
        line = _line(record)
        raw_bytes += len(line)
        chunks.append(zc.compress(line))
        new_keys.append(key)

    for path in paths:
        key_names, found = set(), False
        for conv in _conversations(path, budget, key_names, skipped):
            found = True
            meta = {k: v for k, v in conv.items() if k != "chat_messages"}
            cid = _id(conv, _key(conv.get("created_at"), conv.get("name")))
            if cid in blocked:
                skipped["items"] += 1
                continue
            convs.add(cid)
            if not conv["chat_messages"]:
                add(_key(cid), {"source": SOURCE, "type": "conversation", "conversation": meta})
            for message in conv["chat_messages"]:
                # shortcut: identity is the uuid, so a message edited under the same uuid is not re-archived
                key = _key(cid, _id(message, message))
                msgs.add(key)
                days.add(_day(message))
                add(key, {"source": SOURCE, "type": "message", "conversation": meta, "message": message})
        if not found:
            names = sorted(scrub_text(_utf8(k))[0][:40] for k in key_names)[:50]
            raise Refused("no conversations found; top-level JSON keys: " + (ascii(names) if names else "none"))
    chunks.append(zc.flush())
    days.discard(None)
    return b"".join(chunks), raw_bytes, new_keys, len(convs), len(msgs), days, skipped


def _store(conn, arch_root, frame, raw_bytes, new_keys):
    with conn:
        conn.execute("INSERT OR IGNORE INTO file VALUES(?,?,?,?,?,0,0,'',0,1)",
                     (SOURCE, SOURCE, SOURCE, ARCHIVE_PATH, SOURCE))
    row = conn.execute("SELECT * FROM file WHERE src_path=?", (SOURCE,)).fetchone()
    _step(conn, arch_root, row, frame, row["src_bytes_done"] + raw_bytes, "", time.time(),
          also=lambda c: c.executemany("INSERT INTO claude_ai_record VALUES(?)", [(k,) for k in new_keys]))


def run_import(cfg, paths):
    """Counts and dates only: never titles, text, names or file names from the export."""
    data_dir = cfg["data_dir"]
    lock = lock_path(data_dir)
    if not _take_lock(lock):
        print("mozuk import-claude-ai: refused: an archive run is in progress, retry later", file=sys.stderr)
        return 1
    writer = take_writer(data_dir)
    if writer is None:
        lock.unlink(missing_ok=True)
        print("mozuk import-claude-ai: refused: an archive run is in progress, retry later", file=sys.stderr)
        return 1
    try:
        conn = open_index(data_dir)
        try:
            ensure_schema(conn)
            conn.execute("CREATE TABLE IF NOT EXISTS claude_ai_record(key TEXT PRIMARY KEY)")
            arch_root = data_dir / "archive"
            _recover(conn, arch_root, SOURCE)
            known = {r[0] for r in conn.execute("SELECT key FROM claude_ai_record")}
            try:
                frame, raw_bytes, new_keys, n_convs, n_msgs, days, skipped = _collect(paths, known, blocked(data_dir))
            except Refused as e:
                print(f"mozuk import-claude-ai: refused: {e}; nothing archived", file=sys.stderr)
                return 1
            except Exception as e:  # the type only: a parser message can quote the export
                print(f"mozuk import-claude-ai: refused: cannot read export ({type(e).__name__}); nothing archived",
                      file=sys.stderr)
                return 1
            if new_keys:
                _store(conn, arch_root, frame, raw_bytes, new_keys)
        finally:
            conn.close()
    finally:
        writer.close()
        lock.unlink(missing_ok=True)
    span = f"{min(days)}..{max(days)}" if days else "-"
    print(f"mozuk import-claude-ai: conversations={n_convs} messages={n_msgs} new={len(new_keys)} dates={span} "
          f"skipped_members={skipped['members']} skipped_items={skipped['items']}")
    return 0
