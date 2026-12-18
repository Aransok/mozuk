# SPDX-License-Identifier: AGPL-3.0-or-later
"""Monthly report (F34, F35, F39): numbers only, deny-list scan before any write, guarded push to the lab remote.

Reads the brain read-only. Writes only under <root>/reports/monthly/ (or <root>/feedback/). The only
subprocess is git, and only `remote get-url`, `add`, `commit`, `reset` and `push` run here (the
fast-forward pull lives in feedback.py).
"""
import json
import re
import sqlite3
import subprocess
from datetime import date
from pathlib import Path

from mozuk import decisions as D
from mozuk.forge import feedback as F
from mozuk.forge import frcheck
from mozuk.forge import switches as S
from mozuk.forge import usage as U
from mozuk.forge.label import judge_state
from mozuk.forge.parse import brain_path

BUILTIN_AGENTS = ("general-purpose", "Explore", "Plan", "statusline-setup", "claude-code-guide")
SIGNALS = ("commit", "tests_passed", "rollback", "error_loop", "clean_finish", "abandoned")
DEFAULT_LAB_REMOTE = ""  # no default: a remote is something you configure (lab_remote in config.toml)
TOP_PROJECTS = 10
ALLOWED_DIRS = ("reports/monthly", "feedback")
_USED = ("as_is", "redone", "corrected")
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_WORD = re.compile(r"[^\W\d_]{4,}")
_DENY = (
    (re.compile(r"[A-Za-z]:[\\/]"), "drive letter"),
    (re.compile(r"/(Users|home)/", re.I), "home path"),
    (re.compile(r"\\"), "backslash"),
    (re.compile(r"@"), "at sign"),
    (re.compile(r"http", re.I), "url"),
    (re.compile(r"[A-Za-z0-9]{20,}"), "long alphanumeric run"),
)


class ReportBlocked(Exception):
    """The deny-list matched, a path left its folders, or the remote is wrong."""


def check_month(month):
    if not _MONTH.match(month or ""):
        raise ValueError(f"month must be YYYY-MM, got {month!r}")
    return month


def previous_month(month=None, today=None):
    if month:
        y, m = map(int, check_month(month).split("-"))
    else:
        t = today or date.today()
        y, m = t.year, t.month
    y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f"{y:04d}-{m:02d}"


def _open_ro(data_dir):
    return sqlite3.connect(brain_path(data_dir).as_uri() + "?mode=ro", uri=True, timeout=30)


# Dated reminders Doan asked for, printed in the report of that month.
FOLLOW_UPS = {
    "2027-01": ("recheck F26 and F32 (agreeing with a delegation prompt suggestion): needs more runs",),
    "2027-02": ("vault snippets approved 2026-12-04: if neither was used, propose removing them",),
}


def _has_automation(conn):
    return any(r[1] == "automation" for r in conn.execute("PRAGMA table_info(session)"))


def automation_ids(conn):
    """Sessions a script started (claude -p): kept in the archive, left out of every number but their own line."""
    if not _has_automation(conn):
        return set()
    return {r[0] for r in conn.execute("SELECT session_id FROM session WHERE automation=1")}


def automation_line(conn, month, rows, cfg=None):
    """[] when the month has no scripted run. rows: the usage rows of scripted sessions."""
    ids = {r[0] for r in conn.execute("SELECT session_id FROM session WHERE automation=1 AND substr(started,1,7)=?",
                                      (month,))} if _has_automation(conn) else set()
    t = U.total([r for r in rows if r["day"].startswith(month)])
    if not ids and not t["messages"]:
        return []
    return [_automation_text(len(ids), t["messages"], U.eur(t, cfg) if t["messages"] else "0.00")]


def _automation_text(sessions, calls, eur):
    return (f"automation (scripted runs, not in the numbers above): sessions {sessions}, calls {calls}, "
            f"EUR {eur} ({U.ESTIMATE})")


