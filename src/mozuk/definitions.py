# SPDX-License-Identifier: AGPL-3.0-or-later
"""R6: snapshot agent/skill/CLAUDE.md definition files by content hash.

Definitions are scrubbed before hashing and storing. Each unique hash is stored
once; a snapshot is the set of (path, hash) at one sweep.
"""
import hashlib
import os
import time
from pathlib import Path

import zstandard

from mozuk.index_db import open_index
from mozuk.scrub import scrub_text

MAX_BYTES = 1_000_000
SKIP_DIRS = {"node_modules", ".git"}


def _walk(root):
    """Yield files under root, following links, never entering a real dir twice."""
    seen = set()
    for dirpath, dirs, files in os.walk(root, followlinks=True):
        real = os.path.realpath(dirpath)
        if real in seen:
            dirs[:] = []
            continue
        seen.add(real)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            yield Path(dirpath) / f


def collect(claude_home, project_dirs, skipped=None):
    """Return {path_str: (kind, bytes)}. Unreadable/oversized files are appended to `skipped`."""
    home = Path(claude_home)
    roots = [(home, home / "plugins")] + [(Path(p) / ".claude", None) for p in project_dirs]
    found = {}

    def add(path, kind):
        try:
            if path.stat().st_size > MAX_BYTES:
                raise OSError("too big")
            found[str(path)] = (kind, path.read_bytes())
        except OSError:
            if skipped is not None:
                skipped.append(str(path))

    for base, plugins in roots:
        for sub, kind, name in (("agents", "agent", None), ("skills", "skill", "SKILL.md")):
            d = base / sub
            if d.is_dir():
                for f in _walk(d):
                    if (f.name == name) if name else (f.parent == d and f.suffix == ".md"):
                        add(f, kind)
        if plugins and plugins.is_dir():
            for f in _walk(plugins):
                if f.name == "SKILL.md" and f.parent.parent.name == "skills":
                    add(f, "skill")
                elif f.suffix == ".md" and f.parent.name == "agents":
                    add(f, "agent")
    for p in [home / "CLAUDE.md"] + [Path(d) / n for d in project_dirs for n in ("CLAUDE.md", ".claude/CLAUDE.md")]:
        if p.is_file():
            add(p, "claude_md")
    return found


def ensure_schema(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS definition(hash TEXT PRIMARY KEY, kind TEXT, first_path TEXT, first_seen_ts REAL, bytes INTEGER);
    CREATE TABLE IF NOT EXISTS definition_snapshot(id INTEGER PRIMARY KEY, ts REAL, items_hash TEXT);
    CREATE TABLE IF NOT EXISTS definition_snapshot_item(snapshot_id INTEGER, path TEXT, hash TEXT);
    CREATE TABLE IF NOT EXISTS session_definition(session_id TEXT PRIMARY KEY, snapshot_id INTEGER);
    """)


def snapshot_definitions(data_dir, claude_home, project_dirs) -> int:
    items = {}
    for path, (kind, raw) in collect(claude_home, project_dirs).items():
        text, _ = scrub_text(raw.decode("utf-8", errors="replace"))
        items[path] = (kind, text.encode("utf-8"))
    hashes = {p: hashlib.sha256(b).hexdigest() for p, (_, b) in items.items()}
    items_hash = hashlib.sha256("".join(f"{p}\0{h}\n" for p, h in sorted(hashes.items())).encode()).hexdigest()
    conn = open_index(data_dir)
    try:
        ensure_schema(conn)
        last = conn.execute("SELECT id, items_hash FROM definition_snapshot ORDER BY id DESC LIMIT 1").fetchone()
        if last and last["items_hash"] == items_hash:
            return last["id"]
        now = time.time()
        for path, (kind, body) in items.items():
            h = hashes[path]
            out = Path(data_dir) / "archive" / "definitions" / h[:2] / f"{h}.md.zst"
            if not out.exists():
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(zstandard.ZstdCompressor().compress(body))
            conn.execute("INSERT OR IGNORE INTO definition VALUES(?,?,?,?,?)", (h, kind, path, now, len(body)))
        cur = conn.execute("INSERT INTO definition_snapshot(ts, items_hash) VALUES(?,?)", (now, items_hash))
        conn.executemany("INSERT INTO definition_snapshot_item VALUES(?,?,?)", [(cur.lastrowid, p, h) for p, h in hashes.items()])
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def link_session(data_dir, session_id, snapshot_id=None):
    conn = open_index(data_dir)
    try:
        ensure_schema(conn)
        if snapshot_id is None:
            row = conn.execute("SELECT MAX(id) FROM definition_snapshot").fetchone()
            snapshot_id = row[0]
        if snapshot_id is not None:
            conn.execute("INSERT OR IGNORE INTO session_definition VALUES(?,?)", (session_id, snapshot_id))
            conn.commit()
    finally:
        conn.close()


def definitions_for_session(data_dir, session_id):
    conn = open_index(data_dir)
    try:
        ensure_schema(conn)
        rows = conn.execute(
            "SELECT i.path, i.hash FROM session_definition s JOIN definition_snapshot_item i ON i.snapshot_id = s.snapshot_id "
            "WHERE s.session_id = ? ORDER BY i.path", (session_id,)).fetchall()
        return [(r["path"], r["hash"]) for r in rows]
    finally:
        conn.close()
