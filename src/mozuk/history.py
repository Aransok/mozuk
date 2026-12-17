# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phase 3 history chunker (P1, P3, P13).

Reads the already scrubbed archive: Claude Code sessions that are not scripted (session.automation=0 in
sessions.brain) and the claude.ai records. One chunk per user message and one per assistant text reply
(all assistant text between two user messages), split at about 1,500 characters on paragraph bounds.
Tool calls, tool results, thinking, sidechains and harness text are left out. Every chunk is scrubbed again.
Nothing here prints text: callers print counts, except `titles`, which is local only (P13).
"""
import csv
import fnmatch
import hashlib
import json
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from mozuk.forge.parse import _blocks, _clean, _read, brain_path, lang_of, user_request_text
from mozuk.paths import canon
from mozuk.scrub import scrub_text

MAX_CHARS = 700  # was 1500: a reply of several topics was one chunk, and the answer sat in the middle of it
CLAUDE_AI_PATH = "claude-ai/records.jsonl.zst"
# Doan 2026-12-04: Pocket Ledger, December money plan, anything about savings or personal money.
DEFAULT_EXCLUDE = ["*pocket ledger*", "*december money plan*", "*saving*", "*money*", "*budget*",
                   "*salary*", "*ledger*", "*спестяв*", "*пари*", "*бюджет*", "*заплат*", "*spestyav*"]


@dataclass
class Chunk:
    id: str
    source: str  # "code" (Claude Code session), "claude-ai" or "commit" (pointer to a cloud session)
    doc_id: str  # session id or conversation uuid
    project: str  # session project, or conversation title (local only)
    ts: str
    role: str  # "user" or "assistant"
    lang: str
    archive_path: str
    line: int  # 1-based line in the decompressed archive file
    part: int
    text: str
    hash: str


LABELS = ("dev", "work", "personal", "health", "automation")
DEFAULT_ACTION = {"dev": "include", "work": "include", "personal": "exclude", "health": "exclude",
                  "automation": "exclude"}  # anything else, "unclassified" too, is excluded
BATCH = 40  # titles per Haiku call
PERSON = "[person]"


def history_config(cfg):
    h = cfg.get("history", {})
    return {"exclude_titles": h.get("exclude_titles", DEFAULT_EXCLUDE),
            "scrub_names": h.get("scrub_names", []),
            "work_projects": h.get("work_projects", []),
            # Claude Code session ids kept out of the index, e.g. the session an eval set was written in
            "exclude_sessions": [s.strip().lower() for s in h.get("exclude_sessions", [])],
            # N1: the Stop hook's worker embeds the live rows in small batches; off in the alpha
            "live_embed": bool(h.get("live_embed", False)),
            "live_embed_min_ram_gb": float(h.get("live_embed_min_ram_gb", 2.0)),
            "sources": {"code": True, "claude-ai": True, "commit": True, "rules": True, **h.get("sources", {})}}


def review_path(data_dir):
    return Path(data_dir) / "history" / "chat-review.csv"  # local only, under the data folder


def read_review(data_dir):
    """{conversation id: row} from the review CSV, or None when it does not exist yet."""
    p = review_path(data_dir)
    if not p.is_file():
        return None
    with open(p, newline="", encoding="utf-8-sig") as f:
        return {r["id"]: r for r in csv.DictReader(f)}


def _names(cell):
    return [n.strip() for n in (cell or "").split(";") if n.strip()]


def action(row, patterns):
    """include or exclude: your override first, then a title pattern, then the label's default."""
    ov = (row.get("override") or "").strip().lower()
    if ov in ("include", "exclude"):
        return ov
    if excluded(row.get("title"), patterns):
        return "exclude"
    return DEFAULT_ACTION.get((row.get("label") or "").strip().lower(), "exclude")


def name_rx(names):
    """One regex for every name and every word of a multi-word name (3+ letters); None when there are none.
    Cyrillic names also match with up to 3 more letters (case endings)."""
    words = {w for n in names for w in [n, *n.split()] if len(w) >= 3}
    parts = [re.escape(w) + (r"\w{0,3}" if re.search("[\u0400-\u04ff]", w) else "")
             for w in sorted(words, key=len, reverse=True)]
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.I) if parts else None


def hide_names(text, rx):
    return rx.sub(PERSON, text) if rx else text


def excluded(title, patterns):
    t = (title or "").casefold()
    return any(fnmatch.fnmatchcase(t, p.casefold()) for p in patterns)


