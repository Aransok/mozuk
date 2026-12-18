"""Shared core of the 0.3 importers (same archive layout as claude_ai.py): <data_dir>/archive/<source>/records.jsonl.zst,
one zstd frame per import that added something, a <source>_record key table for incremental imports, the archive lock,
every string scrubbed. Output holds counts and dates only, never titles, text, names or file names.

A record is {"source", "type": "message", "conversation": {"uuid", "name"}, "message": {"sender": "human"|"assistant",
"text", "created_at"}}: the shape history.py already reads for claude.ai.
"""
import json
import re
import sys
import time

import zstandard

from mozuk.archive import _recover, _step, ensure_schema
from mozuk.claude_ai import Refused, _key, _utf8
from mozuk.hook import _take_lock, lock_path
from mozuk.index_db import open_index
from mozuk.scrub import ScrubTimeout, scrub_text

LINE_BUDGET = 2.0  # seconds of scrubbing per record, the same as the Stop hook (live.py); a slower one is skipped


def archive_path(source):
    return f"{source}/records.jsonl.zst"


def enabled(cfg, source):
    """The flag: [history] sources.<source> = true. Off by default; a disabled source is never read."""
    from mozuk.history import history_config
    return bool(history_config(cfg)["sources"].get(source, False))


def record(source, conv_id, title, sender, text, created_at):
    return {"source": source, "type": "message", "conversation": {"uuid": conv_id, "name": title},
            "message": {"sender": sender, "text": text, "created_at": created_at}}


def bounded_line(rec, budget=LINE_BUDGET):
    """The record as one scrubbed JSON line (every string scrubbed, then the whole line, as claude_ai._line does), all
    within one time budget. Raises ScrubTimeout; the caller drops the record, it is never stored half scrubbed."""
    deadline = time.monotonic() + budget

    def left():
        r = deadline - time.monotonic()
        if r <= 0:
            raise ScrubTimeout
        return r

    def walk(v):
        if isinstance(v, str):
            return scrub_text(_utf8(v), left())[0]
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {walk(k): walk(x) for k, x in v.items()}
        return v
    text = json.dumps(walk(rec), ensure_ascii=False)
    return scrub_text(text, left())[0].encode("utf-8") + b"\n"


class Sink:
    """add(key, record) keeps only new records, already compressed. Counts and dates only."""

    def __init__(self, known):
        self.known, self.zc = known, zstandard.ZstdCompressor().compressobj()
        self.chunks, self.new_keys, self.raw_bytes = [], [], 0
        self.convs, self.msgs, self.days, self.skipped, self.slow = set(), 0, set(), 0, 0
        self.note = ""  # an importer's own found / imported / unsupported line

    def add(self, key, rec):
        conv = rec["conversation"]["uuid"]
        self.convs.add(conv)
        self.msgs += 1
        m = re.match(r"\d{4}-\d{2}-\d{2}", rec["message"].get("created_at") or "")
        if m:
            self.days.add(m[0])
        if key in self.known:
            return
        try:
            line = bounded_line(rec)
        except ScrubTimeout:  # position and length only, never the text
            self.slow += 1
            print(f"mozuk import {rec['source']}: message {self.msgs} skipped ({len(rec['message']['text'])} chars), "
                  f"scrub over {LINE_BUDGET}s", file=sys.stderr)
            return
        self.known.add(key)
        self.raw_bytes += len(line)
        self.chunks.append(self.zc.compress(line))
        self.new_keys.append(key)

    def frame(self):
        return b"".join(self.chunks) + self.zc.flush()


def run_import(cfg, source, collect):
    """collect(sink) reads the other tool's files and calls sink.add / bumps sink.skipped; it raises Refused (a
    message that never quotes content) for an unknown format. Returns an exit code."""
    name = f"mozuk import {source}"
    if not enabled(cfg, source):
        print(f"{name}: refused: off by default; set [history] sources.{source} = true in the config first",
              file=sys.stderr)
        return 2
    data_dir = cfg["data_dir"]
    lock = lock_path(data_dir)
    if not _take_lock(lock):
        print(f"{name}: refused: an archive run is in progress, retry later", file=sys.stderr)
        return 1
    table, path = f"{re.sub(r'[^a-z0-9]', '_', source)}_record", archive_path(source)
    try:
        conn = open_index(data_dir)
        try:
            ensure_schema(conn)
            conn.execute(f"CREATE TABLE IF NOT EXISTS {table}(key TEXT PRIMARY KEY)")
            arch_root = data_dir / "archive"
            _recover(conn, arch_root, source)
            sink = Sink({r[0] for r in conn.execute(f"SELECT key FROM {table}")})
            try:
                collect(sink)
            except Refused as e:
                print(f"{name}: refused: {e}; nothing archived", file=sys.stderr)
                return 1
            except Exception as e:  # the type only: a parser message can quote the source
                print(f"{name}: refused: cannot read the source ({type(e).__name__}); nothing archived",
                      file=sys.stderr)
                return 1
            if sink.new_keys:
                with conn:
                    conn.execute("INSERT OR IGNORE INTO file VALUES(?,?,?,?,?,0,0,'',0,1)",
                                 (source, source, source, path, source))
                row = conn.execute("SELECT * FROM file WHERE src_path=?", (source,)).fetchone()
                _step(conn, arch_root, row, sink.frame(), row["src_bytes_done"] + sink.raw_bytes, "", time.time(),
                      also=lambda c: c.executemany(f"INSERT INTO {table} VALUES(?)", [(k,) for k in sink.new_keys]))
        finally:
            conn.close()
    finally:
        lock.unlink(missing_ok=True)
    span = f"{min(sink.days)}..{max(sink.days)}" if sink.days else "-"
    print(f"{name}: conversations={len(sink.convs)} messages={sink.msgs} new={len(sink.new_keys)} dates={span} "
          f"skipped={sink.skipped} too_slow={sink.slow}")
    if sink.note:
        print(f"{name}: {sink.note}")
    from mozuk.history import unreviewed
    print(f"{name}: review: {unreviewed(data_dir, source, sink.convs)} of {len(sink.convs)} chats not reviewed "
          "(kept out of search until reviewed); run: mozuk history classify")
    return 0


__all__ = ["Refused", "Sink", "_key", "enabled", "record", "run_import"]
