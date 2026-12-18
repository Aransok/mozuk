# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge G: big moments and the working guide (spec: specs/forge-guide.md). Off by default: `[forge] guide = true`.

From the scrubbed requests in the Forge brain, the F3 error->fix store and the decision index, Forge finds the moments
that show how the user likes to work (G1) and drafts a short guide per project into forge/pending/guide-<slug>.md
(G2). `mozuk forge approve guide-<slug>` walks it line by line in a terminal and writes only the kept lines into a
marked block of that project's CLAUDE.md (G3). `mozuk forge weekly` runs the whole chain (G4).

Pattern-based, local, no model call. A line needs 2 moments, or one explicit "always / never" from the user.
"""
import datetime
import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

MAX_LINES = 25
MAX_BYTES = 2048
CLIP = 140
WEEK = 7 * 86400
SECTIONS = ("Liked", "Avoid", "Conventions", "Traps and fixes")
BEGIN, END = "<!-- mozuk:guide start -->", "<!-- mozuk:guide end -->"

# G1 patterns: English, Bulgarian (Cyrillic) and Latin-script Bulgarian.
DELIGHT = re.compile(
    r"\b(perfect|dope|love it|love this|exactly|awesome|amazing|nailed it|great job|looks great|so good|beautiful"
    r"|that'?s it|well done)\b|перфектно|супер|точно така|страхотно|браво|бомба|чудесно"
    r"|\b(perfektno|bomba|tochno taka|strahotno|bravo|chudesno)\b", re.I)
NOT_DELIGHT = re.compile(r"\b(not|isn'?t|isnt|wasn'?t|no longer|almost)\s+(\w+\s+)?(perfect|great|good|exactly|it)\b"
                         r"|не е|не беше|\bne e\b", re.I)
UI_REJECT = re.compile(
    r"\b(?:way |a bit |kinda |kind of |much )?too (?:colou?rful|big|small|dark|bright|busy|plain|bland|cluttered|loud"
    r"|flashy|childish|generic|boring|corporate|much \w+)\b|\bugly\b|\blooks? (?:cheap|generic|old)\b"
    r"|\bdon'?t like (?:the \w+|it|this|that)\b|грозно|не ми харесва|прекалено \w+|твърде \w+"
    r"|\b(?:grozno|ne mi haresva|prekaleno \w+)\b", re.I)
PICK = re.compile(r"^(?:i (?:like|prefer|pick|choose|want) |go with |let'?s go with |use )?(?:the )?"
                  r"(?:option |version |v)?(?:1st|2nd|3rd|first|second|third|[1-3]|a|b|c)(?: one| option| version)?"
                  r"[.! ]*$", re.I)
_LEAD = r"^(?:(?:please|pls|and|also|ok|okay|so|but|btw|bro|mate|then|and also)[, ]+)*"
RULE = re.compile(_LEAD + r"(always|never|from now on|don'?t ever|do not ever|stop using|make sure (?:to|you) always"
                  r"|винаги|никога|от сега нататък|спри да|vinagi|nikoga|ot sega natatuk)\b", re.I)
AVOID_RULE = re.compile(_LEAD + r"(never|don'?t ever|do not ever|stop using|никога|спри да|nikoga)\b", re.I)


def config(cfg):
    return {"enabled": bool(cfg.get("forge", {}).get("guide", False))}


def _clip(text, n=CLIP):
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n - 3].rstrip() + "..."


def _toks(s):
    return {w for w in re.findall(r"\w+", (s or "").lower()) if len(w) >= 4}


def _similar(a, b):
    i = len(a & b)
    return i >= 2 and i / max(1, min(len(a), len(b))) >= 0.5


def _norm(line):
    return " ".join(re.findall(r"\w+", line.lower()))


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?\n])\s+", text or "") if s.strip()]


# ---------------------------------------------------------------- G1 moments

def classify(text):
    """[(kind, span)] for one user message. kinds: delight, ui_reject, pick, rule, avoid_rule."""
    t = (text or "").strip()
    out = []
    if not t:
        return out
    words = len(t.split())
    m = DELIGHT.search(t)
    if m and words <= 25 and not NOT_DELIGHT.search(t):
        from mozuk.forge import lexicon
        if lexicon.score(t)[0] < 5:  # "bro" alone scores 4 as annoyance; praise with it is still praise
            out.append(("delight", m.group(0)))
    for m in UI_REJECT.finditer(t):
        out.append(("ui_reject", m.group(0).lower()))
    if words <= 6 and PICK.match(t):
        out.append(("pick", t))
    for s in _sentences(t):
        if RULE.match(s) and 3 <= len(s.split()) <= 40:
            out.append(("avoid_rule" if AVOID_RULE.match(s) else "rule", s))
    return out


def moments(brain):
    """[{kind, project, ts, session, line, span, context}] from the brain's request table (scrubbed text)."""
    conn = sqlite3.connect(brain)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT r.session_id, r.line, r.ts, r.text, s.project, 0 AS ack FROM request r "
                            "JOIN session s ON s.archive_path = r.archive_path WHERE s.automation = 0 "
                            "UNION ALL SELECT a.session_id, a.line, a.ts, a.text, s.project, 1 FROM ack_line a "
                            "JOIN session s ON s.archive_path = a.archive_path WHERE s.automation = 0 "
                            "ORDER BY 1, 2").fetchall()
        frus = {}
        try:
            for r in conn.execute("SELECT archive_path, line, score FROM correction_score WHERE score >= 7"):
                frus[(r[0], r[1])] = r[2]
        except sqlite3.Error:
            pass
    finally:
        conn.close()
    out, prev = [], {}
    for r in rows:
        text, sid = r["text"] or "", r["session_id"]
        for kind, span in classify(text):
            out.append({"kind": kind, "project": r["project"] or "", "ts": r["ts"] or "", "session": sid,
                        "line": r["line"], "span": span, "context": prev.get(sid, "")})
        if not r["ack"]:
            prev[sid] = text  # praise refers to the last real request, not to another "ok"
    out += [{"kind": "frustration", "project": "", "ts": "", "session": "", "line": ln, "span": "", "context": ""}
            for (_p, ln) in frus]
    return out


