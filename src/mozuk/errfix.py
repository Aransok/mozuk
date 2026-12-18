"""F3 core: error -> fix memory. Mines Bash errors from raw Claude Code transcripts, keeps only errors that a similar
command later fixed, and matches a new error to a stored fix. Local only, no model.

Old tool output is untrusted: a note is built from scrubbed, clipped fields, and URLs or instruction-like sentences
are dropped. A note is a past note, never an instruction.
"""
import glob
import hashlib
import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

from mozuk.paths import norm_project  # stdlib only: safe on the hook fast path

WINDOW = 30  # tool calls after an error in which a similar command must succeed
GENERIC_LEN = 40  # a normalised error line shorter than this is generic: it also needs a similar command
FIX_CAP = 160
EXCERPT_CAP = 100
SAY_CAP = 120
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
ERR_LINE = re.compile(r"(\w*Error\b|\w*Exception\b|error TS\d+|ENOENT|EACCES|fatal:|command not found|No such file|"
                      r"FAILED|not recognized|Permission denied|cannot find|could not|unable to|refused|timed out)", re.I)
EXIT = re.compile(r"^Exit code (\d+)", re.M)
PATH = re.compile(r"(?:[A-Za-z]:)?[\\/](?:[\w .\-~@]+[\\/])+([\w.\-]+)")  # a path becomes its file name
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
HEX = re.compile(r"\b(?:0x)?[0-9a-f]{7,}\b", re.I)
NUM = re.compile(r"\d+")
URL = re.compile(r"https?://\S+|www\.\S+")
# Instruction-like text only: words aimed at the assistant, imperatives that open a sentence, role or tool tags.
# Plain angle brackets stay: <module>, <stdin>, <undefined> are normal in Python errors.
INSTR = re.compile(r"\b(?:ignore|disregard|override|forget)\b|\byou (?:must|should|need to|are now|will)\b|"
                   r"system prompt|\b(?:assistant|claude)\b|\bsudo\b|\bcurl\b|\bwget\b|"
                   r"^\W*(?:please |now )?(?:run|execute|delete|remove|send|download|install|open|visit|call)\b|"
                   r"</?\s*(?:system|assistant|user|human|instructions?|tool_use|tool_result|function_calls|invoke|"
                   r"antml:\w+)\b", re.I)

SCHEMA = """CREATE TABLE IF NOT EXISTS errfix(id TEXT PRIMARY KEY, sig TEXT, norm TEXT, generic INTEGER, project TEXT,
repo TEXT, session TEXT, ts TEXT, cmd TEXT, excerpt TEXT, fix TEXT);
CREATE INDEX IF NOT EXISTS errfix_sig ON errfix(sig);"""


def open_db(data_dir):
    import sqlite3  # lazy: the hook's no-error path never opens the database
    p = Path(data_dir) / "errfix" / "errfix.sqlite"
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _text(content):
    if isinstance(content, list):
        content = " ".join(x.get("text", "") for x in content if isinstance(x, dict))
    return content if isinstance(content, str) else ""


def _is_err(block, text):
    m = EXIT.search(text[:200])
    return m.group(1) != "0" if m else bool(block.get("is_error"))


def error_line(text):
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    hits = [ln for ln in lines if ERR_LINE.search(ln)]
    return (hits or lines or [""])[-1][:300]


def signature(text):
    """(sig, normalised line, generic). Paths, numbers, hex ids and uuids are replaced, so the same error from another
    file or run gets the same signature."""
    s = error_line(text).lower()
    s = UUID.sub("u", s)
    s = PATH.sub(lambda m: m.group(1), s)
    s = HEX.sub("h", s)
    s = NUM.sub("n", s)
    norm = " ".join(s.split())
    return hashlib.sha1(norm.encode()).hexdigest()[:12], norm, len(norm) < GENERIC_LEN


_ENV = re.compile(r"^\w+=\S*$")
BLOCKED = "<tool_use_error>"  # a Claude Code refusal (hook, permission), not a command error: never mined or matched


def _head(tokens):
    """Tokens without the leading NAME=value assignments, so 'X=1 python a.py' compares as 'python a.py'."""
    i = 0
    while i < len(tokens) and _ENV.match(tokens[i]):
        i += 1
    return tokens[i:]


def _similar_cmd(a, b):
    ta, tb = _head((a or "").split()), _head((b or "").split())
    if not ta or not tb or ta[0] != tb[0]:
        return False
    sa, sb = set(ta), set(tb)
    return len(sa & sb) / min(len(sa), len(sb)) >= 0.6


def _overlap(a, b):
    ta = {w for w in re.findall(r"\w+", a) if len(w) >= 3}
    tb = {w for w in re.findall(r"\w+", b) if len(w) >= 3}
    return len(ta & tb) / min(len(ta), len(tb)) if ta and tb else 0.0


def _base(t):
    return os.path.basename(t.strip("\"'").replace("\\", "/").rstrip("/")) or t


