# SPDX-License-Identifier: AGPL-3.0-or-later
"""Session-start handoff block: where this repo stood, from the history index (project + recency, no keyword search)."""
import datetime
import re
from pathlib import Path

from . import decisions
from . import history_index as hi
from . import report

MAX_CHARS = 1000  # about 250 tokens by hi._tokens, under the 300 cap
STALE_DAYS = 1
_NEXT = re.compile(r"\bnext(?: step)?s?[:,]\s*(.+)", re.I)  # "Next step: x", "Next, x"


def project_key(cwd):
    r"""A repo path in one form: '/' separators, no trailing slash, lower case. The index stores the session's cwd as
    Claude Code wrote it (c:\work space\repo); a hook's cwd may differ in case and separators."""
    from .paths import norm_project
    return norm_project(cwd)  # long form first: an 8.3 short path or a junction names the same repo


_PROJ = r"lower(replace(project, '\', '/'))"  # project_key in SQL


def _when(ts):
    t = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def _clip(s, n):
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 3] + "..."


def _last_task(conn, doc_id):
    r = conn.execute("SELECT text FROM chunk WHERE doc_id=? AND role='summary' LIMIT 1", (doc_id,)).fetchone()
    for role in ("user", "assistant"):  # a scripted or unarchived session may hold only replies
        if r is not None:
            break
        r = conn.execute("SELECT text FROM chunk WHERE doc_id=? AND role=? ORDER BY line DESC, part DESC LIMIT 1",
                         (doc_id, role)).fetchone()
    return r["text"] if r else ""


def block(cfg, cwd, now=None):
    """The handoff text for the repo at cwd, or None when the index holds nothing for it."""
    if not hi.index_file(cfg["data_dir"]).is_file():
        return None
    key = project_key(cwd)
    conn = decisions.open_db(cfg["data_dir"])
    try:
        last = conn.execute(f"SELECT doc_id, MAX(ts) AS ts FROM chunk WHERE {_PROJ}=? AND role!='summary' "
                            "GROUP BY doc_id ORDER BY ts DESC LIMIT 1", (key,)).fetchone()
        if last is None or last["ts"] is None:
            return None
        newest = conn.execute("SELECT MAX(ts) FROM chunk").fetchone()[0]
        task = _last_task(conn, last["doc_id"])
        decs = [(r["ts"], r["source"], r["cid"] or r["id"], r["text"]) for r in conn.execute(
            "SELECT d.ts, d.source, d.id, d.text, (SELECT c.id FROM chunk c WHERE c.source=d.source AND "
            "c.doc_id=d.doc_id AND c.line=d.line ORDER BY c.part LIMIT 1) AS cid FROM decision d "
            f"WHERE d.real='y' AND d.superseded_by IS NULL AND {_PROJ.replace('project', 'd.project')}=? "
            "ORDER BY d.ts DESC, d.line DESC LIMIT 3", (key,))]
    finally:
        conn.close()
    now = now or datetime.datetime.now(datetime.timezone.utc)
    note = cwd_note = None
    path = Path(cwd) / ".claude" / "notes.md"  # optional manual notes; Mozuk owns the handoff, nothing else writes this
    if path.is_file():
        mtime = datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.timezone.utc)
        if mtime < _when(last["ts"]):
            cwd_note = f"notes.md from {mtime:%Y-%m-%d}; newer work since"
        else:
            note = path.read_text(encoding="utf-8", errors="replace")
    out = [f"mozuk handoff: last worked {last['ts'][:10]}"]
    if _when(newest) < now - datetime.timedelta(days=STALE_DAYS):
        out.append(f"history indexed until {newest[:10]}")
    if cwd_note:
        out.append(cwd_note)
    src = note if note is not None else task
    if task or note:
        out.append("last task: " + _clip(task or note, 160))
    nxt = _NEXT.search(src)
    if nxt:
        out.append("next step: " + _clip(nxt.group(1), 120))
    for ts, source, did, d in decs:  # date, source and id: the reader can open it and judge how old it is
        out.append(f"decision ({(ts or '')[:10]}, {source}, id={did}): " + _clip(d, 110))
    flag = None
    try:  # F2: one open contradiction in this repo, once per pair; never breaks the handoff
        from . import contradictions
        flag = contradictions.handoff_line(cfg, key)
    except Exception:  # noqa: BLE001 - a warning is optional, the handoff is not
        flag = None
    if flag:
        out.append(flag[0][:260])
    near = None
    try:  # F4: sessions Claude Code is about to delete, once per day; never breaks the handoff
        from . import coverage
        near = coverage.handoff_line(cfg, now.timestamp())
    except Exception:  # noqa: BLE001 - a warning is optional, the handoff is not
        near = None
    if near:
        out.append(near)
    out.append(f"notes: {path}; more: mozuk_history" if note is not None else "more: mozuk_history")
    text = "\n".join(out)[:MAX_CHARS]
    if flag and flag[0][:260] in text:
        contradictions.mark_warned(cfg["data_dir"], [flag[1]])
        report.record(cfg["data_dir"], "f2_warning")
    if near and near in text:
        coverage.mark_shown(cfg, now.timestamp())
    report.record(cfg["data_dir"], "handoff")
    return text


