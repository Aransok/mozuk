# SPDX-License-Identifier: AGPL-3.0-or-later
"""`mozuk why <file>`: why is this file like this? (spec: specs/why.md). One answer from three places, newest first:
the sessions that talked about the file (the index), the decisions that name it, and its git commits. Read-only,
scrubbed, under 4,000 B so it also fits an MCP answer.
"""
import re
import subprocess
from pathlib import Path

MAX_BYTES = 3800
SNIP = 160
LIMIT = 12


def _snip(text, needle):
    """The part of the text around the first mention of the file name."""
    t = " ".join((text or "").split())
    i = t.lower().find(needle.lower())
    start = max(0, i - 60) if i >= 0 else 0
    s = t[start:start + SNIP]
    return ("..." if start else "") + s + ("..." if start + SNIP < len(t) else "")


def sessions(cfg, name, project=None, limit=LIMIT):
    """[(ts, source, role, snippet, id)] of chunks that mention the file name (its last path part)."""
    from mozuk import handoff
    from mozuk import history_index as hi
    if not hi.index_file(cfg["data_dir"]).is_file():
        return []
    words = re.findall(r"\w+", name.lower())
    if not words:
        return []
    conn = hi.open_db(cfg["data_dir"])
    try:
        own = hi.own_docs(conn)  # the session asking never counts as a mention of the file (its prompt names it)
        sql = ("SELECT c.id, c.doc_id, c.ts, c.source, c.role, c.text, c.project FROM chunk_fts f JOIN chunk c ON c.rowid = f.rowid "
               "WHERE chunk_fts MATCH ? AND c.role != 'summary'")
        args = ['"' + " ".join(words) + '"']
        if project:
            sql += f" AND {handoff._PROJ.replace('project', 'c.project')} = ?"
            args.append(handoff.project_key(project))
        rows = conn.execute(sql + " ORDER BY c.ts DESC LIMIT 200", args).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        if r["doc_id"] in own or name.lower() not in (r["text"] or "").lower():
            continue  # the words matched but not the name itself (cart js vs cart.js)
        out.append((str(r["ts"])[:10], r["source"], r["role"], _snip(r["text"], name), r["id"]))
        if len(out) >= limit:
            break
    return out


def decisions(cfg, name, limit=6):
    from mozuk import decisions as dec
    from mozuk import history_index as hi
    if not hi.index_file(cfg["data_dir"]).is_file():
        return []
    conn = dec.open_db(cfg["data_dir"])
    try:
        rows = conn.execute("SELECT ts, text, superseded_by FROM decision WHERE IFNULL(real,'') != 'n' "
                            "AND instr(lower(text), ?) > 0 ORDER BY ts DESC LIMIT ?", (name.lower(), limit)).fetchall()
    finally:
        conn.close()
    return [(str(r[0])[:10], " ".join(r[1].split())[:SNIP], bool(r[2])) for r in rows]


def commits(path, limit=8, runner=subprocess.run):
    """[(date, short hash, subject)] from git log --follow; [] outside a repo or without git."""
    p = Path(path)
    try:
        r = runner(["git", "-C", str(p.parent if p.parent.exists() else Path.cwd()), "log", "--follow",
                    f"-n{limit}", "--format=%ad%x09%h%x09%s", "--date=short", "--", p.name],
                   capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if r.returncode:
        return []
    return [tuple(line.split("\t", 2)) for line in r.stdout.splitlines() if line.count("\t") >= 2]


def answer(cfg, path, project=None, runner=subprocess.run):
    from mozuk.scrub import scrub_text
    name = Path(str(path).replace("\\", "/")).name
    s, d, c = sessions(cfg, name, project), decisions(cfg, name), commits(path, runner=runner)
    out = [f"why {name}: {len(s)} session mention(s), {len(d)} decision(s), {len(c)} commit(s), newest first"]
    if d:
        out.append("decisions:")
        out += [f"  {ts} {'(reversed) ' if rev else ''}{t}" for ts, t, rev in d]
    if c:
        out.append("commits:")
        out += [f"  {ts} {h} {subj[:120]}" for ts, h, subj in c]
    if s:
        out.append("sessions (mozuk_get <id> for the full text):")
        out += [f"  {ts} {src} {role} id={cid}\n    {snip}" for ts, src, role, snip, cid in s]
    if not (s or d or c):
        out.append("nothing in your history, decisions or git log names this file")
    kept = []
    for line in out:
        if len(("\n".join(kept + [line])).encode()) > MAX_BYTES:
            kept.append("(more: narrow with --project)")
            break
        kept.append(line)
    return scrub_text("\n".join(kept))[0]


def run(cfg, path, project=None, out=print):
    out(answer(cfg, path, project))
    return 0