def _pieces(text, limit):
    """(piece, joiner before it): paragraphs; a paragraph over the limit goes to its lines (bullets, table rows),
    and a line over the limit is cut hard."""
    for para in text.split("\n\n"):
        if len(para) <= limit:
            yield para, "\n\n"
            continue
        join = "\n\n"
        for line in para.split("\n"):
            while len(line) > limit:
                yield line[:limit], join
                line, join = line[limit:], ""
            yield line, join
            join = "\n"


def split_text(text, limit=MAX_CHARS):
    """Sub-chunks of at most `limit` chars, cut between paragraphs first and between lines next. A long reply holds
    many topics: one small chunk per topic ranks on its own words and points at its own place in the message."""
    out, cur = [], ""
    for piece, join in _pieces(text, limit):
        if cur and len(cur) + len(join) + len(piece) > limit:
            out.append(cur)
            cur = piece
        else:
            cur = f"{cur}{join}{piece}" if cur else piece
    if cur.strip():
        out.append(cur)
    return [p.strip() for p in out if p.strip()]


def _chunks(source, doc_id, project, ts, role, apath, line, text, rx=None, budget=None):
    text = scrub_text(text, budget)[0]  # the whole text first: splitting could cut a secret in two
    for i, piece in enumerate(split_text(text)):
        piece = hide_names(piece, rx)
        h = hashlib.sha256(piece.encode("utf-8", "surrogatepass")).hexdigest()
        cid = hashlib.sha256(f"{source}|{doc_id}|{line}|{i}".encode()).hexdigest()[:16]
        yield Chunk(cid, source, doc_id, project, ts or "", role, lang_of(piece), apath, line, i, piece, h)


def _assistant_text(obj):
    if obj.get("isSidechain") or obj.get("agentId"):
        return ""
    parts = [_clean(b["text"]) for b in _blocks(obj) if b.get("type") == "text" and isinstance(b.get("text"), str)]
    return "\n\n".join(p for p in parts if p)


# The turn the first two Haiku teleports added to a fetched copy. Nothing else is dropped: other program-sent turns
# (task notices) are answered by real replies. Fetching with a /cost prompt adds no turn at all.
INJECTED_PROMPTS = {"Reply with the single word OK. Do not use any tools.", "mozuk teleport: reply OK, use no tools."}


def _injected(obj):
    msg = obj.get("message")
    c = msg.get("content") if isinstance(msg, dict) else None
    text = c if isinstance(c, str) else " ".join(b.get("text", "") for b in c if isinstance(b, dict)) if isinstance(c, list) else ""
    return obj.get("promptSource") == "sdk" and text.strip() in INJECTED_PROMPTS


def session_chunks(data_dir, apath, session_id, project, rx=None):
    """Chunks of one session archive file. A reply is all assistant text up to the next user message."""
    path = Path(data_dir) / "archive" / apath
    reply, reply_line, reply_ts, skip = [], 0, "", False  # skip: the reply answers a program's prompt, not the user

    def flush():
        if reply:
            yield from _chunks("code", session_id, project, reply_ts, "assistant", apath, reply_line, "\n\n".join(reply), rx)
            reply.clear()

    for n, raw in enumerate(_read(path), 1):
        try:
            obj = json.loads(raw) if raw.strip() else None
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("type") == "user":
            text = user_request_text(obj)
            if text:
                yield from flush()
                skip = False
                yield from _chunks("code", session_id, project, obj.get("timestamp"), "user", apath, n, text, rx)
            elif _injected(obj):  # the one turn the older Haiku teleports added
                yield from flush()
                skip = True  # its reply stays out until the next real user message (tool results do not reset this)
        elif obj.get("type") == "assistant":
            text = _assistant_text(obj)
            if text and not skip:
                if not reply:
                    reply_line, reply_ts = n, obj.get("timestamp") or ""
                reply.append(text)
    yield from flush()


def human_sessions(data_dir):
    conn = sqlite3.connect(brain_path(data_dir))
    try:
        return conn.execute("SELECT archive_path, session_id, project FROM session WHERE automation=0 "
                            "AND n_requests>0 ORDER BY archive_path").fetchall()
    finally:
        conn.close()


def _claude_ai_records(data_dir):
    path = Path(data_dir) / "archive" / CLAUDE_AI_PATH
    if not path.is_file():
        return
    for n, raw in enumerate(_read(path), 1):
        try:
            rec = json.loads(raw) if raw.strip() else None
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("type") == "message":
            yield n, rec