def month_stats(conn, month):
    """Numbers for one month. Sessions belong to the month they started in."""
    human = "substr(started,1,7)=?" + (" AND automation=0" if _has_automation(conn) else "")
    sess = f"(SELECT session_id FROM session WHERE {human})"
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731
    out = {"sessions": one(f"SELECT COUNT(DISTINCT session_id) FROM session WHERE {human}", month)}
    out["requests"] = one(f"SELECT COUNT(*) FROM request WHERE session_id IN {sess}", month)
    out["corrections"] = one(f"SELECT COUNT(*) FROM correction WHERE session_id IN {sess}", month)
    out["per100"] = round(100 * out["corrections"] / out["requests"], 2) if out["requests"] else None
    try:
        mean = one(f"SELECT AVG(score) FROM session_score WHERE session_id IN {sess}", month)
    except sqlite3.OperationalError:
        mean = None
    out["mean_score"] = None if mean is None else round(mean, 3)
    by_proj = [r[0] for r in conn.execute(
        f"SELECT COUNT(DISTINCT session_id) n FROM session WHERE {human} "
        "GROUP BY project ORDER BY n DESC, project", (month,))]
    out["by_project"] = by_proj
    out["signals"] = {k: one(f"SELECT COUNT(DISTINCT session_id) FROM outcome_signal WHERE kind=? "
                             f"AND session_id IN {sess}", k, month) for k in SIGNALS}
    agents = {a: {"count": 0, "unknown": 0, "scores": []} for a in (*BUILTIN_AGENTS, "custom")}
    try:
        scores = dict(conn.execute("SELECT delegation_id, score FROM delegation_score"))
    except sqlite3.OperationalError:
        scores = {}
    for did, atype, use in conn.execute(f"SELECT id, agent_type, report_use FROM delegation WHERE session_id IN {sess}", (month,)):
        a = agents[atype if atype in BUILTIN_AGENTS else "custom"]
        a["count"] += 1
        a["unknown"] += use not in _USED
        if did in scores:
            a["scores"].append(scores[did])
    out["agents"] = {k: {"count": v["count"], "unknown": v["unknown"],
                         "mean": round(sum(v["scores"]) / len(v["scores"]), 3) if v["scores"] else None}
                     for k, v in agents.items()}
    return out


def _num(v):
    return "-" if v is None else str(v)


def _delta(cur, prev):
    if cur is None or prev is None:
        return "-"
    d = round(cur - prev, 3)
    return f"{d:+g}"


def usage_section(month, rows, hit_days, cfg=None):
    """Usage lines of one month (the start-context split uses every session). Only price table model ids and
    built-in agent names appear; any other is grouped. [] when there is no usage at all."""
    if not rows:
        return []
    cur = [{**r, "model": U.model_key(r["model"]) or "unknown",
            "agent": r["agent"] if r["agent"] in ("main", *BUILTIN_AGENTS) else "custom"}
           for r in rows if r["day"].startswith(month)]
    money = lambda t: f"EUR {U.eur(t, cfg)} ({U.ESTIMATE})"  # noqa: E731
    t = U.total(cur)
    L = [f"messages: {t['messages']}", f"tokens: {U.tokens_text(t)}",
         f"API-equivalent: {money(t)}, USD per EUR {(cfg or {}).get('usd_per_eur', U.USD_PER_EUR)}"]
    for by in ("model", "agent"):
        L += [f"{by} {k}: messages {v['messages']}, {U.tokens_text(v)}, {money(v)}"
              for k, v in U.aggregate(cur, by).items()]
    return L + model_mix(cur) + U.savings_lines(rows, cur, [d for d in hit_days if d.startswith(month)])


