# SPDX-License-Identifier: AGPL-3.0-or-later
"""History router index (H1): human requests of good sessions with the tools of their turn, in
<data_dir>/forge/router.sqlite.

Module level is light stdlib only: the hook imports this for `nearest` and must start fast. pathlib, hashlib
and build imports are lazy (pathlib alone costs tens of ms through fnmatch).
"""
import json
import math
import re
import sqlite3
import struct

MIN_SCORE = 0.55  # default of config forge.router_min_score
_TABLES = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS request(key TEXT PRIMARY KEY, session_id TEXT, ts TEXT, tools TEXT, v BLOB);
CREATE TABLE IF NOT EXISTS tag(label TEXT PRIMARY KEY, path TEXT, keywords TEXT, v BLOB);
"""


def router_path(data_dir):
    from pathlib import Path

    return Path(data_dir) / "forge" / "router.sqlite"


def _unit(vec):
    n = math.hypot(*vec) or 1.0
    return [x / n for x in vec]


def nearest(conn, vec, k):
    """[(cosine similarity, session id, ts, [tools])], best first. Stored vectors are unit length."""
    q = _unit(vec)
    fmt = f"{len(q)}f"
    # for unit vectors cos = 1 - dist^2 / 2; math.dist runs in C, several times faster than a Python dot product
    scored = [(1.0 - math.dist(q, struct.unpack(fmt, v)) ** 2 / 2.0, sid, ts, tools)
              for v, sid, ts, tools in conn.execute("SELECT v, session_id, ts, tools FROM request")]
    scored.sort(key=lambda r: r[0], reverse=True)
    return [(s, sid, ts, json.loads(tools)) for s, sid, ts, tools in scored[:k]]


def words(text):
    """Lower-case words with a space at both ends, so ` kw ` in words(text) is a whole-word match."""
    return " " + " ".join(re.findall(r"[\w']+", text.lower())) + " "


def keyword_hits(keywords, said):
    """How many keywords (already normalised) occur in said = words(prompt); one inside another counts once."""
    found = [k for k in keywords if f" {k} " in said]
    return sum(not any(k != other and f" {k} " in f" {other} " for other in found) for k in found)


def tag_matches(conn, vec, prompt, min_sim):
    """[(similarity, label, skill path or "")] for tools with 2 or more keywords in the prompt and a phrase vector
    at least min_sim close, best first. Keywords are checked first, so few vectors are ever compared."""
    q, said = _unit(vec), words(prompt)
    size, fmt = 4 * len(q), f"{len(q)}f"
    out = []
    for label, path, keywords, blob in conn.execute("SELECT label, path, keywords, v FROM tag"):
        if keyword_hits(json.loads(keywords), said) < 2:
            continue
        sim = max(1.0 - math.dist(q, struct.unpack(fmt, blob[i:i + size])) ** 2 / 2.0
                  for i in range(0, len(blob), size))
        if sim >= min_sim:
            out.append((sim, label, path))
    out.sort(key=lambda t: (-t[0], t[1]))
    return out


def tag_rows(cfg):
    """[(label, skill path or "", [keyword], [phrase])] of installed, tagged skills and MCP servers. Plugins are
    left out: a suggestion must name something that can be called."""
    from pathlib import Path

    from mozuk.forge.lifecycle import _installed_skills
    from mozuk.forge.tags import tags_path

    store = tags_path(cfg["data_dir"])
    if not store.is_file():
        return []
    home = Path(cfg.get("claude_home") or Path.home() / ".claude").expanduser()
    skills = {}
    for s in _installed_skills({**cfg, "claude_home": home}):
        plugin = s["plugin"].split("@")[0]  # the Skill tool calls it plugin:skill, without the marketplace
        label = f"skill:{s['skill']}" if plugin == "user" else f"skill:{plugin}:{s['skill']}"
        skills.setdefault(f"skill:{s['skill']}", (label, str(s["path"])))
    out = []
    for tool_id, r in sorted(json.loads(store.read_text("utf-8")).items()):
        tags = r.get("tags") or {}
        if not r.get("installed") or r.get("kind") not in ("skill", "mcp", "agent"):
            continue
        label, path = skills.get(tool_id, (None, None)) if r["kind"] == "skill" else (tool_id, "")
        keywords = list(dict.fromkeys(w for k in [*(tags.get("keywords_en") or []), *(tags.get("keywords_bg") or [])]
                                      if (w := words(k).strip())))
        phrases = [p for p in [tags.get("purpose"), *(tags.get("task_types") or [])] if p]
        if label and phrases and len(keywords) >= 2:
            out.append((label, path, keywords, phrases))
    return out


def tool_label(b):
    """"mcp:<server>", "skill:<name>", "agent:<type>", or None for a built-in tool. b is a tool_use block."""
    name, inp = str(b.get("name")), b.get("input") if isinstance(b.get("input"), dict) else {}
    if name.startswith("mcp__"):
        return "mcp:" + name.split("__")[1]
    key, kind = {"Skill": ("skill", "skill"), "Agent": ("subagent_type", "agent"),
                 "Task": ("subagent_type", "agent")}.get(name, (None, None))
    val = inp.get(key)
    val = val.strip().lstrip("/") if isinstance(val, str) else ""
    return f"{kind}:{val}" if val else None


def _turn_tools(data_dir, apath, starts, children):
    """{request line: {tool}} for one main transcript. `starts` are the lines of all its requests; a turn runs
    to the next one. A subagent's tools belong to the turn that spawned it."""
    from pathlib import Path

    import zstandard

    from mozuk.forge.parse import _blocks, _read

    def calls(path, seen):
        """[(line, tool_use block)]"""
        try:
            lines = _read(Path(data_dir) / "archive" / path)
        except (OSError, zstandard.ZstdError):
            return
        seen.add(path)
        for n, ln in enumerate(lines, 1):
            if '"tool_use"' not in ln:
                continue
            try:
                o = json.loads(ln)
            except ValueError:
                continue
            if isinstance(o, dict) and o.get("type") == "assistant":
                for b in _blocks(o):
                    if b.get("type") == "tool_use":
                        yield n, b

    def add(out, b, seen):
        if tool := tool_label(b):
            out.add(tool)
        child = children.get(b.get("id"))
        if child and child not in seen:
            for _, c in calls(child, seen):
                add(out, c, seen)

    out = {s: set() for s in starts}
    seen = set()
    for n, b in calls(apath, seen):
        start = max((s for s in starts if s <= n), default=None)
        if start is not None:
            add(out[start], b, seen)
    return out