# ---------------------------------------------------------------- G2 drafts

def _dates(ms):
    return sorted({m["ts"][:10] for m in ms if m["ts"]})


def _evidence(ms, strong=False):
    d = _dates(ms)
    return f"{len(ms)} moment{'s' if len(ms) != 1 else ''}" + (", said as a rule" if strong else "") + \
        (f", {d[0]}" + (f" to {d[-1]}" if d[-1] != d[0] else "") if d else "")


def _groups(ms, key):
    """Group moments whose key text is similar. [(representative text, [moments])], biggest first."""
    groups = []
    for m in ms:
        k = key(m)
        tk = _toks(k)
        for g in groups:
            if _norm(k) == _norm(g[0]) or _similar(tk, g[2]):  # short spans ("too colourful") match exactly
                g[1].append(m)
                break
        else:
            groups.append([k, [m], tk])
    return sorted(((g[0], g[1]) for g in groups), key=lambda g: (-len(g[1]), g[0]))


_NOT_A_TRAP = re.compile(
    r"do not try to work around|tool_use_error|permission|denied|not allowed|blocked by|hook|"
    r"^\W*\d+ (?:passed|failed)\b|^\W*(?:error|failed|exception)\W*$", re.I)


def _traps(cfg, project):
    """Recurring errors with a recorded fix: the same signature at least twice (G2: 2+ moments), not a generic line,
    not a guardrail or permission message, not a bare test count, and a fix that actually changed something."""
    db = Path(cfg["data_dir"]) / "errfix" / "errfix.sqlite"
    if not db.is_file():
        return []
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute("SELECT sig, excerpt, fix, ts FROM errfix WHERE lower(replace(project, '\\', '/')) = ? "
                            "AND IFNULL(generic, 0) = 0 AND fix IS NOT NULL AND fix != '' ORDER BY ts DESC",
                            (project.lower().replace("\\", "/"),)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    by_sig = defaultdict(list)
    for sig, excerpt, fix, ts in rows:
        by_sig[sig].append((excerpt or "", fix or "", str(ts)[:10]))
    out = []
    for sig, hits in sorted(by_sig.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        excerpt, fix, _ts = hits[0]
        if len(hits) < 2 or _NOT_A_TRAP.search(excerpt) or fix.startswith("no edits") \
                or len(re.findall(r"[A-Za-z]{3,}", excerpt)) < 3:
            continue
        dates = sorted({h[2] for h in hits})
        out.append((f"Trap: {_clip(excerpt, 70)} -> fix: {_clip(fix, 70)}",
                    f"F3 fix, seen {len(hits)} times, {dates[0]}" + (f" to {dates[-1]}" if dates[-1] != dates[0] else "")))
    return out[:5]


def _conventions(cfg, project):
    from mozuk import history_index as hi
    if not hi.index_file(cfg["data_dir"]).is_file():
        return []
    from mozuk import decisions
    conn = decisions.open_db(cfg["data_dir"])
    try:
        rows = conn.execute("SELECT text, ts FROM decision WHERE real='y' AND superseded_by IS NULL AND "
                            "lower(replace(project, '\\', '/')) = ? ORDER BY ts DESC LIMIT 5",
                            (project.lower().replace("\\", "/"),)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return [(f"Decided: {_clip(t, 120)}", f"decision, {str(ts)[:10]}") for t, ts in rows]


def _existing(project):
    """Normalized token sets of the project's CLAUDE.md lines (outside the mozuk block), to skip repeats."""
    p = Path(project) / "CLAUDE.md" if project else None
    if not p or not p.is_file():
        return []
    text = p.read_text(encoding="utf-8", errors="replace")
    if BEGIN in text and END in text:
        text = text[:text.index(BEGIN)] + text[text.index(END) + len(END):]
    return [_toks(ln) for ln in text.splitlines() if len(_toks(ln)) >= 2]


def lines_for(cfg, project, ms):
    """{section: [(line, evidence)]} for one project's moments, before limits."""
    secs = defaultdict(list)
    for kind, section in (("rule", "Conventions"), ("avoid_rule", "Avoid")):
        for rep, g in _groups([m for m in ms if m["kind"] == kind], lambda m: m["span"]):
            secs[section].append((_clip(rep), _evidence(g, strong=True)))
    for rep, g in _groups([m for m in ms if m["kind"] == "ui_reject"], lambda m: m["span"]):
        if len(g) >= 2:
            secs["Avoid"].append((f"Avoid in UI: {rep}", _evidence(g)))
    for rep, g in _groups([m for m in ms if m["kind"] == "delight" and m["context"]], lambda m: m["context"]):
        if len(g) >= 2:
            secs["Liked"].append((f"Worked well: {_clip(rep, 110)}", _evidence(g)))
    if project:
        secs["Conventions"] += _conventions(cfg, project)
        secs["Traps and fixes"] += _traps(cfg, project)
    return secs


def _key(line):
    return hashlib.sha256(_norm(line).encode()).hexdigest()[:16]


def _verdicts(data_dir):
    try:
        return json.loads((Path(data_dir) / "forge" / "guide-verdicts.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_verdicts(data_dir, v):
    p = Path(data_dir) / "forge" / "guide-verdicts.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(v, indent=1, sort_keys=True), encoding="utf-8")


def slug(project):
    name = re.sub(r"[^a-z0-9]+", "-", Path(project.replace("\\", "/")).name.lower()).strip("-")[:30] or "project"
    return f"{name}-{hashlib.sha256(project.lower().replace(chr(92), '/').encode()).hexdigest()[:6]}"


def render(project, secs, data_dir, existing=(), today=None):
    """The draft text, or None when nothing new is left. Applies verdicts, repeats, MAX_LINES and MAX_BYTES."""
    from mozuk.scrub import scrub_text
    seen = _verdicts(data_dir)
    title = "global" if not project else Path(project.replace("\\", "/")).name
    head = [f"<!-- project: {project or 'global'} -->", f"# Working guide draft: {title}", "",
            f"Made by Mozuk Forge on {(today or datetime.date.today()).isoformat()} from your own sessions. "
            "Approve line by line with `mozuk forge approve " + ("guide-global" if not project else f"guide-{slug(project)}")
            + "`; nothing is applied before that.", ""]
    body, n, used = [], 0, set()
    for sec in SECTIONS:
        rows = []
        for line, ev in secs.get(sec, []):
            line = scrub_text(line)[0]
            k = _key(line)
            if k in used or k in seen or any(_similar(_toks(line), e) for e in existing):
                continue
            used.add(k)
            rows.append(f"- {line}  <!-- {ev} -->")
        rows = rows[:max(0, MAX_LINES - n)]
        if rows:
            body += [f"## {sec}", *rows, ""]
            n += len(rows)
    if not n:
        return None
    text = "\n".join(head + body)
    while len(text.encode()) > MAX_BYTES and body:
        drop = max(i for i, b in enumerate(body) if b.startswith("- "))
        body.pop(drop)
        text = "\n".join(head + body)
    return text if any(b.startswith("- ") for b in body) else None


def draft_all(cfg, today=None):
    """Write guide drafts into forge/pending. Returns {"moments": n, "drafts": [names]}."""
    from mozuk.forge.parse import brain_path
    brain = brain_path(cfg["data_dir"])
    if not brain.is_file():
        return {"moments": 0, "drafts": []}
    ms = moments(brain)
    pending = Path(cfg["data_dir"]) / "forge" / "pending"
    by_project = defaultdict(list)
    for m in ms:
        if m["project"]:
            by_project[m["project"]].append(m)
    names = []
    cross = {}  # (section, normalized line) -> (line as first seen, {projects})
    for project, pm in sorted(by_project.items()):
        secs = lines_for(cfg, project, pm)
        for sec in ("Conventions", "Avoid"):
            for line, _ev in secs.get(sec, []):
                cross.setdefault((sec, _norm(line)), (line, set()))[1].add(project)
        text = render(project, secs, cfg["data_dir"], _existing(project), today)
        if text:
            pending.mkdir(parents=True, exist_ok=True)
            name = f"guide-{slug(project)}"
            (pending / f"{name}.md").write_text(text, encoding="utf-8")
            names.append(name)
    glob = defaultdict(list)  # the same rule in 3+ projects belongs in the global guide
    for (sec, _n), (line, projects) in sorted(cross.items()):
        if len(projects) >= 3:
            glob[sec].append((line, f"seen in {len(projects)} projects"))
    text = render("", glob, cfg["data_dir"], (), today) if glob else None
    if text:
        pending.mkdir(parents=True, exist_ok=True)
        (pending / "guide-global.md").write_text(text, encoding="utf-8")
        names.append("guide-global")
    try:
        from mozuk import report
        for _ in names:
            report.record(cfg["data_dir"], "forge_guide")
    except Exception:  # noqa: BLE001
        pass
    return {"moments": len(ms), "drafts": names}


# ---------------------------------------------------------------- G3 approve

def parse_draft(text):
    """(project or '', [(section, line)]) from a draft file; evidence comments dropped."""
    m = re.search(r"<!-- project: (.*?) -->", text)
    project = "" if not m or m.group(1) == "global" else m.group(1)
    sec, out = None, []
    for ln in text.splitlines():
        if ln.startswith("## "):
            sec = ln[3:].strip()
        elif ln.startswith("- ") and sec:
            out.append((sec, re.sub(r"\s*<!--.*?-->\s*$", "", ln[2:]).strip()))
    return project, out


def check(text):
    """Problems with a draft (for `mozuk forge show`)."""
    project, lines = parse_draft(text)
    probs = []
    if not lines:
        probs.append("no lines")
    if len(lines) > MAX_LINES:
        probs.append(f"{len(lines)} lines, limit {MAX_LINES}")
    if len(text.encode()) > MAX_BYTES:
        probs.append("over 2 KB")
    return probs


def target(project, claude_home):
    if not project:
        return Path(claude_home) / "CLAUDE.md"
    return Path(project) / "CLAUDE.md"


def write_block(path, kept):
    """Replace (or add) the mozuk guide block in a CLAUDE.md. Returns the new text."""
    block = "\n".join([BEGIN, "## Working guide (approved from Mozuk Forge; edit freely)",
                       *[f"- {ln}" for _s, ln in kept], END])
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    if BEGIN in old and END in old:
        new = old[:old.index(BEGIN)] + block + old[old.index(END) + len(END):]
    else:
        new = old.rstrip("\n") + ("\n\n" if old.strip() else "") + block + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".mozuk-tmp")
    tmp.write_text(new, encoding="utf-8")
    tmp.replace(path)
    return new


def _is_tty():
    import sys
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except (AttributeError, ValueError):
        return False


def approve(cfg, name, ask=input, out=print, tty=None):
    """Walk a guide draft line by line (y / n / e = edit / q = stop). Writes the kept lines, records every verdict,
    removes the draft. Returns 0, or 2 without a terminal or when the draft is missing."""
    if not (_is_tty() if tty is None else tty):
        out("mozuk forge approve guide-... needs a terminal: you approve each line yourself")
        return 2
    p = Path(cfg["data_dir"]) / "forge" / "pending" / f"{name}.md"
    if not re.fullmatch(r"guide-[a-z0-9-]{1,60}", name) or not p.is_file():
        out(f"no pending guide named {name}")
        return 2
    project, lines = parse_draft(p.read_text(encoding="utf-8"))
    dest = target(project, cfg["claude_home"])
    out(f"{len(lines)} lines for {dest}. y = keep, n = drop (never proposed again), e = edit, q = stop")
    v = _verdicts(cfg["data_dir"])
    kept, stopped = [], False
    for i, (sec, line) in enumerate(lines, 1):
        out(f"\n[{i}/{len(lines)}] {sec}: {line}")
        while True:
            try:
                a = ask("y/n/e/q? ").strip().lower()[:1]
            except EOFError:
                a = "q"
            if a in ("y", "n", "q"):
                break
            if a == "e":
                try:
                    new = ask("new text: ").strip()
                except EOFError:
                    new = ""
                if new:
                    v[_key(line)] = "edited"  # the proposed text never comes back either
                    line, a = new, "y"
                    break
        if a == "q":
            stopped = True
            break
        v[_key(line)] = "kept" if a == "y" else "dropped"
        if a == "y":
            kept.append((sec, line))
    _save_verdicts(cfg["data_dir"], v)
    if kept:
        current = []
        if dest.is_file():
            t = dest.read_text(encoding="utf-8")
            if BEGIN in t and END in t:
                current = [("", ln[2:]) for ln in t[t.index(BEGIN):t.index(END)].splitlines() if ln.startswith("- ")]
        merged = current + [k for k in kept if _norm(k[1]) not in {_norm(c[1]) for c in current}]
        write_block(dest, merged)
        out(f"\nwrote {len(kept)} line(s) into {dest}")
    if not stopped:
        p.unlink()
    else:
        out("stopped: the rest of the draft stays pending")
    return 0


def reject(cfg, name, reason=""):
    """Drop a whole guide draft: every line is recorded as dropped, so none comes back."""
    p = Path(cfg["data_dir"]) / "forge" / "pending" / f"{name}.md"
    if not re.fullmatch(r"guide-[a-z0-9-]{1,60}", name) or not p.is_file():
        print(f"no pending guide named {name}")
        return 2
    v = _verdicts(cfg["data_dir"])
    for _s, line in parse_draft(p.read_text(encoding="utf-8"))[1]:
        v[_key(line)] = "dropped"
    _save_verdicts(cfg["data_dir"], v)
    p.unlink()
    print(f"mozuk forge reject: dropped {name}; its lines will not be proposed again")
    return 0


# ---------------------------------------------------------------- G4 weekly

def stamp(data_dir):
    return Path(data_dir) / "forge" / "weekly.stamp"


def weekly_due(cfg, now=None):
    import time
    if not config(cfg)["enabled"]:
        return False
    s = stamp(cfg["data_dir"])
    return not s.is_file() or (now or time.time()) - s.stat().st_mtime >= WEEK


def weekly(cfg):
    """archive -> parse -> score -> guide drafts. Prints counts only."""
    import time
    t0 = time.monotonic()
    from mozuk.archive import archive_tree
    from mozuk.forge.parse import brain_path, parse_with_config
    archive_tree(cfg["projects_root"], cfg["data_dir"])
    parse_with_config(cfg)
    try:
        from mozuk.forge.score import score_sessions
        score_sessions(brain_path(cfg["data_dir"]))
    except Exception as e:  # noqa: BLE001 - scores only add frustration counts
        print(f"mozuk forge weekly: scoring skipped ({type(e).__name__})")
    r = draft_all(cfg)
    s = stamp(cfg["data_dir"])
    s.parent.mkdir(parents=True, exist_ok=True)
    s.write_text(datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), encoding="utf-8")
    print(f"mozuk forge weekly: moments={r['moments']} drafts={len(r['drafts'])} secs={time.monotonic() - t0:.1f}")
    return 0