def model_mix(rows):
    """Per ISO week: each model's share of the work (output tokens) and of the API-equivalent cost, so a move of
    grunt work to Sonnet or Haiku shows over time. Unknown-price rows count for work only."""
    out = []
    weeks = {}
    for r in rows:
        weeks.setdefault(U._week(r["day"]), []).append(r)
    for wk, rs in sorted(weeks.items()):
        by = U.aggregate(rs, "model")
        work, cost = sum(v["output"] for v in by.values()), sum(v["usd"] for v in by.values())
        for m, v in by.items():
            out.append(f"model mix {wk} {m}: work share {round(v['output'] / work, 3) if work else '-'}, "
                       f"cost share {round(v['usd'] / cost, 3) if cost else '-'}")
    return out


def skill_lines(conn, data_dir, month):
    """F34 Skills section: current mined patterns, and this month's ledger rows against the previous month."""
    from mozuk.forge.draft import ledger, ledger_path
    try:
        found = conn.execute("SELECT COUNT(*) FROM pattern").fetchone()[0]
    except sqlite3.OperationalError:
        found = "n/a"
    out = [f"patterns found: {found}"]
    rows = ledger(data_dir) if ledger_path(data_dir).is_file() else None
    for label, kinds in (("drafted", ("draft", "agent")), ("approved", ("approve",)), ("rejected", ("reject",))):
        if rows is None:
            out.append(f"skills {label}: n/a")
            continue
        n, p = (sum(r["kind"] in kinds and r.get("type") != "vault" and r["ts"].startswith(m) for r in rows)
                for m in (month, previous_month(month)))
        out.append(f"skills {label}: {n} (change {_delta(n, p)})")
    return out


TOP_ANNOYANCES = 5
TOPICS = ("insult", "reaction", "judgment", "repeat", "swearing", "complaint")
BLAME_TOOLS = ("Agent", "Bash", "Edit", "Glob", "Grep", "NotebookEdit", "PowerShell", "Read", "Skill", "Task",
               "TodoWrite", "WebFetch", "WebSearch", "Write")
ACTIONS = ("rule", "skill", "rejected", "open")


def _topic(score, reasons):
    """A fixed short label from the score reasons; never message words."""
    if score == 10:
        return "insult"
    for label, hit in (("reaction", "bare:after-action"), ("judgment", "judgment")):
        if hit in reasons:
            return label
    if any(r.startswith("repeat+") for r in reasons):
        return "repeat"
    return "swearing" if any(r.startswith("swear:") for r in reasons) else "complaint"


def _blamed(blame):
    """Built-in tool names of the blamed turn; any MCP tool is "mcp", any other "other"."""
    names = {t if t in BLAME_TOOLS else "mcp" if t.startswith("mcp__") else "other" for t in (blame or {}).get("tools", [])}
    return "+".join(sorted(names)) or "none"


def _annoyance(i, score, topic, blamed, model, action):
    return f"annoyance {i}: score {score}, topic {topic}, blamed {blamed}, model {model}, action {action}"


def annoyance_lines(conn, data_dir, month):
    """R8: the month's TOP_ANNOYANCES highest frustration scores with what was done (the incident draft's fate in the
    ledger). Scripted sessions never count. [] when there is none, so a quiet month prints nothing new."""
    from mozuk.forge.draft import ledger, ledger_path
    human = "substr(started,1,7)=?" + (" AND automation=0" if _has_automation(conn) else "")
    try:
        rows = conn.execute(f"SELECT archive_path, line, score, reasons, blame FROM correction_score WHERE score > 0 "
                            f"AND session_id IN (SELECT session_id FROM session WHERE {human}) "
                            "ORDER BY score DESC, archive_path, line LIMIT ?", (month, TOP_ANNOYANCES)).fetchall()
    except sqlite3.OperationalError:  # no correction_score table: score has not run
        return []
    led = ledger(data_dir) if ledger_path(data_dir).is_file() else []
    out = []
    for i, (path, line, score, reasons, blame) in enumerate(rows, 1):
        name = next((r["name"] for r in led if r["kind"] == "draft" and r.get("incident") == f"{path}:{line}"), None)
        fate = [r for r in led if r["name"] == name and r["kind"] in ("approve", "reject")] if name else []
        action = "open" if not fate else "rejected" if fate[-1]["kind"] == "reject" else \
            fate[-1].get("type") if fate[-1].get("type") in ACTIONS else "open"
        b = json.loads(blame) if blame else None
        out.append(_annoyance(i, score, _topic(score, json.loads(reasons or "[]")), _blamed(b),
                              U.model_key((b or {}).get("model")) or "unknown", action))
    return out


