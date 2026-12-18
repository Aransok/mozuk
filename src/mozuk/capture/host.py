# SPDX-License-Identifier: AGPL-3.0-or-later
"""`mozuk capture-host`: the Chrome native messaging host (com.mozuk.capture).

Framing (Chrome native messaging): each message is a 4-byte little-endian length, then that many bytes of UTF-8 JSON,
on stdin; replies go the same way on stdout. Chrome starts the host with the extension's origin as an argument (and on
Windows --parent-window=...); both are ignored.

The host trusts nothing from the page. It never runs, imports or evaluates page text; it accepts only the three exact
message shapes below, and a frame over MAX_FRAME bytes is read to the end and dropped without parsing. A rejected
message is logged by reason and message type only, never content, in <data>/capture/host.log.

  {"v": 1, "type": "ping"}
  {"v": 1, "type": "capture", "chat": {"id", "kind": "chat"|"code", "title"}, "count": N,
   "messages": [{"index", "role": "user"|"assistant", "text", "time": str|null, "id"?, "source"?: "api"|"page"}, ...]}
  {"v": 1, "type": "backfill", "chat": {...as capture}, "count": N,
   "entries": [{"id", "sender": "human"|"assistant", "index", "time", "fp", "head", "size"}, ...]}   (no text)
  {"v": 1, "type": "forget", "chat_id": "..."}
  {"v": 1, "type": "layout", "state": "ok"|"broken", "selector": "assistantText", "file": "selectors.js"}
  {"v": 1, "type": "apistate", "state": "ok"|"fallback", "reason"?: "http"|"timeout"|"shape", "ms"?: 0..600000}   (reason: fallback only; ms: ok only, the list request time)
"""
import contextlib
import json
import os
import re
import struct
import sys
from datetime import datetime, timezone

MAX_FRAME = 1 << 20  # bytes of JSON per message; the extension splits a chat into batches under this
MAX_MESSAGES = 1000  # per batch
MAX_COUNT = 20000  # messages in one chat
MAX_TEXT = 700_000  # characters of one message (the extension cuts longer text first)
MAX_TITLE = 300
ID = re.compile(r"[A-Za-z0-9_-]{6,100}")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}[T ][0-9:.+\-Z]{0,40}")
TYPES = ("ping", "capture", "forget", "layout", "apistate", "backfill")
SHAPES = {"ping": {"v", "type"}, "capture": {"v", "type", "chat", "count", "messages"}, "forget": {"v", "type", "chat_id"},
          "layout": {"v", "type", "state", "selector", "file"}, "backfill": {"v", "type", "chat", "count", "entries"}}
MAX_ENTRIES = 5000  # list entries in one backfill message
FP = re.compile(r"[0-9a-f]{16}")


class Oversize(Exception):
    pass


def read_frame(stream):
    """The next message's bytes; None at a clean end of input. Oversize when it is over MAX_FRAME (already skipped)."""
    head = stream.read(4)
    if not head:
        return None
    if len(head) < 4:
        raise EOFError("truncated length")
    (n,) = struct.unpack("<I", head)
    if n > MAX_FRAME:
        left = n
        while left:
            got = stream.read(min(left, 1 << 16))
            if not got:
                raise EOFError("truncated frame")
            left -= len(got)
        raise Oversize
    data = stream.read(n)
    if len(data) < n:
        raise EOFError("truncated frame")
    return data


def write_frame(stream, obj):
    data = json.dumps(obj, ensure_ascii=True).encode("utf-8")
    stream.write(struct.pack("<I", len(data)) + data)
    stream.flush()


def _int(v, lo, hi):
    return type(v) is int and lo <= v <= hi  # bool is not an int here


def _str(v, lo, hi):
    return isinstance(v, str) and lo <= len(v) <= hi