def _message_text(msg):
    content = msg.get("content")
    if isinstance(content, list):
        parts = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        text = "\n\n".join(p for p in parts if isinstance(p, str) and p.strip())
        if text:
            return text
    return msg.get("text") if isinstance(msg.get("text"), str) else ""


def conv_index(data_dir):
    """{conversation id: {title, n, first}} where first is the opening human message, cut and scrubbed."""
    out = {}
    for _, rec in _claude_ai_records(data_dir):
        conv, msg = rec.get("conversation") or {}, rec.get("message") or {}
        key = conv.get("uuid") or conv.get("name") or ""
        c = out.setdefault(key, {"title": conv.get("name") or "", "n": 0, "first": ""})
        c["n"] += 1
        if not c["first"] and msg.get("sender") == "human":
            c["first"] = scrub_text(_message_text(msg).strip()[:200])[0]
    return out


def verdicts(data_dir, patterns):
    """{conversation id: (include|exclude, label)}. With a review CSV, a chat missing from it is excluded
    until classified. Without one, only the title patterns apply. None means no CSV."""
    review = read_review(data_dir)
    if review is None:
        return None
    return {k: (action(r, patterns), r.get("label") or "unclassified") for k, r in review.items()}


def claude_ai_chunks(data_dir, patterns, decisions=None, rx=None):
    """Chunks of every claude.ai message whose chat is included (decisions) or matches no exclude pattern."""
    for n, rec in _claude_ai_records(data_dir):
        conv, msg = rec.get("conversation") or {}, rec.get("message") or {}
        title = conv.get("name") or ""
        if decisions is not None:
            keep = decisions.get(conv.get("uuid") or "", ("exclude",))[0] == "include"
        else:
            keep = not excluded(title, patterns)
        text = _message_text(msg).strip() if keep else ""
        if text:
            role = "user" if msg.get("sender") == "human" else "assistant"
            yield from _chunks("claude-ai", conv.get("uuid") or "", hide_names(title, rx), msg.get("created_at"),
                               role, CLAUDE_AI_PATH, n, text, rx)


def titles(data_dir, patterns):
    """[(title, n_messages, include|exclude, label)] for every claude.ai conversation. Local only."""
    dec = verdicts(data_dir, patterns)
    rows = []
    for key, c in conv_index(data_dir).items():
        if dec is None:
            verdict, label = ("exclude" if excluded(c["title"], patterns) else "include"), "-"
        else:
            verdict, label = dec.get(key, ("exclude", "unclassified"))
        rows.append((c["title"] or "(untitled)", c["n"], verdict, label))
    return sorted(rows, key=lambda r: r[0].casefold())


def all_chunks(cfg):
    hc = history_config(cfg)
    data_dir = cfg["data_dir"]
    review = read_review(data_dir) or {}
    rx = name_rx([*hc["scrub_names"], *(n for r in review.values() for n in _names(r.get("names")))])
    if hc["sources"]["code"]:
        skip = set(hc["exclude_sessions"])
        for apath, sid, project in human_sessions(data_dir):
            if (sid or "").lower() not in skip:
                yield from session_chunks(data_dir, apath, sid, canon(project) if project else project, rx)
    if hc["sources"]["claude-ai"]:
        yield from claude_ai_chunks(data_dir, hc["exclude_titles"], verdicts(data_dir, hc["exclude_titles"]), rx)
    if hc["sources"]["commit"]:
        from mozuk.commits import commit_chunks
        yield from commit_chunks(cfg, rx)


# ---- chat classification (Haiku, titles only) and the review CSV

PROMPT = """Label each claude.ai chat by its title. One label each:
dev: coding, software, tools, AI agents, projects the user builds
work: job search, CV, LinkedIn, interviews, work or business emails
personal: money, savings, shopping, property, household, casino or epay email cleanup, family, travel, hobbies
health: medical, mental health, fitness, health food
automation: scheduled-task runs (Morning brief, Daily ... reminder, Daily build and similar)
For "(untitled)" use the snippet after the bar. Also list real people named in the title or snippet in "names"
(not companies, products or the user).
Reply with JSON only: [{"i":1,"label":"dev","names":[]}, ...]

"""