_NO_SKILLS = ("patterns found: n/a", "skills drafted: n/a", "skills approved: n/a", "skills rejected: n/a")


def render(month, cur, prev, versions, effect=(), usage=(), switches=(), skills=_NO_SKILLS, feedback=(), annoyances=(), check=(), follow=()):
    """Fixed template. Every label is static; every value is a number, P1..Pn, a version string or (in the
    Rule effect lines, F44) a watched rule name."""
    L = [f"# Mozuk monthly report {month}", ""]
    for label, key in (("sessions", "sessions"), ("requests", "requests"),
                       ("corrections per 100 requests", "per100"), ("mean outcome score", "mean_score")):
        L.append(f"{label}: {_num(cur[key])} (change {_delta(cur[key], prev[key])})")
    L.append("projects: " + str(len(cur["by_project"])))
    top, rest = cur["by_project"][:TOP_PROJECTS], sum(cur["by_project"][TOP_PROJECTS:])
    L.append("sessions by project: " + (", ".join([f"P{i}={n}" for i, n in enumerate(top, 1)] + ([f"others={rest}"] if rest else [])) or "-"))
    L += ["", "## Outcome signals (sessions with the signal)"]
    for k in SIGNALS:
        n, s = cur["signals"][k], cur["sessions"]
        L.append(f"signal {k}: count {n}, share {round(n / s, 2) if s else '-'} "
                 f"(change {_delta(n, prev['signals'][k])})")
    L += ["", "## Delegations by agent type"]
    for k, v in cur["agents"].items():
        L.append(f"agent {k}: count {v['count']}, mean score {_num(v['mean'])}, unknown {v['unknown']} "
                 f"(change {_delta(v['count'], prev['agents'][k]['count'])})")
    L += ["", "## Skills", *skills]
    if annoyances:
        L += ["", "## Top 5 annoyances and what was done about each", *annoyances]
    if check:
        L += ["", "## Frustration check", *check]
    if follow:
        L += ["", "## Follow-ups", *follow]
    if effect:
        L += ["", "## Rule effect (requests matching the rule's source patterns, per session)", *effect]
    if usage:
        L += ["", "## Usage", *usage]
    if switches:
        L += ["", "## Automatic model switches", *switches]
    L += ["", "## Versions",
          f"embedding model: {versions['embedder']}", f"parser version: {versions['parser']}"]
    if "judge" in versions:
        L += ["", "## Judge", f"judge: {versions['judge']}"]
    if feedback:
        L += ["", "## Feedback", *feedback]
    return "\n".join(L) + "\n"


def _words(text):
    return set(_WORD.findall(text.lower()))


def empty_stats():
    return {"sessions": 0, "requests": 0, "per100": None, "mean_score": None, "by_project": [],
            "signals": dict.fromkeys(SIGNALS, 0),
            "agents": {a: {"count": 0, "unknown": 0, "mean": None} for a in (*BUILTIN_AGENTS, "custom")}}


