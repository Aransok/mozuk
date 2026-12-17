# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per plugin and MCP server usage from every archived transcript, subagent files included.

Evidence: MCP tool calls, skill loads, subagent spawns and hook runs. Incremental by archive byte offset (like
usage.py); writes the tables `plugin_event` and `plugin_scan` in <data_dir>/sessions.brain. One row per event key,
so a rewritten (versioned) transcript counts nothing twice. Names are resolved to plugins at report time.
"""
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

from mozuk.forge.lifecycle import _skill_uses
from mozuk.forge.parse import _blocks, brain_path
from mozuk.forge.playbook import plugin_skills
from mozuk.forge.usage import _new_lines

HOOK_NOTE = "hook run counts are a lower bound: not every hook run leaves a transcript line"
_HOOK_TYPES = ("hook_success", "hook_blocking_error", "hook_cancelled")
_TABLES = """
CREATE TABLE IF NOT EXISTS plugin_scan(archive_path TEXT PRIMARY KEY, bytes INTEGER);
CREATE TABLE IF NOT EXISTS plugin_event(key TEXT PRIMARY KEY, kind TEXT, name TEXT, session_id TEXT, ts TEXT);
"""


def _events(lines, sid):
    """-> [(key, kind, name, session id, ts)]; kind is 'mcp', 'agent', 'hook', 'tool' (Skill call) or 'command'."""
    out, objs = [], {}
    for n, ln in enumerate(lines, 1):
        if '"tool_use"' not in ln and "hook" not in ln:
            continue
        try:
            o = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(o, dict):
            continue
        ts, hooks = o.get("timestamp"), []
        if o.get("type") == "assistant":
            for i, b in enumerate(_blocks(o)):
                if b.get("type") != "tool_use":
                    continue
                name, inp = str(b.get("name")), b.get("input")
                key = f"t:{b.get('id') or (str(o.get('uuid')) + ':' + str(i))}"
                if name.startswith("mcp__"):
                    out.append((key, "mcp", name, sid, ts))
                elif name in ("Agent", "Task") and isinstance(inp, dict) and isinstance(inp.get("subagent_type"), str):
                    out.append((key, "agent", inp["subagent_type"], sid, ts))
        elif o.get("type") == "attachment" and isinstance(a := o.get("attachment"), dict) and a.get("type") in _HOOK_TYPES:
            err = a.get("blockingError")
            cmd = a.get("command") or (err.get("command") if isinstance(err, dict) else None)
            hooks.append((a.get("toolUseID"), a.get("hookEvent"), cmd))
        elif o.get("type") == "system" and o.get("subtype") == "stop_hook_summary":
            hooks += [(o.get("toolUseID"), "Stop", h.get("command")) for h in o.get("hookInfos") or []
                      if isinstance(h, dict)]
        for tid, event, cmd in hooks:
            if isinstance(cmd, str) and cmd:
                # a Stop hook shows up as an attachment and again in the summary: same key for both
                event = "Stop" if "Stop" in str(event) else event
                out.append((f"h:{sid}:{tid or o.get('uuid') or n}:{event}:{cmd}", "hook", cmd, sid, ts))
    # shortcut: a slash command and its base-directory message split over two archive appends count twice
    for n, ts, skill, via in _skill_uses(lines, sidechain=True):
        if n not in objs:
            objs[n] = json.loads(lines[n - 1])
        out.append((f"s:{objs[n].get('uuid') or sid + ':' + str(ts)}:{via}:{skill}", via, skill, sid, ts))
    return out


def _scan(conn, root):
    done = dict(conn.execute("SELECT archive_path, bytes FROM plugin_scan"))
    for p in sorted(root.rglob("*.jsonl*.zst")):
        parts = p.relative_to(root).parts
        if len(parts) < 3:  # not a transcript tree
            continue
        apath = p.relative_to(root).as_posix()
        size, offset = p.stat().st_size, done.get(apath, 0)
        if size == offset:
            continue
        lines, end = _new_lines(p, offset if offset < size else 0)
        with conn:
            conn.executemany("INSERT OR IGNORE INTO plugin_event VALUES(?,?,?,?,?)", _events(lines, parts[2]))
            conn.execute("INSERT OR REPLACE INTO plugin_scan VALUES(?,?)", (apath, end))


def _json(path):
    try:
        data = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _commands(node):
    """Every "command" string anywhere in a hooks declaration, and every statusMessage: a hook that has one is
    logged with that text in the transcript's command field (seen for caveman, 2026-12-04)."""
    if isinstance(node, dict):
        for k in ("command", "statusMessage"):
            if isinstance(node.get(k), str):
                yield node[k]
        node = list(node.values())
    if isinstance(node, list):
        for v in node:
            yield from _commands(v)