def _prompt(items, projects=()):
    lines = []
    for i, (_, c) in enumerate(items, 1):
        title = scrub_text(c["title"])[0] or "(untitled)"
        lines.append(f"{i}. {title}" + (f" | {c['first'][:150]}" if not c["title"] and c["first"] else ""))
    head = PROMPT
    if projects:  # the user's own project names (config [history] work_projects): a chat about one is dev
        known = f"These are the user's own work projects, so a chat about one is dev: {', '.join(projects)}\n"
        head = PROMPT.replace("Reply with JSON only", known + "Reply with JSON only")
    return head + "\n".join(lines)


def _parse(reply, n):
    m = re.search(r"\[.*\]", reply or "", re.S)
    try:
        items = json.loads(m.group(0)) if m else []
    except ValueError:
        items = []
    out = {}
    for e in items if isinstance(items, list) else []:
        if isinstance(e, dict) and isinstance(e.get("i"), int) and 1 <= e["i"] <= n and e.get("label") in LABELS:
            names = [x for x in e.get("names") or [] if isinstance(x, str)]
            out[e["i"]] = (e["label"], names)
    return out


def classify(cfg, runner=None):
    """Label chats that are not in the review CSV yet. Existing rows keep your label, names and override."""
    if runner is None:
        from mozuk.forge.tags import haiku_runner as runner
    data_dir = cfg["data_dir"]
    patterns = history_config(cfg)["exclude_titles"]
    convs = conv_index(data_dir)
    old = read_review(data_dir) or {}
    todo = [(k, c) for k, c in convs.items() if (old.get(k, {}).get("label") or "").strip() in ("", "unclassified")]
    got = {}
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        for _ in range(2):  # a bad or missing answer is retried once
            pending = [kc for kc in batch if kc[0] not in got]
            if not pending:
                break
            try:
                reply = runner(_prompt(pending, history_config(cfg)["work_projects"]))
            except Exception as e:
                print(f"mozuk history classify: haiku call failed ({type(e).__name__})", file=sys.stderr)
                continue
            for j, v in _parse(reply, len(pending)).items():
                got[pending[j - 1][0]] = v
    rows = []
    for key, c in convs.items():
        o = old.get(key, {})
        label, names = got.get(key, ((o.get("label") or "").strip() or "unclassified", None))
        row = {"id": key, "title": c["title"] or "(untitled)", "messages": c["n"], "label": label,
               "names": o.get("names", "") if names is None else "; ".join(names),
               "override": o.get("override", "")}
        row["default"] = DEFAULT_ACTION.get(label, "exclude")
        row["final"] = action(row, patterns)
        rows.append(row)
    rows.sort(key=lambda r: r["title"].casefold())
    p = review_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8-sig") as f:  # BOM so a spreadsheet opens Cyrillic right
        w = csv.DictWriter(f, ["id", "title", "messages", "label", "names", "default", "override", "final"])
        w.writeheader()
        w.writerows(rows)
    return rows


def reclassify(cfg, runner=None, labels=("personal", "unclassified")):
    """Dry run: ask again for chats now labelled personal or unclassified that have no override of yours.
    Returns [(id, title, old label, new label)] where the answer differs; nothing is written."""
    if runner is None:
        from mozuk.forge.tags import haiku_runner as runner
    old = read_review(cfg["data_dir"]) or {}
    todo = [(k, {"title": "" if r["title"] == "(untitled)" else r["title"], "first": ""}) for k, r in old.items()
            if r["label"] in labels and not (r.get("override") or "").strip()]
    projects = history_config(cfg)["work_projects"]
    flips = []
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        got = _parse(runner(_prompt(batch, projects)), len(batch))
        for j, (k, _) in enumerate(batch, 1):
            if j in got and got[j][0] != old[k]["label"]:
                flips.append((k, old[k]["title"], old[k]["label"], got[j][0]))
    return flips


def label_counts(rows):
    out = {}
    for r in rows:
        k = f"{r['label']}/{r['final']}"
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items()))


def run_classify(cfg):
    rows = classify(cfg)
    for k, v in label_counts(rows).items():
        print(f"{k}={v}")
    print(f"chats={len(rows)} review file: {review_path(cfg['data_dir'])}")
    return 0


def run_titles(cfg):
    rows = titles(cfg["data_dir"], history_config(cfg)["exclude_titles"])
    for t, n, verdict, label in rows:
        print(f"{verdict:8} {label:12} {n:4}  {t}")
    print(f"total={len(rows)} exclude={sum(r[2] == 'exclude' for r in rows)}")
    return 0


def counts(chunks):
    out = {}
    for c in chunks:
        k = f"{c.source}/{c.role}/{c.lang}"
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items()))