def build_index(cfg, embedder=None):
    """Bring router.sqlite up to date with the scored brain. Returns counts only."""
    import hashlib
    import time

    from mozuk.forge.embed import cached
    from mozuk.forge.parse import _links, brain_path

    t0 = time.perf_counter()
    data_dir = cfg["data_dir"]
    min_score = cfg.get("forge", {}).get("router_min_score", MIN_SCORE)
    embedder = cached(cfg, embedder)

    brain = sqlite3.connect(brain_path(data_dir), timeout=30)
    try:
        good = brain.execute(
            "SELECT r.session_id, r.archive_path, r.line, r.ts, r.text, r.is_correction FROM request r "
            "JOIN session_score s ON s.session_id = r.session_id WHERE s.score >= ? "
            "ORDER BY r.archive_path, r.line", (min_score,)).fetchall()
    finally:
        brain.close()
    files = {}
    for row in good:
        files.setdefault((row[0], row[1]), []).append(row)

    want = {}  # key -> (session id, ts, text, tools)
    for (sid, apath), rows in files.items():
        children = {d["tool_use_id"]: d["child_archive_path"] for d in _links(data_dir, sid)}
        tools = _turn_tools(data_dir, apath, [r[2] for r in rows], children)
        for _, _, line, ts, text, is_correction in rows:
            if not is_correction:
                key = hashlib.sha256(f"{sid}\0{ts}\0{text}".encode("utf-8", "surrogatepass")).hexdigest()
                want[key] = (sid, ts, text, json.dumps(sorted(tools[line])))

    path = router_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.executescript(_TABLES)
        meta = dict(conn.execute("SELECT key, value FROM meta"))
        same = (meta.get("embedder"), meta.get("digest")) == (embedder.name, embedder.digest)
        have = {r[0] for r in conn.execute("SELECT key FROM request")} if same else set()
        new = [k for k in want if k not in have]
        vecs = embedder.embed_docs([want[k][2] for k in new]) if new else []
        tags = tag_rows(cfg)  # H13: vectors are built here, never at prompt time
        phrases = [p for t in tags for p in t[3]]
        known = dict(conn.execute("SELECT key, value FROM meta")).get("tags") if same else None
        stamp = hashlib.sha256(json.dumps(tags, ensure_ascii=False).encode()).hexdigest()
        tag_vecs = iter(embedder.embed_docs(phrases) if phrases and stamp != known else [])
        with conn:  # one transaction: a failed run leaves the old index
            if not same:
                conn.execute("DELETE FROM request")
                conn.execute("DELETE FROM meta")
            conn.executemany("DELETE FROM request WHERE key=?", [(k,) for k in have - set(want)])
            conn.executemany("UPDATE request SET tools=? WHERE key=?", [(want[k][3], k) for k in have & set(want)])
            conn.executemany("INSERT INTO request VALUES(?,?,?,?,?)",
                             [(k, want[k][0], want[k][1], want[k][3], struct.pack(f"{len(v)}f", *_unit(v.tolist())))
                              for k, v in zip(new, vecs)])
            if stamp != known:
                conn.execute("DELETE FROM tag")
                for label, path_, keywords, own in tags:
                    blob = b"".join(struct.pack(f"{len(v)}f", *_unit(v.tolist())) for v in (next(tag_vecs) for _ in own))
                    conn.execute("INSERT INTO tag VALUES(?,?,?,?)",
                                 (label, path_, json.dumps(keywords, ensure_ascii=False), blob))
            conn.execute("INSERT OR REPLACE INTO meta VALUES('tags',?)", (stamp,))
            conn.executemany("INSERT OR REPLACE INTO meta VALUES(?,?)",
                             [("embedder", embedder.name), ("digest", embedder.digest)]
                             + ([("dim", str(len(vecs[0])))] if new else []))
        rows = conn.execute("SELECT session_id, tools FROM request").fetchall()
    finally:
        conn.close()
    return {"tags": len(tags), "rows": len(rows), "new": len(new), "dropped": len(have - set(want)),
            "sessions": len({r[0] for r in rows}), "tools": len({t for r in rows for t in json.loads(r[1])}),
            "seconds": time.perf_counter() - t0}
