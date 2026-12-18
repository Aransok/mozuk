# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge parser: archive -> <data_dir>/sessions.brain (F5 to F8).

Reads ONLY <data_dir>/archive (zstd JSONL, already scrubbed). Incremental by archive file hash,
idempotent, rebuilds a file when PARSER_VERSION or the phrase lists change. Every row carries
archive_path + 1-based line number. Unknown or broken files are marked unsupported, never raise.
"""
import hashlib
import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import zstandard

from mozuk.config import load_config
from mozuk.delegation import SPAWN_TOOLS
from mozuk.index_db import index_path
from mozuk.paths import canon

PARSER_VERSION = 7  # 7: short replies kept in ack_line (Forge G praise moments)
SCHEMA_VERSION = 2  # table layout; a different value drops and rebuilds the derived tables

# Correction phrases. Plain strings, matched word-bounded in the first 120 chars of the message.
# A leading "^" anchors the phrase to the start of the message. Overridable via config
# ("correction_phrases" = {en = [...], bg = [...]}); these are only the defaults.
DEFAULT_CORRECTION_PHRASES = {
    "en": ["^no", "^nope", "wrong", "incorrect", "that's not", "that is not", "not what i", "i said",
           "i asked", "i meant", "you broke", "it's broken", "doesn't work", "does not work",
           "didn't work", "did not work", "not working", "still failing", "still not", "still broken",
           "try again", "redo", "undo", "revert", "you forgot", "you missed", "why did you",
           "don't do", "do not do", "^stop", "^wait", "instead", "mistake"],
    "bg": ["^не", "грешно", "грешка", "неправилно", "не е това", "не това", "не така", "не работи",
           "не стана", "пак не", "счупи", "не съм казал", "казах", "имах предвид", "върни", "отмени",
           "^спри", "^чакай", "опитай пак", "пробвай пак", "вместо", "забрави",
           "^ne ", "ne e tova", "ne tova", "ne taka", "gresno", "greshno", "ne raboti", "ne stana",
           "pak ne", "kazah", "imah predvid", "vurni", "varni", "otmeni", "^spri", "^chakai",
           "opitai pak", "probvai pak", "vmesto"],
}

ACK_WORDS = {
    "en": "yes yeah yep yup y ok okay k sure go on ahead continue proceed do it sounds good lgtm thanks thank "
          "you ty great good nice perfect done next approved approve fine cool please now it that works "
          "right correct exactly go",
    "bg": "да ок окей добре давай продължи продължавай хайде супер браво благодаря мерси става точно разбира се "
          "готово следващия нататък напред може ясно и така е окей чудесно перфектно "
          "da prodalzhi prodalji prodalzhavai dobre davai hayde haide super bravo blagodarya merci stava tochno "
          "gotovo napred moje yasno",
}
_ACK = {w for s in ACK_WORDS.values() for w in s.split()}

_REMINDER = re.compile(r"<(system-reminder|ide_[a-z_]+|local-command-caveat)>.*?</\1>", re.S)
_HARNESS_START = re.compile(
    r"^(<(task-notification|command-name|command-message|command-args|local-command-stdout|"
    r"local-command-stderr|agent-message|bash-input|bash-stdout|bash-stderr|user-prompt-submit-hook|"
    r"system-reminder)\b|\[Subagent hand-?back\]|This session is being continued from a previous conversation|"
    r"\[Request interrupted|Caveat: The messages below|\w+(:\w+)? hook (additional context|success|error)|"
    r"Base directory for this skill)", re.I)

KNOWN_TYPES = {"user", "assistant", "system", "summary", "attachment", "last-prompt", "mode",
               "queue-operation", "file-history-snapshot", "progress", "api-request-shape",
               "api-request-blob", "custom-title", "agent-name", "pr-link", "ai-title", "permission-mode",
               "content-replacement", "worktree-state", "tag"}

_WRAP = re.compile(r"^<(pasted_content|browser_instruction)\b[^>]*>", re.I)
# the browser extension's own instructions, sent as a text block next to what the user typed
_CHROME = re.compile(r"<browser_instruction\b[^>]*>\s*# Claude in Chrome browser automation.*?(?:</browser_instruction>|\Z)", re.S)
_CODE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.S)

# Outcome signals (F9). Matched on Bash commands; results decide success.
_COMMIT = re.compile(r"\bgit\s+(?:-\S+\s+)*commit\b")
_ROLLBACK = re.compile(r"\bgit\s+(?:revert\b|reset\s+--hard\b|checkout\s+--(?=\s|$))")
_TEST_CMD = re.compile(r"\b(?:pytest|py\.test|vitest|npm\s+(?:run\s+)?test|npm\s+t|cargo\s+test|go\s+test)\b")
_TEST_FAIL = re.compile(r"\b[1-9]\d*\s+(?:failed|errors?)\b|\bFAILED\b|^FAIL\b|^--- FAIL", re.M)
_TEST_PASS = re.compile(r"\b\d+\s+passed\b|test result: ok|^ok\s", re.M)

# Decisions (F10): phrase tiers, best first. Hedged sentences drop one tier.
_DECISION_RX = [re.compile(p) for p in (
    r"\bdecided to\b|\bwe(?:'ll| will) use\b|решихме|ще използваме|избирам",
    r"\bgoing with\b|\b(?:i|we)(?:'ll| will) go with\b|отиваме с|да ползваме",
    r"\blet(?:'s| us) use\b")]
_HEDGE = re.compile(r"\?|\b(?:maybe|perhaps|if|should|could|unless)\b|може би|дали|ако")
# Text that shows a phrase without saying it: quotes, quoted lines, table rows and headings (code is _CODE).
_SHOWN = re.compile(r'"[^"\n]*"|\u201c[^\u201d\n]*\u201d|\u201e[^\u201c\u201d\n]*[\u201c\u201d]|\u00ab[^\u00bb\n]*\u00bb'
                    r"|^[ \t]*(?:>|\||#{1,6}[ \t]).*", re.M)
_TILDE = re.compile(r"~~~.*?(?:~~~|\Z)", re.S)
# In a user message a heading starts a pasted document: skipped up to the end of its paste, else of the message.
_PASTED_DOC = re.compile(r"^[ \t]*#{1,6}[ \t].*?(?=</pasted_content|\Z)", re.M | re.S)

_MAIN = re.compile(r"^(?P<sid>.+)\.jsonl(\.v(?P<v>\d+))?\.zst$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS file_state(
    archive_path TEXT PRIMARY KEY, sha256 TEXT, status TEXT, reason TEXT,
    parser_version INTEGER, config_sig TEXT);
CREATE TABLE IF NOT EXISTS session(
    session_id TEXT, archive_path TEXT PRIMARY KEY, project TEXT, started TEXT, ended TEXT,
    n_lines INTEGER, bad_lines INTEGER, n_requests INTEGER, n_corrections INTEGER, parser_version INTEGER,
    automation INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS request(
    id INTEGER PRIMARY KEY, session_id TEXT, archive_path TEXT, line INTEGER, ts TEXT, text TEXT,
    lang TEXT, is_correction INTEGER, wrapped TEXT);
CREATE TABLE IF NOT EXISTS correction(
    id INTEGER PRIMARY KEY, session_id TEXT, archive_path TEXT, line INTEGER, ts TEXT, text TEXT,
    lang TEXT, phrase TEXT, prev_assistant_line INTEGER);
CREATE TABLE IF NOT EXISTS outcome_signal(
    id INTEGER PRIMARY KEY, session_id TEXT, archive_path TEXT, line INTEGER, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS ack_line(
    id INTEGER PRIMARY KEY, session_id TEXT, archive_path TEXT, line INTEGER, ts TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS decision(
    id INTEGER PRIMARY KEY, session_id TEXT, archive_path TEXT, line INTEGER, speaker TEXT,
    confidence TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS delegation(
    id INTEGER PRIMARY KEY, session_id TEXT, archive_path TEXT, line INTEGER, tool_use_id TEXT,
    agent_type TEXT, model TEXT, prompt_sha256 TEXT, prompt_path TEXT, tools TEXT, tokens_in INTEGER,
    tokens_out INTEGER, duration_s REAL, result_kind TEXT, notif_status TEXT, report_use TEXT);
"""


