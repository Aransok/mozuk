# SPDX-License-Identifier: AGPL-3.0-or-later
"""Skill lifecycle tracking (F31): per skill uses, outcome used vs baseline, corrections while active.

Reads the archive (via the parser's reader) for Skill tool calls and slash-command loads and keeps them in the
brain table `skill_use` (column `via` is 'tool' or 'command'), rescanning a file only when its size changed.
It only reports flags and usage, it never touches a skill.
"""
import json
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import zstandard

from mozuk.forge.parse import _blocks, _read, brain_path
from mozuk.forge.playbook import extra_sources, plugin_skills

RETIRE_DAYS = 60
UPDATE_CORRECTIONS = 2

_TABLES = """
CREATE TABLE IF NOT EXISTS skill_scan(archive_path TEXT PRIMARY KEY, size INTEGER);
CREATE TABLE IF NOT EXISTS skill_use(
    session_id TEXT, archive_path TEXT, line INTEGER, ts TEXT, skill TEXT, via TEXT NOT NULL DEFAULT 'tool');
"""
_CMD = re.compile(r"<command-name>\s*/?([^<\s]+)\s*</command-name>")
_BASE = re.compile(r"Base directory for this skill:\s*(\S[^\r\n]*)")


def _migrate(conn):
    """A brain made before `via` existed: add the column (old rows are 'tool') and rescan once for slash commands."""
    if "via" not in {r[1] for r in conn.execute("PRAGMA table_info(skill_use)")}:
        conn.execute("ALTER TABLE skill_use ADD COLUMN via TEXT NOT NULL DEFAULT 'tool'")
        conn.execute("DELETE FROM skill_scan")


def _skill_uses(lines, sidechain=False):
    """[(line, ts, skill, via)] for main-thread (all lines with `sidechain`) Skill tool calls (via 'tool') and
    slash-command loads ('command').

    A command is a user message with <command-name>/x</command-name>, counted once per name per message. A
    "Base directory for this skill" message is a load too. Dedupe rule: a turn runs from one real user prompt
    (user, not meta, has text) to the next; per skill and turn, tool calls always count, and command or
    base-directory loads together count once, and not at all when the turn already has a tool call for that skill
    (a command message is followed by its own base-directory message, a Skill tool call by one too).
    """
    tools, loads, turn = [], [], 0  # loads: (line, ts, skill, turn)
    for n, ln in enumerate(lines, 1):
        if '"Skill"' not in ln and '"user"' not in ln:
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(obj, dict) or (obj.get("isSidechain") and not sidechain):
            continue
        ts = obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None
        if obj.get("type") == "assistant":
            for b in _blocks(obj):
                inp = b.get("input")
                if b.get("type") == "tool_use" and b.get("name") == "Skill" and isinstance(inp, dict) \
                        and isinstance(inp.get("skill"), str) and inp["skill"].strip():
                    tools.append((n, ts, inp["skill"].strip().lstrip("/"), turn))
        elif obj.get("type") == "user":
            text = "\n".join(b["text"] for b in _blocks(obj) if b.get("type") == "text" and isinstance(b.get("text"), str))
            if text and not obj.get("isMeta"):
                turn += 1
            for name in dict.fromkeys(_CMD.findall(text)):
                loads.append((n, ts, name, turn))
            for path in _BASE.findall(text):
                loads.append((n, ts, re.split(r"[\\/]", path.strip().rstrip("\\/"))[-1], turn))
    norm = lambda sk: sk.split(":")[-1]  # noqa: E731
    has_tool = {(t, norm(sk)) for _, _, sk, t in tools}
    out = [(n, ts, sk, "tool") for n, ts, sk, _ in tools]
    seen = set()
    for n, ts, sk, t in loads:
        key = (t, norm(sk))
        if key in has_tool or key in seen:
            continue
        seen.add(key)
        out.append((n, ts, sk, "command"))
    return sorted(out)


def _scan(conn, archive_root):
    """Bring skill_use up to date with the sessions in the brain."""
    sessions = {r[1]: r[0] for r in conn.execute("SELECT session_id, archive_path FROM session")}
    done = dict(conn.execute("SELECT archive_path, size FROM skill_scan"))
    with conn:
        for apath in set(done) - set(sessions):
            conn.execute("DELETE FROM skill_use WHERE archive_path=?", (apath,))
            conn.execute("DELETE FROM skill_scan WHERE archive_path=?", (apath,))
        for apath, sid in sessions.items():
            p = Path(archive_root) / apath
            try:
                size = p.stat().st_size
                if done.get(apath) == size:
                    continue
                calls = _skill_uses(_read(p))
            except (OSError, zstandard.ZstdError):
                continue
            conn.execute("DELETE FROM skill_use WHERE archive_path=?", (apath,))
            conn.executemany("INSERT INTO skill_use(session_id, archive_path, line, ts, skill, via) VALUES(?,?,?,?,?,?)",
                             [(sid, apath, *c) for c in calls])
            conn.execute("INSERT OR REPLACE INTO skill_scan VALUES(?,?)", (apath, size))