def _surfaces(key, root):
    """-> (skill names, hook command strings, has any surface that can leave a transcript trace, has hooks)."""
    manifest = _json(root / ".claude-plugin" / "plugin.json")
    declared = manifest.get("hooks")
    hooks_file = _json(root / "hooks" / "hooks.json")
    hooks = [hooks_file.get("hooks")]
    for d in declared if isinstance(declared, list) else [declared]:
        if isinstance(d, str):  # a path to another hooks file
            f = (root / d).resolve()
            hooks.append(_json(f).get("hooks") if f.is_relative_to(root.resolve()) else None)
        else:
            hooks.append(d)
    commands = set(_commands(hooks))
    skills = {name for _, _, name in plugin_skills(f"<plugin:{key}>/", root)} if root.is_dir() else set()
    other = any(manifest.get(k) for k in ("commands", "agents", "mcpServers")) or (root / ".mcp.json").is_file() \
        or any((root / d).is_dir() and any((root / d).rglob("*.md")) for d in ("commands", "agents"))
    return skills, commands, bool(skills or commands or other), bool(commands or hooks_file.get("modules"))


def _enabled_plugins(home):
    """plugin key (name@marketplace) -> _surfaces of every enabled installed plugin.
    shortcut: only the user settings.json is read, a plugin enabled by one project's settings alone is not listed."""
    enabled = _json(home / "settings.json").get("enabledPlugins") or {}
    out = {}
    for key, installs in (_json(home / "plugins" / "installed_plugins.json").get("plugins") or {}).items():
        if enabled.get(key) is not True:
            continue
        skills, commands, traceable, has_hooks = set(), set(), False, False
        for inst in installs if isinstance(installs, list) else []:
            path = Path(inst.get("installPath") or "")
            if inst.get("installPath") and path.resolve().is_relative_to((home / "plugins").resolve()):
                s, c, t, h = _surfaces(key, path)
                skills, commands, traceable, has_hooks = skills | s, commands | c, traceable or t, has_hooks or h
        out[key] = (skills, commands, traceable, has_hooks)
    return out