@dataclass
class ParseReport:
    parsed: int = 0            # files (re)parsed this run
    unchanged: int = 0
    removed: int = 0           # stale rows pruned (superseded or vanished archive files)
    sessions: int = 0          # totals in the db after the run
    requests: int = 0
    corrections: int = 0
    signals: int = 0
    decisions: int = 0
    delegations: int = 0
    zero_request_sessions: int = 0
    unsupported: dict = field(default_factory=dict)   # reason -> count (db totals)
    bad_lines: int = 0         # this run
    unknown_types: dict = field(default_factory=dict)  # this run
    seconds: float = 0.0


def brain_path(data_dir) -> Path:
    return Path(data_dir) / "sessions.brain"


def lang_of(text):
    """bg at 30% Cyrillic letters or more, en under 5%, mixed between. Code is ignored unless it is all there is."""
    def share(t):
        letters = [c for c in t if c.isalpha()]
        return sum("\u0400" <= c <= "\u04ff" for c in letters) / len(letters) if letters else None
    r = share(_CODE.sub(" ", text))
    r = share(text) if r is None else r
    return "en" if r is None or r < 0.05 else "bg" if r >= 0.3 else "mixed"


def unwrap(text):
    """(inner text, wrapper tag or None) for a request wrapped in <pasted_content> or <browser_instruction>."""
    m = _WRAP.match(text)
    if not m:
        return text, None
    tag = m[1].lower()
    return re.sub(rf"</{tag}\s*>", "", text[m.end():], flags=re.I).strip(), tag


