"""Cursor chat history: the global state.vscdb, opened read-only. Only two key families of cursorDiskKV are read:
composerData:<id> (conversation name) and bubbleId:<composer>:<bubble> (type 1 = user, 2 = assistant; text; createdAt).
ItemTable (settings, secret: entries, accounts) is never queried."""
import json
import os
import sqlite3
import sys
from pathlib import Path

from mozuk.claude_ai import Refused, _key
from mozuk.importers.base import record

SOURCE = "cursor"
ROLE = {1: "human", 2: "assistant"}


def db_path():
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", "")) / "Cursor"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Cursor"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "Cursor"
    return base / "User" / "globalStorage" / "state.vscdb"


def _open(path):
    p = Path(path)
    if not p.is_file():
        raise Refused("Cursor database not found")
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro&immutable=1", uri=True)


def agent_blobs(conn):
    """agentKv:blob:<hash> values that are JSON chat messages (role + content). Counted, never read into the archive:
    nothing links them to a conversation yet (specs/importers.md, agentKv findings)."""
    n = 0
    for (v,) in conn.execute("SELECT value FROM cursorDiskKV WHERE key LIKE 'agentKv:blob:%'"):
        try:
            o = json.loads(v)
        except (ValueError, TypeError):
            continue
        n += isinstance(o, dict) and o.get("role") in ("user", "assistant", "tool", "system") and "content" in o
    return n


def collect(path=None):
    def run(sink):
        conn = _open(path or db_path())
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(cursorDiskKV)")}
            if not {"key", "value"} <= cols:
                raise Refused("unsupported Cursor format (no cursorDiskKV table)")
            names, shaped = {}, set()  # shaped: composers that show signs of a real chat (a name or message headers)
            for k, v in conn.execute("SELECT key, value FROM cursorDiskKV WHERE key LIKE 'composerData:%'"):
                try:
                    o = json.loads(v)
                    names[k.split(":", 1)[1]] = o.get("name") or ""
                    if o.get("name") or o.get("fullConversationHeadersOnly"):
                        shaped.add(k.split(":", 1)[1])
                except (ValueError, AttributeError, TypeError):
                    sink.skipped += 1
            recognised = 0
            for k, v in conn.execute("SELECT key, value FROM cursorDiskKV WHERE key LIKE 'bubbleId:%'"):
                parts = k.split(":")
                try:
                    o = json.loads(v)
                    role, text = ROLE.get(o.get("type")), (o.get("text") or "").strip()
                except (ValueError, AttributeError, TypeError):
                    sink.skipped += 1
                    continue
                if len(parts) != 3 or not isinstance(o, dict) or "type" not in o:
                    sink.skipped += 1
                    continue
                recognised += 1
                if not role or not text:
                    continue  # tool and empty bubbles are most of them; not an error
                sink.add(_key(SOURCE, parts[1], parts[2]),
                         record(SOURCE, parts[1], names.get(parts[1], "") if isinstance(names.get(parts[1], ""), str) else "",
                                role, text, str(o.get("createdAt") or "")))
            if not recognised and not agent_blobs(conn):
                raise Refused("unsupported Cursor format (no bubbles in a known shape)")
            imported = {c for c in sink.convs}
            unsupported = len(shaped - imported)  # looks like a chat, no readable bubbles
            sink.note = (f"{len(names)} conversations found, {len(imported & set(names))} imported, "
                         f"{len(names) - len(imported & set(names)) - unsupported} empty (no name, no messages), "
                         f"{unsupported} unsupported format; agentKv: {agent_blobs(conn)} message blobs not read")
        finally:
            conn.close()
    return run
