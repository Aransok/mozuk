# SPDX-License-Identifier: AGPL-3.0-or-later
"""mozuk archive --rescrub: apply today's rules to what is already archived. Dry run unless apply=True."""
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import zstandard

from mozuk.archive import BINARY_SUFFIXES, Scrubber, _decode, _hook, _recover, clean_whole, ensure_schema, take_writer
from mozuk.hook import _take_lock, lock_path
from mozuk.index_db import open_index
from mozuk.scrub import scrub_text

PENDING = "rescrub-derived.json"  # in archive/: rewritten files whose derived data is not rebuilt yet
STAMP = "scrub-rules.json"  # in archive/: the hash of the scrub rules the whole archive was last scrubbed with


def rules_hash():
    from importlib.resources import files
    return hashlib.sha256(files("mozuk.scrub").joinpath("rules.toml").read_bytes()).hexdigest()[:16]


def stamp(data_dir):
    root = Path(data_dir) / "archive"
    root.mkdir(parents=True, exist_ok=True)
    (root / STAMP).write_text(json.dumps({"rules": rules_hash()}), encoding="utf-8")


def stamped(data_dir):
    """The rules hash the archive was last fully scrubbed with, or None when there is no record."""
    try:
        return json.loads((Path(data_dir) / "archive" / STAMP).read_text("utf-8")).get("rules")
    except (OSError, ValueError, AttributeError):
        return None


_SUFFIX = re.compile(r"(\.v\d+)?\.zst$")
_NOTE = b'{"mozuk": "binary", '


def _read(p):
    data, out = p.read_bytes(), []
    while data:
        d = zstandard.ZstdDecompressor().decompressobj()
        out.append(d.decompress(data))
        if not d.eof:
            raise zstandard.ZstdError("truncated frame")
        data = d.unused_data
    return b"".join(out)


EVERY = 30  # seconds between progress lines


def _say(line):
    print(line, file=sys.stderr, flush=True)