def _when(ts):
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _installed(conn):
    """Names of indexed skills (rule_file kind 'skill'), [] when the playbook index is absent."""
    try:
        paths = [r[0] for r in conn.execute("SELECT path FROM rule_file WHERE kind='skill'")]
    except sqlite3.OperationalError:
        return []
    return sorted({p.rstrip("/").split("/")[-2] for p in paths if p.endswith("/SKILL.md") and p.count("/") >= 2})


def _connect(brain_dir, archive_root):
    conn = sqlite3.connect(brain_path(brain_dir), timeout=30)
    try:
        conn.executescript(_TABLES)
        _migrate(conn)
        _scan(conn, archive_root)
    except BaseException:
        conn.close()
        raise
    return conn


def skill_status(brain_dir, archive_root=None, now=None, installed=None):
    """-> {"skills": [per-skill dict, sorted by name], "never_used": [installed skill names], "baseline": float|None}.

    Per skill: uses (sessions where it loaded), last_used (ISO), mean_used and mean_other (mean session
    score of sessions with / without it; None when unknown), corrections_active (corrections after the
    first load in those sessions), flags (subset of "retire?", "needs update"). Tool calls and slash commands
    both count; a command counts only when its skill name is in `installed` (default: the indexed skills).
    """
    now = now or datetime.now(timezone.utc)
    archive_root = archive_root or Path(brain_dir) / "archive"
    conn = _connect(brain_dir, archive_root)
    try:
        installed = _installed(conn) if installed is None else sorted(installed)
        try:
            scores = dict(conn.execute("SELECT session_id, score FROM session_score"))
        except sqlite3.OperationalError:
            scores = {}
        first = defaultdict(dict)  # skill -> session -> (first load line)
        last = {}
        for sid, line, ts, skill, via in conn.execute(
                "SELECT session_id, line, ts, skill, via FROM skill_use ORDER BY line"):
            if via == "command" and skill.split(":")[-1] not in installed:
                continue
            first[skill].setdefault(sid, line)
            w = _when(ts)
            if w and (skill not in last or w > last[skill][0]):
                last[skill] = (w, ts)
        cors = defaultdict(list)
        for sid, line in conn.execute("SELECT session_id, line FROM correction"):
            cors[sid].append(line)
    finally:
        conn.close()
    mean = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731
    baseline = mean(list(scores.values()))
    out = []
    for skill in sorted(first):
        sess = first[skill]
        used = [scores[s] for s in sess if s in scores]
        other = [v for s, v in scores.items() if s not in sess]
        active = sum(1 for s, ln in sess.items() for c in cors[s] if c > ln)
        flags = []
        if skill in last and last[skill][0] < now - timedelta(days=RETIRE_DAYS):
            flags.append("retire?")
        if active >= UPDATE_CORRECTIONS:
            flags.append("needs update")
        out.append(dict(skill=skill, uses=len(sess), last_used=last.get(skill, (None, None))[1],
                        mean_used=mean(used), mean_other=mean(other), corrections_active=active, flags=flags))
    seen = {s.split(":")[-1] for s in first}
    return {"skills": out, "never_used": [s for s in installed if s not in seen], "baseline": baseline}


def _description(path):
    """The frontmatter `description` of a SKILL.md ('' when absent); handles quotes and indented continuation lines."""
    try:
        lines = Path(path).read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    if not lines or lines[0].strip() != "---":
        return ""
    for i, ln in enumerate(lines[1:], 1):
        if ln.strip() == "---":
            break
        if ln.startswith("description:"):
            val = ln[len("description:"):].strip()
            parts = [] if val in ("", ">", "|", ">-", "|-", ">+", "|+") else [val]
            for nxt in lines[i + 1:]:
                if not nxt.startswith((" ", "\t")):
                    break
                parts.append(nxt.strip())
            d = " ".join(parts)
            return d[1:-1] if len(d) > 1 and d[0] == d[-1] and d[0] in "\"'" else d
    return ""


def _installed_skills(cfg):
    """[{skill, plugin, path}] for <claude_home>/skills/*/SKILL.md and every installed plugin's skills (read-only).
    shortcut: usage is matched by skill name only, so two plugins with the same skill name share their uses."""
    out, seen = [], set()
    home = Path(cfg.get("claude_home") or Path.home() / ".claude")
    for prefix, folder, kind, layout in extra_sources({"claude_home": home}):
        if kind != "skill" or layout not in ("dirs", "plugin") or not folder.is_dir():
            continue
        plugin = "user" if prefix.startswith("~") else prefix[len("<plugin:"):].split(">")[0]
        found = plugin_skills(prefix, folder) if layout == "plugin" else [
            (None, d / "SKILL.md", d.name) for d in sorted(folder.iterdir())
            if d.is_dir() and not d.name.startswith(".") and (d / "SKILL.md").is_file()]
        for _, f, name in found:
            if (plugin, name) not in seen:
                seen.add((plugin, name))
                out.append(dict(skill=name, plugin=plugin, path=f))
    return out