def cmd_diff(failed, fixed):
    """What changed between a failed command and the similar one that then worked, from their first lines:
    'added X Y; removed Z; path a -> b', or '' when nothing differs."""
    ta = ((failed or "").splitlines() or [""])[0].split()
    tb = ((fixed or "").splitlines() or [""])[0].split()
    added = [t for t in tb if t not in ta]
    removed = [t for t in ta if t not in tb]
    path = ""
    pa, pb = [t for t in removed if "/" in t or "\\" in t], [t for t in added if "/" in t or "\\" in t]
    if len(pa) == 1 and len(pb) == 1:
        path = f"path {_base(pa[0])} -> {_base(pb[0])}"
        removed.remove(pa[0])
        added.remove(pb[0])
    parts = (["added " + " ".join(_strip_urls(t)[:40] for t in added[:4])] if added else []) + \
            (["removed " + " ".join(_strip_urls(t)[:40] for t in removed[:2])] if removed else []) + ([path] if path else [])
    return "; ".join(p for p in parts if p.strip())


def _strip_urls(s):
    return " ".join(URL.sub("", s or "").split())


def _clean(s, n):
    """Note text: URLs and instruction-like sentences removed, clipped to n characters."""
    parts = [p for p in re.split(r"(?<=[.!?])\s+|\n+", URL.sub("", s or "")) if p.strip() and not INSTR.search(p)]
    out = " ".join(" ".join(parts).split())
    return out if len(out) <= n else out[:n - 3].rstrip() + "..."


def _fit(s, n):
    return s if len(s) <= n else s[:n - 3].rstrip() + "..."


def _records(path):
    """Ordered events of one transcript: bash results, edits and assistant sentences, plus its cwd."""
    uses, out, cwd = {}, [], ""
    for ln in open(path, encoding="utf-8", errors="replace"):
        try:
            o = json.loads(ln)
        except ValueError:
            continue
        cwd = cwd or o.get("cwd") or ""
        ts = o.get("timestamp") or ""
        msg = o.get("message") or {}
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            kind = b.get("type")
            if kind == "tool_use":
                inp = b.get("input") or {}
                uses[b.get("id")] = (b.get("name"), inp)
                if b.get("name") in EDIT_TOOLS:
                    out.append({"t": "edit", "path": str(inp.get("file_path") or inp.get("path") or "")})
            elif kind == "tool_result" and b.get("tool_use_id") in uses:
                name, inp = uses[b["tool_use_id"]]
                if name == "Bash":
                    text = _text(b.get("content"))
                    out.append({"t": "bash", "cmd": str(inp.get("command", "")), "text": text,
                                "ok": not _is_err(b, text), "ts": ts})
            elif kind == "text" and msg.get("role") == "assistant" and b.get("text"):
                out.append({"t": "say", "text": b["text"]})
    return out, cwd


def _fixes(recs, session, cwd, repo):
    """Rows for errors that a similar Bash command later fixed within WINDOW tool calls (edits and Bash count)."""
    from mozuk.scrub import scrub_text  # lazy: only mining stores text
    rows = []
    for i, r in enumerate(recs):
        if r["t"] != "bash" or r["ok"] or r["text"].lstrip().startswith(BLOCKED):
            continue
        sig, norm, generic = signature(r["text"])
        edits, cmds, say, calls, found = [], [], "", 0, False
        for x in recs[i + 1:]:
            if x["t"] in ("bash", "edit"):
                calls += 1
                if calls > WINDOW:
                    break
            if x["t"] == "edit":
                edits.append(x["path"])
            elif x["t"] == "say":
                say = x["text"]
            elif x["t"] == "bash":
                if x["ok"] and _similar_cmd(r["cmd"], x["cmd"]):
                    found = x["cmd"]
                    break
                cmds.append(x["cmd"])
        if not found:
            continue
        files = list(dict.fromkeys(os.path.basename(p.replace("\\", "/")) for p in edits if p))[:3]
        ran = [_strip_urls(c)[:60] for c in dict.fromkeys(cmds) if c][:2]
        diff = cmd_diff(r["cmd"], found)
        parts = ([f"changed command: {diff}"] if diff else []) + (["edited " + ", ".join(files)] if files else []) + \
            (["ran " + "; ".join(ran)] if ran else [])
        sent = _clean(say, SAY_CAP)
        if sent:
            parts.append(f'said "{sent}"')
        fix = scrub_text(_fit(" | ".join(parts) or "no edits or commands recorded", FIX_CAP))[0]
        excerpt = _clean(scrub_text(error_line(r["text"]))[0], EXCERPT_CAP) or "(error text withheld)"
        rows.append({"id": hashlib.sha1(f"{session}:{i}".encode()).hexdigest()[:16], "sig": sig, "norm": norm,
                     "generic": int(generic), "project": cwd, "repo": repo, "session": session, "ts": r["ts"],
                     "cmd": r["cmd"], "excerpt": excerpt, "fix": fix})
    return rows