def _norm(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def plugin_report(data_dir, cfg):
    """-> {"rows": [per plugin / MCP server], "used", "unused": [names], "cannot_tell": [{name, why}],
    "shared_hooks": [{plugins, runs}], "note"}; None when nothing is archived yet.
    Only server NAMES are read from ~/.claude.json, never their env or headers."""
    root = Path(data_dir) / "archive"
    if not root.is_dir():
        return None
    conn = sqlite3.connect(brain_path(data_dir), timeout=30)
    try:
        conn.executescript(_TABLES)
        _scan(conn, root)
        events = conn.execute("SELECT kind, name, session_id, ts FROM plugin_event").fetchall()
    finally:
        conn.close()
    home = Path(cfg.get("claude_home") or Path.home() / ".claude").expanduser()
    plugins = _enabled_plugins(home)
    short = {}  # plugin name without marketplace -> keys
    for key in plugins:
        short.setdefault(key.split("@")[0], []).append(key)
    user_skills = {d.name for d in (home / "skills").glob("*") if (d / "SKILL.md").is_file()}

    rows = {}

    def row(name, kind):
        return rows.setdefault((kind, name), dict(name=name, kind=kind, skills=0, mcp_calls=0, agent_spawns=0,
                                                  hook_runs=0, sessions=set(), last_used=None))

    for key in plugins:
        row(key, "plugin")
    servers = {_norm(n): n for n in _json(home.parent / ".claude.json").get("mcpServers") or {}}
    for name in servers.values():
        row(name, "mcp")

    shared, shared_only = Counter(), set()
    for kind, name, sid, ts in events:
        kind_of_row = "plugin"
        if kind == "mcp":
            field, server = "mcp_calls", name[len("mcp__"):].split("__")[0]
            match = max((s for s in short if name.startswith(f"mcp__plugin_{_norm(s)}_")), key=len, default=None)
            owners = short.get(match, [])
            if not owners:
                owners, kind_of_row = [servers.get(server, server)], "mcp"
        elif kind == "agent":
            field, owners = "agent_spawns", short.get(name.split(":")[0], []) if ":" in name else []
        elif kind == "hook":
            field, owners = "hook_runs", [k for k, p in plugins.items() if name in p[1]]
        else:  # Skill call or slash command
            field, bare = "skills", name.split(":")[-1]
            if ":" in name:
                owners = short.get(name.split(":")[0], [])
            else:
                owners = [k for k, p in plugins.items() if bare in p[0]]
                if owners and bare in user_skills:
                    owners.append("user")
        if len(owners) > 1:
            if kind == "hook":
                shared[tuple(sorted(owners))] += 1
            shared_only.update(owners)
            continue  # ambiguous: credited to nobody
        if not owners:
            continue
        r = row(owners[0], kind_of_row)
        r[field] += 1
        r["sessions"].add(sid)
        if isinstance(ts, str) and (r["last_used"] is None or ts > r["last_used"]):
            r["last_used"] = ts

    used, unused, cannot = [], [], []
    for (kind, name), r in sorted(rows.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if r["sessions"]:
            used.append(name)
        elif name in shared_only and kind == "plugin":
            cannot.append(dict(name=name, why="only shared hooks or skill names"))
        elif kind == "plugin" and not plugins[name][2]:
            cannot.append(dict(name=name, why="no trace possible"))
        elif kind == "plugin" and plugins[name][3]:  # mod modules never log; command hooks log only when they print
            cannot.append(dict(name=name, why="hooks may run without a log line"))
        else:
            unused.append(name)
        r["sessions"] = len(r["sessions"])
    total = lambda r: r["skills"] + r["mcp_calls"] + r["agent_spawns"] + r["hook_runs"]  # noqa: E731
    return {"rows": sorted(rows.values(), key=lambda r: (-total(r), r["name"])), "used": used, "unused": unused,
            "cannot_tell": cannot, "note": HOOK_NOTE,
            "shared_hooks": [dict(plugins=list(k), runs=n) for k, n in sorted(shared.items())]}


def report_lines(rep):
    """The short text form for `mozuk forge status`."""
    if rep is None:
        return []
    out = [f"plugins and MCP servers: used={len(rep['used'])} unused={len(rep['unused'])} "
           f"cannot_tell={len(rep['cannot_tell'])} ({rep['note']})", "used:"]
    out += [f"  {r['name']} [{r['kind']}]: skills={r['skills']} mcp={r['mcp_calls']} agents={r['agent_spawns']} "
            f"hooks={r['hook_runs']} sessions={r['sessions']} last={(r['last_used'] or '-')[:10]}"
            for r in rep["rows"] if r["sessions"]]
    out.append("unused (traceable, no evidence): " + (", ".join(rep["unused"]) or "-"))
    out.append("cannot tell: " + (", ".join(f"{c['name']} ({c['why']})" for c in rep["cannot_tell"]) or "-"))
    out += [f"shared hook command, not credited: {' + '.join(s['plugins'])}: runs={s['runs']}"
            for s in rep["shared_hooks"]]
    return out