def _compile(phrases):
    out = []
    for lang, items in sorted(phrases.items()):
        for p in items:
            anchored = p.startswith("^")
            core = re.escape(p.lstrip("^").lower()).replace(r"\ ", " ")
            pat = (r"^" if anchored else r"(?<!\w)") + core + (r"(?!\w)" if not core.endswith(" ") else "")
            out.append((p, re.compile(pat)))
    return out


def _sig(phrases):
    return hashlib.sha256(json.dumps(phrases, sort_keys=True, ensure_ascii=True).encode()).hexdigest()[:16]


def is_ack(text):
    words = re.findall(r"[^\W_]+(?:'[^\W_]+)?", text.lower())
    return not words or (len(words) <= 5 and all(w in _ACK for w in words))


def _clean(t):
    """Text of one content string without harness blocks, or "" when it is harness/empty."""
    t = _CHROME.sub("", _REMINDER.sub("", t)).strip()
    return "" if _HARNESS_START.match(t) else t


def user_request_text(obj):
    """Real user text of a user line, or None when the line is not a candidate request."""
    if obj.get("isMeta") or obj.get("isSidechain") or obj.get("agentId") or obj.get("isCompactSummary") \
            or obj.get("toolUseResult") is not None or obj.get("sourceToolUseID"):
        return None
    origin = obj.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    # a program sent it: another origin, or an SDK prompt nobody is named for (scripted claude -p)
    if kind not in (None, "human") or (kind is None and obj.get("promptSource") == "sdk"):
        return None
    msg = obj.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, str):
        parts = [content]
    elif isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        parts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
    else:
        return None
    parts = [_clean(p) for p in parts]
    text = "\n".join(p for p in parts if p).strip()
    return text or None


def _assistant_has_content(obj):
    msg = obj.get("message")
    c = msg.get("content") if isinstance(msg, dict) else None
    return bool(c) if isinstance(c, (list, str)) else False


def _read(path):
    """All frames decompressed; a truncated last frame raises (the stream reader would hide it)."""
    data, out = Path(path).read_bytes(), []
    while data:
        d = zstandard.ZstdDecompressor().decompressobj()
        out.append(d.decompress(data))
        if not d.eof:
            raise zstandard.ZstdError("truncated frame")
        data = d.unused_data
    return b"".join(out).decode("utf-8", "surrogateescape").split(chr(10))


def _blocks(obj):
    msg = obj.get("message")
    c = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(c, str):
        return [{"type": "text", "text": c}]
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []


def _result_text(b):
    c = b.get("content")
    if isinstance(c, list):
        return "\n".join(x.get("text", "") for x in c if isinstance(x, dict) and isinstance(x.get("text"), str))
    return c if isinstance(c, str) else ""


def _toks(s):
    return {w for w in re.findall(r"\w+", s.lower()) if len(w) >= 3}


def _similar(a, b):
    i = len(a & b)
    return i >= 2 and i / min(len(a), len(b)) >= 0.5