def template_words():
    from mozuk.forge.ruleeffect import lines
    full = {**empty_stats(), "by_project": [1] * (TOP_PROJECTS + 1)}  # shows the "others" label too
    side = {"sessions": 0, "matches": 0, "rate": None}
    effect = lines([{"rule": "x", "stale": True}, {"rule": "x", "unreachable": True},
                    {"rule": "x", "since": "2000-01-01", "before": side, "after": side, "change": None, "too_few": True}])
    row = {**dict.fromkeys(U.TOKENS, 1), "session_id": "x", "sub": 0, "ts": "2000-01-03", "day": "2000-01-03"}
    rows = [{**row, "model": m, "agent": a} for m in (*U.PRICES, "x") for a in ("main", *BUILTIN_AGENTS, "x")]
    section = usage_section("2000-01", rows, [row["day"]])
    switched = [line for routers, default in (([], None), (["x"], next(iter(U.PRICES))))  # both wordings
                for line in S.section("2000-01", rows, [], routers, default)]
    said = [f"feedback 2000-01: {w}" for w in F.VALUE]
    annoyed = [_annoyance(1, 1, t, "+".join((*BLAME_TOOLS, "mcp", "other", "none")), "unknown", a)
               for t in TOPICS for a in ACTIONS]
    asked = [line for p in ({"high": [0, 0], "mid": [0, 0]}, {"high": [1, 1], "mid": [1, 1]})
             for line in frcheck.lines("2000-01", [{"id": "fc01", "score": 7}], p)]
    return set().union(*(_words(render("2000-01", full, empty_stats(), {"embedder": "", "parser": "", "judge": j},
                                       effect, [*section, _automation_text(1, 1, 1)], switched, feedback=said, annoyances=annoyed,
                                       check=asked,
                                       follow=[x for v in FOLLOW_UPS.values() for x in v] + D.follow_lines(1, 1)))
                         for j in ("uncalibrated", "calibrated")))


def deny_words(conn):
    """Words of every request plus project and session ids, minus the fixed template vocabulary."""
    own = template_words()
    bag = set()
    for (t,) in conn.execute("SELECT text FROM request"):
        bag |= _words(t or "")
    for (p,) in conn.execute("SELECT DISTINCT project FROM session"):
        bag |= _words(p or "")
    return bag - own


def deny_ids(conn):
    """Whole strings that must never appear: project names and session ids (3 or more chars)."""
    out = set()
    for sql in ("SELECT DISTINCT project FROM session", "SELECT DISTINCT session_id FROM session"):
        out |= {r[0].lower() for r in conn.execute(sql) if r[0] and len(r[0]) >= 3}
    return out


def scan(text, words=(), ids=()):
    """-> list of reasons (never the matched text); empty when clean."""
    why = [name for rx, name in _DENY if rx.search(text)]
    low = text.lower()
    if _words(text) & set(words):
        why.append("request or project word")
    if any(i in low for i in ids):
        why.append("project name or id")
    return why


def build_report(data_dir, month, cfg=None):
    """Return (text, reasons). reasons is non-empty when the deny-list matches; callers must not write then."""
    from mozuk import models
    from mozuk.forge.embed import EmbedError
    from mozuk.forge.ruleeffect import lines, load_watch, measure
    judge = {"judge": judge_state({"data_dir": data_dir, **cfg})} if cfg is not None else {}  # no cfg: no judge line (state needs the config)
    said = []  # F38: the word only, for the newest feedback month up to the report month; never the notes
    if cfg is not None:
        entries = {m: e for m, e in F.read_feedback(F.lab_repo(cfg))[0].items() if m <= month}
        if entries:
            last = max(entries)
            said = [f"feedback {last}: {F.verdicts(data_dir, {last: entries[last]})[last]}"]
    check = []
    if cfg is not None:  # R15: draws the month's sample once (local files under the data folder)
        items = frcheck.sample(data_dir, month)
        check = frcheck.lines(month, items, frcheck.precision(data_dir, F.lab_repo(cfg), month))
    cfg = cfg or {}
    effect = []
    if load_watch(data_dir):
        try:
            effect = measure({**cfg, "data_dir": data_dir})
        except EmbedError:  # Ollama down: the report still goes out, the rule lines say so
            effect = [{"rule": r, "unreachable": True} for r in sorted(load_watch(data_dir))]
    conn = _open_ro(data_dir)
    try:
        cur = month_stats(conn, month)
        prev = month_stats(conn, previous_month(month))
        pv = conn.execute("SELECT value FROM meta WHERE key='parser_version'").fetchone()
        rows, hit_days = U.load(conn)
        auto = automation_ids(conn)
        scripted = [r for r in rows if r["session_id"] in auto]
        rows = [r for r in rows if r["session_id"] not in auto]
        routers, default = S.settings(cfg)
        text = render(month, cur, prev, {"embedder": models.resolve(cfg, "embed")["model"], "parser": pv[0] if pv else "-", **judge},
                      lines(effect), usage_section(month, rows, hit_days, cfg) + automation_line(conn, month, scripted, cfg),
                      S.section(month, rows, U.load_model_cmds(conn), routers, default, cfg),
                      skill_lines(conn, data_dir, month), said, annoyance_lines(conn, data_dir, month), check,
                      (*FOLLOW_UPS.get(month, ()), *D.follow_lines(*D.pending(data_dir))))
        names = _words(" ".join([*(r["rule"] for r in effect), *routers]))  # watched rule and router names are meant to be in the report
        return text, scan(text, deny_words(conn) - names, deny_ids(conn))
    finally:
        conn.close()