def _plugin_installed_at(home):
    """plugin key -> earliest installedAt (datetime) from installed_plugins.json."""
    try:
        data = json.loads((Path(home) / "plugins" / "installed_plugins.json").read_text("utf-8")).get("plugins", {})
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for name, installs in data.items():
        dates = [d for d in (_when(i.get("installedAt")) for i in installs if isinstance(i, dict))] \
            if isinstance(installs, list) else []
        if dates:
            out[name] = min(dates)
    return out


def _first_seen(archive_root):
    """skill name -> datetime of the first definition snapshot that held its SKILL.md (index.sqlite, read-only)."""
    out = {}
    try:
        conn = sqlite3.connect((Path(archive_root) / "index.sqlite").resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    except sqlite3.Error:
        return out
    try:
        for path, ts in conn.execute(
                "SELECT i.path, MIN(s.ts) FROM definition_snapshot_item i JOIN definition_snapshot s "
                "ON s.id = i.snapshot_id WHERE i.path LIKE '%SKILL.md' GROUP BY i.path"):
            m = re.search(r"[/\\]skills[/\\]([^/\\]+)[/\\]SKILL\.md$", path or "")
            if m and ts is not None:
                d = datetime.fromtimestamp(ts, timezone.utc)
                out[m.group(1)] = min(d, out.get(m.group(1), d))
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return out


def skill_report(brain_dir, cfg, archive_root=None):
    """Usage and cost of installed skills -> {"used": [...], "never_used": [...], "unmatched_commands": int, "tokens": {...}}.

    used: per skill uses (tool + command), tool, command, sessions, last_used (ISO), most used first.
    never_used: installed skills with 0 uses: skill, plugin, since (YYYY-MM-DD), since_source ('installedAt',
    'snapshot' or 'mtime', the earliest of the first two, mtime only when neither exists; mtime is the weakest),
    desc_tokens (description chars / 4). tokens.total_unused is the sum over the never-used skills;
    tokens.mean_per_session averages, over all parsed sessions, the sum for skills whose `since` is not after the
    session start. An ESTIMATE from description length, not measured from any session context.
    Commands whose name is not an installed skill are only counted (unmatched_commands, also saved in brain meta).
    """
    archive_root = archive_root or Path(brain_dir) / "archive"
    skills = _installed_skills(cfg)
    names = {s["skill"] for s in skills}
    conn = _connect(brain_dir, archive_root)
    try:
        use = defaultdict(lambda: dict(tool=0, command=0, sessions=set(), last=None))
        unmatched = 0
        for sid, ts, skill, via in conn.execute("SELECT session_id, ts, skill, via FROM skill_use"):
            name = skill.split(":")[-1]
            if via == "command" and name not in names:
                unmatched += 1
                continue
            u = use[name]
            u[via] += 1
            u["sessions"].add(sid)
            w = _when(ts)
            if w and (u["last"] is None or w > u["last"][0]):
                u["last"] = (w, ts)
        starts = [_when(r[0]) for r in conn.execute("SELECT started FROM session")]
        try:
            with conn:
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('skill_unmatched_commands', ?)", (str(unmatched),))
        except sqlite3.OperationalError:
            pass  # a brain with no meta table yet
    finally:
        conn.close()
    used = sorted(({"skill": n, "uses": u["tool"] + u["command"], "tool": u["tool"], "command": u["command"],
                    "sessions": len(u["sessions"]), "last_used": u["last"][1] if u["last"] else None}
                   for n, u in use.items()), key=lambda r: (-r["uses"], r["skill"]))
    home = cfg.get("claude_home") or Path.home() / ".claude"
    plugin_at, seen_at = _plugin_installed_at(home), _first_seen(archive_root)
    never = []
    for s in skills:
        if s["skill"] in use:
            continue
        cands = []
        if s["plugin"] in plugin_at:
            cands.append((plugin_at[s["plugin"]], "installedAt"))
        if s["skill"] in seen_at:
            cands.append((seen_at[s["skill"]], "snapshot"))
        if not cands:
            cands.append((datetime.fromtimestamp(s["path"].stat().st_mtime, timezone.utc), "mtime"))
        since, src = min(cands)
        never.append(dict(skill=s["skill"], plugin=s["plugin"], since=since.strftime("%Y-%m-%d"), since_source=src,
                          desc_tokens=(len(_description(s["path"])) + 3) // 4, _since=since))
    total = sum(r["desc_tokens"] for r in never)
    per = [sum(r["desc_tokens"] for r in never if st is None or r["_since"] <= st) for st in starts]
    for r in never:
        del r["_since"]
    never.sort(key=lambda r: (r["plugin"], r["skill"]))
    return {"used": used, "never_used": never, "unmatched_commands": unmatched,
            "tokens": {"total_unused": total, "mean_per_session": round(sum(per) / len(per), 1) if per else None,
                       "sessions": len(per), "estimate": "description chars / 4, not measured from session context"}}