def _decisions(line, speaker, text):
    """[(line, speaker, confidence, sentence)]; one per sentence, best phrase tier wins."""
    out = []
    text = text.replace("\u2019", "'")
    mask = text
    for rx in (_CODE, _TILDE, *((_PASTED_DOC,) if speaker == "user" else ()), _SHOWN):
        mask = rx.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), mask)  # same length, so offsets still match
    cuts = [m.span() for m in re.finditer(r"(?<=[.!?])\s+|\n+", text)]
    for a, b in zip([0] + [c[1] for c in cuts], [c[0] for c in cuts] + [len(text)]):
        seg, low = text[a:b], mask[a:b].lower()
        tier = next((i for i, rx in enumerate(_DECISION_RX) if rx.search(low)), None)
        if tier is None:
            continue
        if _HEDGE.search(low):
            tier = min(tier + 1, 2)
        out.append((line, speaker, ("high", "medium", "low")[tier], seg.strip()[:300]))
    return out


@dataclass
class _Ev:
    """Per-file evidence for outcome signals, decisions and delegations."""
    signals: dict = field(default_factory=dict)    # kind -> (line, detail)
    decisions: list = field(default_factory=list)
    acks: list = field(default_factory=list)       # (line, ts, text) of short replies; not requests, not scored
    spawns: list = field(default_factory=list)     # (line, tool_use_id, agent_type, prompt)
    searches: list = field(default_factory=list)   # (line, token set)
    asst_lines: list = field(default_factory=list)


def _parse_file(lines, patterns, unknown):
    """-> (status, reason, session dict, requests, corrections, bad_lines, evidence)."""
    bad = typed = objs = 0
    first_ts = last_ts = project = None
    requests, corrections = [], []
    prev_asst = sdk = None
    ev = _Ev()
    uses, pending, errs, last_asst = {}, {}, {}, None
    for n, ln in enumerate(lines, 1):
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            bad += 1
            continue
        if not isinstance(obj, dict):
            bad += 1
            continue
        objs += 1
        t = obj.get("type")
        if not isinstance(t, str):
            continue
        typed += 1
        if t not in KNOWN_TYPES:
            unknown[t] += 1
        ts = obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None
        if ts:
            first_ts, last_ts = first_ts or ts, ts
        project = project or (canon(obj["cwd"]) if isinstance(obj.get("cwd"), str) else None)
        if t == "assistant" and not obj.get("isSidechain") and _assistant_has_content(obj):
            prev_asst = n
            ev.asst_lines.append(n)
            blocks = _blocks(obj)
            last_asst = dict(line=n, tools=[b.get("id") for b in blocks if b.get("type") == "tool_use"],
                             end_turn=obj["message"].get("stop_reason") == "end_turn"
                             and any(b.get("type") == "text" for b in blocks))
            for b in blocks:
                if b.get("type") == "text" and isinstance(b.get("text"), str):
                    ev.decisions += _decisions(n, "assistant", b["text"])
                elif b.get("type") == "tool_use":
                    _tool_use(ev, uses, pending, n, b)
        elif t == "user":
            if sdk is None and not (obj.get("isSidechain") or obj.get("isMeta")):
                sdk = obj.get("promptSource") == "sdk"  # how the session was started
            if not obj.get("isSidechain"):
                for b in _blocks(obj):
                    if b.get("type") == "tool_result":
                        _tool_result(ev, uses, pending, errs, n, b)
            text = user_request_text(obj)
            if text is None:
                continue
            text, wrapped = unwrap(text)
            if not text:
                continue
            if is_ack(text):
                ev.acks.append((n, ts, text[:80]))
                continue
            head = text.lower()[:120]
            hit = next((p for p, rx in patterns if rx.search(head)), None)
            lang = lang_of(text)
            requests.append((n, ts, text, lang, int(hit is not None), wrapped))
            ev.decisions += _decisions(n, "user", text)
            if hit is not None and prev_asst is not None:
                corrections.append((n, ts, text, lang, hit, prev_asst))
    if not objs:
        return "unsupported", "no_json_lines", None, [], [], bad, None
    if not typed:
        return "unsupported", "no_typed_lines", None, [], [], bad, None
    seen = {}
    for d in ev.decisions:  # a speaker saying the same line again in one session is one decision
        seen.setdefault((d[1], " ".join(d[3].lower().split())), d)
    ev.decisions = list(seen.values())
    _finish_signals(ev, requests, pending, errs, last_asst)
    return "ok", None, dict(project=project, started=first_ts, ended=last_ts, n_lines=len(lines), bad=bad, sdk=bool(sdk)), \
        requests, corrections, bad, ev