def guard_path(root, path):
    """F39: only reports/monthly/ and feedback/ under root may be written."""
    p, r = Path(path).resolve(), Path(root).resolve()
    if not any(p.is_relative_to(r / d) for d in ALLOWED_DIRS):
        raise ReportBlocked("write outside the allowed folders refused")
    return p


def write_report(root, month, text, reasons=()):
    if reasons:
        raise ReportBlocked("deny-list matched: " + ", ".join(reasons))
    p = guard_path(root, Path(root) / "reports" / "monthly" / f"{check_month(month)}.md")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def _tail(url):
    parts = re.split(r"[/:\\]+", url.strip().removesuffix(".git").rstrip("/\\"))
    return "/".join(parts[-2:]).lower()


def remote_ok(repo, lab_remote=DEFAULT_LAB_REMOTE):
    r = _git(repo, "remote", "get-url", "origin")
    return bool(lab_remote) and r.returncode == 0 and _tail(r.stdout) == lab_remote.lower()


def push_report(repo, path, month, lab_remote=DEFAULT_LAB_REMOTE, dry_run=False):
    """F35: add that one path, commit, push. Returns a one-line status; raises ReportBlocked on refusal."""
    p = guard_path(repo, path)
    if not remote_ok(repo, lab_remote):
        raise ReportBlocked("origin is not the configured private lab remote")
    why = scan(p.read_text(encoding="utf-8"))
    if why:
        raise ReportBlocked("deny-list matched in file: " + ", ".join(why))
    if dry_run:
        return "dry run: remote ok, file clean, nothing committed or pushed"
    # `push origin HEAD` sends every unpushed commit; the task may push only the report (forge-ship)
    r = _git(repo, "push", "--dry-run", "--porcelain", "origin", "HEAD")
    if r.returncode or "[up to date]" not in r.stdout:
        raise ReportBlocked("the branch has unpushed commits (or the remote is unreachable); nothing committed. "
                            "Push or ask about them first, then run the report again")
    rel = p.relative_to(Path(repo).resolve()).as_posix()
    for args in (("add", "--", rel), ("commit", "-m", f"Monthly report {month}", "--", rel)):
        r = _git(repo, *args)
        if r.returncode:
            _git(repo, "reset", "-q", "--", rel)
            raise ReportBlocked(f"git {args[0]} failed (file kept, not pushed): "
                                + ((r.stderr or r.stdout).strip().splitlines() or ["no output"])[-1][:200])
    r = _git(repo, "push", "origin", "HEAD")
    if r.returncode:
        raise ReportBlocked("git push failed (file kept, committed locally): "
                            + ((r.stderr or r.stdout).strip().splitlines() or ["no output"])[-1][:200])
    return f"pushed Monthly report {month}"