# "Where did we leave off" questions ask for the repo's recent sessions, not for a keyword hit (en, bg, bglat).
_RECENCY = re.compile(
    r"what (?:were|are) we (?:doing|working on|up to)|what was i (?:doing|working on)|where did we (?:leave off|stop|stand)"
    r"|where were we|left off|pick up where|what(?:'s| is) next|what next"
    r"|къде спряхме|къде бяхме|на какво работихме|на какво работим|какво правехме|какво следва|какво е следващото"
    r"|kude spryahme|kude byahme|na kakvo rabotihme|na kakvo rabotim|kakvo pravehme|kakvo sledva|kakvo e sledvashtoto")
_RECENCY_BARE = re.compile(  # too common inside other questions: only when the whole question is this short
    r"\bcontinue\b|last time|продължаваме|продължи|последния път|poslednia put|posledniya put|produlzhavame|produlzhi")
RECENT_CHARS = 1500  # about 375 tokens


def is_recency_question(query):
    q = " ".join(re.sub(r"[^\w\s']", " ", (query or "").lower()).split())
    words = len(q.split())
    return words <= 8 and (bool(_RECENCY.search(q)) or (words <= 4 and bool(_RECENCY_BARE.search(q))))


def recent(cfg, cwd, n=3, own=None):
    """The last n sessions of the repo at cwd, newest first, live rows included, the caller's own session left out.
    Returns (text, sessions) or None when the index holds nothing for the repo."""
    if not hi.index_file(cfg["data_dir"]).is_file():
        return None
    conn = decisions.open_db(cfg["data_dir"])
    try:
        own = hi.own_docs(conn) if own is None else own
        rows = [r for r in conn.execute(
            f"SELECT doc_id, MAX(ts) AS ts FROM chunk WHERE {_PROJ}=? AND role!='summary' GROUP BY doc_id "
            "ORDER BY ts DESC LIMIT ?", (project_key(cwd), n + len(own))) if r["doc_id"] not in own][:n]
        if not rows:
            return None
        newest = conn.execute("SELECT MAX(ts) FROM chunk").fetchone()[0]
        out = ["last sessions in this repo, newest first (from the index, not a keyword search):"]
        if _when(newest) < datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=STALE_DAYS):
            out.append(f"history indexed until {newest[:10]}")
        for i, r in enumerate(rows, 1):
            end = conn.execute("SELECT text FROM chunk WHERE doc_id=? AND role='assistant' "
                               "ORDER BY line DESC, part DESC LIMIT 1", (r["doc_id"],)).fetchone()
            out.append(f"{i}. {r['ts'][:10]} task: {_clip(_last_task(conn, r['doc_id']), 160)}"
                       + (f"\n   ended with: {_clip(end['text'], 160)}" if end else ""))
    finally:
        conn.close()
    return "\n".join(out)[:RECENT_CHARS], len(rows)