def _tool_use(ev, uses, pending, n, b):
    tid, name = b.get("id"), b.get("name")
    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
    pending[tid] = n
    if name == "Bash" and isinstance(inp.get("command"), str):
        uses[tid] = (n, inp["command"])
        m = _ROLLBACK.search(inp["command"])
        if m:
            ev.signals.setdefault("rollback", (n, m[0]))
    elif name in SPAWN_TOOLS:
        ev.spawns.append((n, tid, inp.get("subagent_type"), str(inp.get("prompt") or "")))
    elif name in ("Grep", "Glob", "WebSearch"):
        q = inp.get("pattern") or inp.get("query")
        if isinstance(q, str):
            ev.searches.append((n, _toks(q)))


def _tool_result(ev, uses, pending, errs, n, b):
    tid = b.get("tool_use_id")
    pending.pop(tid, None)
    text, err = _result_text(b), b.get("is_error") is True
    if err and text.strip():
        key = re.sub(r"\d+", "#", " ".join(text.lower().split()))[:80]
        errs.setdefault(key, []).append(n)
    use = uses.get(tid)
    if use is None:
        return
    line, cmd = use
    if _COMMIT.search(cmd) and not err:
        ev.signals.setdefault("commit", (line, ""))
    if _TEST_CMD.search(cmd) and not _TEST_FAIL.search(text) and (not err or _TEST_PASS.search(text)):
        ev.signals.setdefault("tests_passed", (line, ""))


def _finish_signals(ev, requests, pending, errs, last_asst):
    loop = max(errs.values(), key=len, default=[])
    if len(loop) >= 3:
        ev.signals["error_loop"] = (loop[2], f"{len(loop)}x")
    if last_asst is None:
        return
    after = [r for r in requests if r[0] > last_asst["line"]]
    if last_asst["end_turn"] and not any(r[4] for r in after):
        ev.signals["clean_finish"] = (last_asst["line"], "")
    if after and after[-1][4] and not any(not r[4] for r in after):
        ev.signals["abandoned"] = (after[-1][0], "after_correction")
    elif not after and any(i in pending for i in last_asst["tools"]):
        ev.signals["abandoned"] = (last_asst["line"], "tool_call_without_result")