def _clean(name, data, scrubber, tick=lambda: None):
    """(new content or None when unchanged, was binary)."""
    if name.endswith(".jsonl"):
        lines = data.split(b"\n")
        out = []
        for x in lines:
            tick()
            out.append(scrubber(x.decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape") if x else x)
        new = b"\n".join(out)
        return (None if new == data else new), False
    if data.startswith(_NOTE):
        return None, False
    new, kind = clean_whole(name, data, [scrubber])
    return (None if new == data else new), kind == "binary"


def _unsafe(name, data):
    """Stored raw by the old archiver: binary content, or text that is not UTF-8."""
    if data.startswith(_NOTE):
        return False
    if Path(name).suffix.lower() in BINARY_SUFFIXES or _decode(data) is None:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def run(data_dir, apply=False, level=3, progress=_say, every=EVERY, only_unsafe=False):
    """only_unsafe: only binary and non-UTF-8 files; session .jsonl files are not even read."""
    root = Path(data_dir) / "archive"
    rep = {"files": 0, "binary": 0, "text": 0, "secrets": {}, "secrets_in_binary": {}, "unreadable": 0, "paths": [],
           "skipped": 0, "non_utf8": 0, "bytes_old": 0, "bytes_new": 0}
    lock = lock_path(Path(data_dir))
    if apply and not _take_lock(lock):
        raise RuntimeError("an archive run is in progress; try again in a minute")
    writer = take_writer(data_dir) if apply else None
    if apply and writer is None:
        lock.unlink(missing_ok=True)
        raise RuntimeError("an archive run is in progress; try again in a minute")
    conn = open_index(data_dir)
    try:
        ensure_schema(conn)
        if apply:
            _recover(conn, root)
        zc = zstandard.ZstdCompressor(level=level)
        scrubber = Scrubber()
        files, read, said = sorted(root.rglob("*.zst")), 0, time.monotonic()

        def tick():
            nonlocal said
            if time.monotonic() - said >= every:
                said = time.monotonic()
                progress(f"rescrub: {rep['files']}/{len(files)} files, {read >> 20} MB unpacked, "
                         f"current {p.relative_to(root).as_posix()}")

        for p in files:
            rep["files"] += 1
            tick()
            name = _SUFFIX.sub("", p.name)
            if only_unsafe and name.endswith(".jsonl"):
                rep["skipped"] += 1
                continue
            try:
                data = _read(p)
            except (OSError, zstandard.ZstdError):
                rep["unreadable"] += 1
                continue
            read += len(data)
            if only_unsafe and not _unsafe(name, data):
                rep["skipped"] += 1
                continue
            new, binary = _clean(name, data, scrubber, tick)
            if new is None:
                continue
            if not binary and not name.endswith(".jsonl") and _unsafe(name, data):
                rep["non_utf8"] += 1
            frame = zc.compress(new)
            rep["bytes_old"] += p.stat().st_size
            rep["bytes_new"] += len(frame)
            rep["binary" if binary else "text"] += 1
            rep["paths"].append(p.relative_to(root).as_posix())
            if binary:
                for k, v in scrub_text(data.decode("latin-1"))[1].items():
                    rep["secrets_in_binary"][k] = rep["secrets_in_binary"].get(k, 0) + v
            if apply:
                _remember(root, rep["paths"][-1])  # before the swap: a stopped run still cleans up next time
                tmp = p.with_name(p.name + ".rescrub")
                with open(tmp, "wb") as f:
                    f.write(frame)
                    f.flush()
                    os.fsync(f.fileno())
                with conn:  # index first: _recover finishes the swap if we stop before it
                    conn.execute("UPDATE file SET archive_bytes=? WHERE archive_path=?",
                                 (len(frame), rep["paths"][-1]))
                _hook("rescrub_before_replace")
                os.replace(tmp, p)
        rep["secrets"] = dict(scrubber.counts)
        if apply and not only_unsafe and not rep["unreadable"]:
            stamp(data_dir)  # every file now follows today's rules
    finally:
        conn.close()
        if apply:
            writer.close()
            lock.unlink(missing_ok=True)
    return rep


def _pending(root):
    try:
        return set(json.loads((root / PENDING).read_text("utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def _remember(root, rel):
    (root / PENDING).write_text(json.dumps(sorted(_pending(root) | {rel})), encoding="utf-8")


def clean_derived(cfg):
    """What was built from a rewritten file still holds the old text: rebuild the parsed sessions and the search index,
    drop those sessions' summaries (a summary words a value its own way, so no rule finds it there) and VACUUM, so the
    old pages leave the database files. Returns the number of summaries dropped, or None when there is nothing to do."""
    from mozuk import history_index, ram
    from mozuk.forge.parse import brain_path, parse_with_config
    data = Path(cfg["data_dir"])
    root = data / "archive"
    paths = _pending(root)
    if not paths:
        return None
    index, brain, dropped = history_index.index_file(data), brain_path(data), 0
    if index.exists():
        conn = history_index.open_db(data)
        try:
            docs = {(r[0], r[1]) for r in conn.execute("SELECT DISTINCT source, doc_id, archive_path FROM chunk")
                    if any(str(r[2]).replace("\\", "/").endswith(x) for x in paths)}
            with conn:
                for source, doc_id in docs:
                    for r in conn.execute("SELECT rowid, id, text, project FROM chunk WHERE role='summary' AND "
                                          "source=? AND doc_id=?", (source, doc_id)).fetchall():
                        conn.execute("INSERT INTO chunk_fts(chunk_fts, rowid, text, project) VALUES('delete',?,?,?)",
                                     (r["rowid"], r["text"], r["project"]))
                        conn.execute("DELETE FROM chunk WHERE id=?", (r["id"],))
                        conn.execute("DELETE FROM vec WHERE id=?", (r["id"],))
                    dropped += conn.execute("DELETE FROM summary WHERE key=?", (f"{source}:{doc_id}",)).rowcount
        finally:
            conn.close()
    if brain.exists() or index.exists():
        parse_with_config(cfg)
    if index.exists():
        history_index.sync(cfg, min_free=ram.INDEX_FLOOR)
    for db in (index, brain):
        if db.exists():
            conn = sqlite3.connect(db, timeout=60)
            try:
                if db == index:
                    conn.execute("INSERT INTO chunk_fts(chunk_fts) VALUES('optimize')")
                    conn.commit()
                conn.execute("VACUUM")
                if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise sqlite3.OperationalError("database is in use")
            finally:
                conn.close()
    (root / PENDING).unlink()
    return dropped