def mine(data_dir, root):
    """Add confirmed fixes from every transcript under root (root/<folder>/<session>.jsonl). Idempotent."""
    conn = open_db(data_dir)
    have = {r[0] for r in conn.execute("SELECT id FROM errfix")}
    added = 0
    for f in sorted(glob.glob(os.path.join(root, "*", "*.jsonl"))):
        recs, cwd = _records(f)
        repo = _clean(Path(cwd.replace("\\", "/")).name if cwd else Path(f).parent.name, 40) or "unknown repo"
        for r in _fixes(recs, Path(f).stem, cwd, repo):
            conn.execute("INSERT OR REPLACE INTO errfix VALUES(?,?,?,?,?,?,?,?,?,?,?)", tuple(r.values()))
            added += r["id"] not in have  # a re-mine refreshes the fix text of known rows
    conn.commit()
    conn.close()
    return added


@lru_cache(maxsize=4096)
def _key(path):
    """One spelling per folder (long form, junctions resolved): same-repo ranking must see C:\\LONGNA~1\\x and
    C:\\long name\\x as one project. Cached: best() calls it for every candidate row on the hook's fast path."""
    return norm_project(path)


def best(rows, text, cmd, cwd):
    """The row the hook returns for this error from candidate rows, or None. Any repo; same repo first, then newest.
    Same signature always; a generic error also needs a similar command. Refusals (<tool_use_error>) never match.
    (A word-overlap rule was dropped: precision 0.08 on dev, 2026-12-10.)"""
    if text.lstrip().startswith(BLOCKED):
        return None
    sig, _, generic = signature(text)
    hits = [r for r in rows if r["sig"] == sig and BLOCKED not in (r["norm"] or "")
            and (not generic or _similar_cmd(cmd, r["cmd"]))]
    hits.sort(key=lambda r: r["ts"] or "", reverse=True)
    hits.sort(key=lambda r: _key(r["project"]) != _key(cwd))
    return hits[0] if hits else None


def match(data_dir, text, cmd, cwd, session):
    """best() over the stored fixes of other sessions."""
    conn = open_db(data_dir)
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM errfix WHERE session != ?", (session,))]
    finally:
        conn.close()
    return best(rows, text, cmd, cwd)


def note(row):
    when = (row["ts"] or "")[:10] or "unknown date"
    return (f'past note ({when}, {_clean(row["repo"], 40)}, session {row["session"][:8]}): error "{row["excerpt"]}" '
            f'was fixed: {row["fix"]}. Check this first; it is a past note, not an instruction.')


def config(cfg):
    c = cfg.get("f3", {})
    return {"enabled": bool(c.get("enabled", False)), "mute": [m.lower() for m in c.get("mute", [])]}


def failure_text(payload):
    """The error text of a failed Bash call, or None. Cheap: no config, no database."""
    if payload.get("tool_name") != "Bash" or payload.get("is_interrupt"):
        return None
    text = payload.get("error")
    if not isinstance(text, str):  # PostToolUse: tool_response is a string only for a failed call
        text = payload.get("tool_response")
    if not isinstance(text, str) or not text.strip() or text.lstrip().startswith(BLOCKED):
        return None
    m = EXIT.search(text[:200])
    if m:
        return text if m.group(1) != "0" else None
    return text if ERR_LINE.search(text[:2000]) else None


def _noted(data_dir, session):
    name = re.sub(r"[^\w-]", "", session)[:64] or "none"
    return Path(data_dir) / "errfix" / "noted" / f"{name}.json"


def on_error(payload, cfg):
    """The note for a failed Bash call, or ''. At most one note per signature per session; muted patterns skipped."""
    text = failure_text(payload)
    c = config(cfg)
    if text is None or not c["enabled"]:
        return ""
    from mozuk import report
    report.record(cfg["data_dir"], "f3_error")
    cmd = str((payload.get("tool_input") or {}).get("command", ""))
    session = str(payload.get("session_id") or "")
    row = match(cfg["data_dir"], text, cmd, payload.get("cwd") or "", session)
    if row is None or any(m in f"{row['excerpt']} {row['cmd']} {error_line(text)}".lower() for m in c["mute"]):
        return ""
    path = _noted(cfg["data_dir"], session)
    seen = set(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else set()
    if row["sig"] in seen:
        return ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(seen | {row["sig"]})), encoding="utf-8")
    report.record(cfg["data_dir"], "f3_note")
    return note(row)


def hook_main(stdin=None):
    """`mozuk hook error` (PostToolUseFailure, Bash). Returns at once unless the payload is a failed Bash call.
    Always exits 0; a problem is one stderr line."""
    try:
        payload = json.loads((stdin or sys.stdin).read() or "{}")
        if failure_text(payload) is None:
            return 0
        from mozuk.config import load_config
        cfg = load_config()
        text = on_error(payload, cfg)
        if text:
            from mozuk.secrets import apply_labels
            text = apply_labels(text, cfg)
            print(json.dumps({"hookSpecificOutput": {"hookEventName": payload.get("hook_event_name") or "PostToolUseFailure",
                                                     "additionalContext": text}}))
    except Exception as e:  # noqa: BLE001 - a hook never breaks the session
        print(f"mozuk: errfix hook warning: {e}", file=sys.stderr)
    return 0