def _child(data_dir, path):
    """-> (tool counts by name, tokens_in, tokens_out, duration seconds) from a child transcript."""
    tools, usage, seen, stamps = Counter(), {}, set(), []
    try:
        lines = _read(Path(data_dir) / "archive" / path)
    except (OSError, zstandard.ZstdError):
        return {}, None, None, None
    for ln in lines:
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if isinstance(obj.get("timestamp"), str):
            stamps.append(obj["timestamp"])
        if obj.get("type") != "assistant":
            continue
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        if isinstance(msg.get("usage"), dict) and msg.get("id"):
            usage[msg["id"]] = msg["usage"]
        for b in _blocks(obj):
            if b.get("type") == "tool_use" and b.get("id") not in seen:
                seen.add(b.get("id"))
                tools[b.get("name")] += 1
    tin = sum((u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
              + (u.get("cache_read_input_tokens") or 0) for u in usage.values()) if usage else None
    tout = sum(u.get("output_tokens") or 0 for u in usage.values()) if usage else None
    dur = None
    if len(stamps) >= 2:
        try:
            f = datetime.fromisoformat
            dur = (f(stamps[-1].replace("Z", "+00:00")) - f(stamps[0].replace("Z", "+00:00"))).total_seconds()
        except ValueError:
            pass
    return dict(tools), tin, tout, dur


def _report_use(d, ev, requests, apath):
    """as_is / redone / corrected / unknown. Corrected beats redone. Unknown never guessed."""
    spawn = next((s for s in ev.spawns if s[1] == d["tool_use_id"]), None)
    if d["result_kind"] == "unknown" or spawn is None or d["parent_archive_path"] != apath:
        return "unknown"
    res = d["parent_result_line"] or d["parent_use_line"]
    if any(r[4] for r in [r for r in requests if r[0] > res][:3]):
        return "corrected"
    turns = [a for a in ev.asst_lines if a > res][:5]
    end = turns[-1] if len(turns) == 5 else float("inf")
    ptok = _toks(spawn[3])
    if any(s[1] != spawn[1] and res < s[0] <= end and s[2] and s[2] == d["agent_type"]
           and _similar(ptok, _toks(s[3])) for s in ev.spawns):
        return "redone"
    if any(res < line <= end and tk and _similar(ptok, tk) for line, tk in ev.searches):
        return "redone"
    return "as_is"


def _links(data_dir, sid):
    """delegation_link rows of one session (Phase 1 index); [] when the index has none."""
    p = index_path(data_dir)
    if not p.is_file():
        return []
    conn = sqlite3.connect(p, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM delegation_link WHERE session_id=? ORDER BY parent_use_line, tool_use_id", (sid,))]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _delegations(data_dir, apath, links, ev, requests):
    rows = []
    for d in links:
        tools, tin, tout, dur = _child(data_dir, d["child_archive_path"])
        rows.append((d["parent_use_line"], d["tool_use_id"], d["agent_type"], d["model"],
                     d["parent_prompt_sha256"], d["parent_archive_path"], json.dumps(tools, sort_keys=True),
                     tin, tout, dur, d["result_kind"], d.get("notif_status"), _report_use(d, ev, requests, apath)))
    return rows


def _sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _current_files(arch_root):
    """{archive_path (posix, relative to archive): Path} of the newest version of each main session file."""
    best = {}
    for p in arch_root.glob("*/*/*/*.zst"):
        m = _MAIN.match(p.name)
        if not m or m["sid"] != p.parent.name:
            continue
        key = p.parent
        v = int(m["v"] or 1)
        if key not in best or v > best[key][0]:
            best[key] = (v, p)
    return {p.relative_to(arch_root).as_posix(): p for _, p in best.values()}


def parse_archive(data_dir, *, phrases=None, parser_version=PARSER_VERSION, out_dir=None) -> ParseReport:
    import time
    t0 = time.perf_counter()
    phrases = phrases or DEFAULT_CORRECTION_PHRASES
    patterns, sig = _compile(phrases), _sig(phrases)
    rep = ParseReport()
    unknown = Counter()
    arch_root = Path(data_dir) / "archive"
    out_dir = Path(out_dir or data_dir)  # out_dir lets a check write the brain elsewhere
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(brain_path(out_dir), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        _migrate(conn)
        files = _current_files(arch_root) if arch_root.is_dir() else {}
        state = {r["archive_path"]: r for r in conn.execute("SELECT * FROM file_state")}
        for apath, p in sorted(files.items()):
            try:
                h = _sha_file(p)
            except OSError:
                _mark(conn, apath, "", "unsupported", "read_error", parser_version, sig)
                rep.parsed += 1
                continue
            sid = p.parent.name
            links = _links(data_dir, sid)
            csig = sig + ":" + _sig([[d["tool_use_id"], d["result_kind"], d.get("parent_size"), d.get("child_size")] for d in links])
            st = state.get(apath)
            if st and st["sha256"] == h and st["parser_version"] == parser_version and st["config_sig"] == csig:
                rep.unchanged += 1
                continue
            try:
                lines = _read(p)
                status, reason, sess, reqs, cors, bad, ev = _parse_file(lines, patterns, unknown)
                dels = _delegations(data_dir, apath, links, ev, reqs) if status == "ok" else []
            except (zstandard.ZstdError, OSError, MemoryError) as e:
                status, reason, sess, reqs, cors, bad, ev, dels = \
                    "unsupported", f"zstd_error:{type(e).__name__}", None, [], [], 0, None, []
            except Exception as e:  # never crash the run on one odd file
                status, reason, sess, reqs, cors, bad, ev, dels = \
                    "unsupported", f"parse_error:{type(e).__name__}", None, [], [], 0, None, []
            with conn:
                _delete(conn, apath)
                if status == "ok":
                    conn.execute("INSERT INTO session VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                 (sid, apath, sess["project"], sess["started"], sess["ended"], sess["n_lines"],
                                  sess["bad"], len(reqs), len(cors), parser_version,
                                  int(sess["sdk"] and not reqs)))
                    conn.executemany("INSERT INTO request(session_id,archive_path,line,ts,text,lang,is_correction,"
                                     "wrapped) VALUES(?,?,?,?,?,?,?,?)", [(sid, apath, *r) for r in reqs])
                    conn.executemany("INSERT INTO correction(session_id,archive_path,line,ts,text,lang,phrase,"
                                     "prev_assistant_line) VALUES(?,?,?,?,?,?,?,?)", [(sid, apath, *c) for c in cors])
                    conn.executemany("INSERT INTO outcome_signal(session_id,archive_path,line,kind,detail)"
                                     " VALUES(?,?,?,?,?)", [(sid, apath, ln, k, d) for k, (ln, d) in ev.signals.items()])
                    conn.executemany("INSERT INTO ack_line(session_id,archive_path,line,ts,text) VALUES(?,?,?,?,?)",
                                     [(sid, apath, *a) for a in ev.acks])
                    conn.executemany("INSERT INTO decision(session_id,archive_path,line,speaker,confidence,text)"
                                     " VALUES(?,?,?,?,?,?)", [(sid, apath, *d) for d in ev.decisions])
                    conn.executemany("INSERT INTO delegation(session_id,archive_path,line,tool_use_id,agent_type,model,"
                                     "prompt_sha256,prompt_path,tools,tokens_in,tokens_out,duration_s,result_kind,"
                                     "notif_status,report_use) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                     [(sid, apath, *d) for d in dels])
                conn.execute("INSERT OR REPLACE INTO file_state VALUES(?,?,?,?,?,?)",
                             (apath, h, status, reason, parser_version, csig))
            rep.parsed += 1
            rep.bad_lines += bad
        with conn:
            for apath in set(state) - set(files):
                _delete(conn, apath)
                conn.execute("DELETE FROM file_state WHERE archive_path=?", (apath,))
                rep.removed += 1
            conn.execute("INSERT OR REPLACE INTO meta VALUES('parser_version',?)", (str(parser_version),))
            conn.execute("INSERT OR REPLACE INTO meta VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
        one = lambda q: conn.execute(q).fetchone()[0]  # noqa: E731
        rep.sessions = one("SELECT COUNT(*) FROM session")
        rep.requests = one("SELECT COUNT(*) FROM request")
        rep.corrections = one("SELECT COUNT(*) FROM correction")
        rep.signals = one("SELECT COUNT(*) FROM outcome_signal")
        rep.decisions = one("SELECT COUNT(*) FROM decision")
        rep.delegations = one("SELECT COUNT(*) FROM delegation")
        rep.zero_request_sessions = one("SELECT COUNT(*) FROM session WHERE n_requests=0")
        rep.unsupported = {r[0]: r[1] for r in conn.execute(
            "SELECT reason, COUNT(*) FROM file_state WHERE status='unsupported' GROUP BY reason")}
    finally:
        conn.close()
    rep.unknown_types = dict(unknown)
    rep.seconds = time.perf_counter() - t0
    return rep


def parse_with_config(cfg=None, **kw) -> ParseReport:
    """parse_archive on the configured data dir with the configured correction_phrases (if any)."""
    cfg = cfg or load_config()
    return parse_archive(cfg["data_dir"], phrases=cfg.get("correction_phrases"), **kw)


def _migrate(conn):
    """The brain is derived data: when the table layout changed, drop it all and let the files re-parse."""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    cur = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() if "meta" in have else None
    if have and (cur is None or cur[0] != str(SCHEMA_VERSION)):
        for t in have:
            conn.execute(f"DROP TABLE {t}")
    conn.executescript(SCHEMA)
    if not any(r[1] == "automation" for r in conn.execute("PRAGMA table_info(session)")):  # parser version 5
        conn.execute("ALTER TABLE session ADD COLUMN automation INTEGER NOT NULL DEFAULT 0")


def _mark(conn, apath, h, status, reason, parser_version, sig):
    with conn:
        _delete(conn, apath)
        conn.execute("INSERT OR REPLACE INTO file_state VALUES(?,?,?,?,?,?)",
                     (apath, h, status, reason, parser_version, sig))


def _delete(conn, apath):
    for t in ("session", "request", "correction", "outcome_signal", "decision", "delegation", "ack_line"):
        conn.execute(f"DELETE FROM {t} WHERE archive_path=?", (apath,))