def validate(obj):
    """None when obj is exactly one of the accepted shapes, else a short reason (never content)."""
    if not isinstance(obj, dict):
        return "not-object"
    kind = obj.get("type")
    if kind not in TYPES:
        return "unknown-type"
    if set(obj) != SHAPES.get(kind, {"v", "type", "state"} | ({"reason", "ms"} & set(obj))):  # apistate: reason and ms are optional
        return "keys"
    if not _int(obj["v"], 1, 1):
        return "version"
    if kind == "forget":
        return None if _str(obj["chat_id"], 6, 100) and ID.fullmatch(obj["chat_id"]) else "chat-id"
    if kind == "layout":
        from mozuk.capture import layout
        ok = obj["state"] in layout.STATES and obj["selector"] == layout.SELECTOR and obj["file"] == layout.FILE
        return None if ok else "layout"
    if kind == "apistate":
        from mozuk.capture import layout
        if obj["state"] == "ok":
            return None if "reason" not in obj and ("ms" not in obj or _int(obj["ms"], 0, 600000)) else "apistate"
        return None if obj["state"] == "fallback" and "ms" not in obj and obj.get("reason") in layout.API_REASONS else "apistate"
    if kind == "ping":
        return None
    chat = obj["chat"]
    if not isinstance(chat, dict) or set(chat) != {"id", "kind", "title"}:
        return "chat"
    if not (_str(chat["id"], 6, 100) and ID.fullmatch(chat["id"])):
        return "chat-id"
    if chat["kind"] not in ("chat", "code") or not _str(chat["title"], 0, MAX_TITLE):
        return "chat"
    if not _int(obj["count"], 1, MAX_COUNT):
        return "count"
    if kind == "backfill":
        return _entries(obj["entries"])
    msgs = obj["messages"]
    if not isinstance(msgs, list) or not 1 <= len(msgs) <= MAX_MESSAGES:
        return "messages"
    for m in msgs:
        if not isinstance(m, dict) or set(m) - {"id", "source"} != {"index", "role", "text", "time"}:
            return "message"
        if m.get("id") is not None and not (_str(m["id"], 6, 100) and ID.fullmatch(m["id"])):
            return "message-id"
        if m.get("source", "page") not in ("api", "page"):
            return "message-source"
        # claude.ai's own index can pass count - 1 (gaps from edited or deleted turns); the page index cannot
        top = MAX_COUNT if m.get("source") == "api" else obj["count"] - 1
        if not _int(m["index"], 0, top) or m["role"] not in ("user", "assistant"):
            return "message"
        if not _str(m["text"], 1, MAX_TEXT):
            return "text"
        if m["time"] is not None and not (_str(m["time"], 10, 64) and TIME.fullmatch(m["time"])):
            return "time"
    return None


def _entries(entries):
    """A backfill list: only fingerprints and claude.ai's own id, sender, index and time. Never text."""
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ENTRIES:
        return "entries"
    for e in entries:
        if not isinstance(e, dict) or set(e) != {"id", "sender", "index", "time", "fp", "head", "size"}:
            return "entry"
        ok = (_str(e["id"], 6, 100) and ID.fullmatch(e["id"]) and e["sender"] in ("human", "assistant")
              and _int(e["index"], 0, MAX_COUNT) and _str(e["time"], 10, 64) and TIME.fullmatch(e["time"])
              and _str(e["fp"], 16, 16) and FP.fullmatch(e["fp"]) and _str(e["head"], 16, 16) and FP.fullmatch(e["head"])
              and _int(e["size"], 1, MAX_TEXT))
        if not ok:
            return "entry"
    return None


def log(data_dir, line):
    from mozuk import capture
    p = capture.state_dir(data_dir) / "host.log"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {line}\n")
    except OSError:
        pass


def handle(cfg, raw):
    """One message's bytes -> the reply. Every failure is a reply, never an exception out of here."""
    data_dir = cfg["data_dir"]
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        log(data_dir, "rejected reason=json type=-")
        return {"ok": False, "error": "json"}
    reason = validate(obj)
    kind = obj.get("type") if isinstance(obj, dict) and obj.get("type") in TYPES else "-"
    if reason:
        log(data_dir, f"rejected reason={reason} type={kind}")
        return {"ok": False, "error": reason}
    if kind == "ping":
        return {"ok": True, "type": "ping"}
    from mozuk.capture import layout, store
    try:
        if kind == "apistate":
            if layout.save_api(cfg, obj) or "ms" in obj:  # one line per change, plus the list time; never per message
                log(data_dir, "apistate " + " ".join(f"{k}={obj[k]}" for k in ("state", "reason", "ms") if k in obj))
            return {"ok": True, "type": kind}
        if kind == "capture":
            reply = store.save(cfg, obj)
        elif kind == "backfill":
            reply = store.backfill(cfg, obj)
        elif kind == "layout":
            reply = layout.save(cfg, obj)
        else:
            reply = store.forget(cfg, obj["chat_id"])
    except Exception as e:  # the type only: a message could quote the page
        log(data_dir, f"failed type={kind} error={type(e).__name__}")
        return {"ok": False, "error": "internal"}
    log(data_dir, f"{kind} " + " ".join(f"{k}={v}" for k, v in reply.items() if k != "ok" and isinstance(v, (int, str))))
    return {**reply, "type": kind}


def serve(cfg, stdin, stdout):
    """Answer every message until the input ends. Returns the exit code."""
    while True:
        try:
            raw = read_frame(stdin)
        except Oversize:
            log(cfg["data_dir"], "rejected reason=oversize type=-")
            write_frame(stdout, {"ok": False, "error": "oversize"})
            continue
        except EOFError:
            log(cfg["data_dir"], "rejected reason=truncated type=-")
            return 1
        if raw is None:
            return 0
        write_frame(stdout, handle(cfg, raw))


def main(argv=None):
    """Entry for `mozuk capture-host`: nothing but frames may reach stdout, so print() goes to stderr meanwhile."""
    from mozuk.config import load_config
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    out = sys.stdout.buffer
    with contextlib.redirect_stdout(sys.stderr):
        return serve(load_config(), sys.stdin.buffer, out)
