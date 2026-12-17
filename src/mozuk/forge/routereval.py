# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline replay of the history router on real prompts (history-router H15). No Claude calls.

Every human prompt of the last N days is replayed through the tag and history rules. Ground truth is the tools
that prompt's turn used (skills, MCP servers, subagent types), minus any tool whose turn was followed by a
frustration score of 7 or more within the next 3 user messages. History matches leave the prompt's own session
out, so a prompt never matches itself.
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

MIN_WORDS = 4  # the hook ignores shorter prompts and slash commands
FRUSTRATED, WITHIN = 7, 3
CONTEXT = 4  # earlier messages of the same session that join the prompt as the query (C1: 3 to 5)
TOP_HITS = 10  # history hits whose turns vote for a tool


def fires(sim, hits, rule):
    """rule: {"sim": s, "kw_sim": t, "kw": k}. Fires at similarity s or more, or at t or more with k keyword hits."""
    return sim >= rule["sim"] or (sim >= rule["kw_sim"] and hits >= rule["kw"])


def pick(cands, rule, max_tools=2):
    """cands: [(similarity, keyword hits, label)] -> up to max_tools labels that fire, best similarity first."""
    return [lab for s, k, lab in sorted(cands, key=lambda c: (-c[0], c[2])) if fires(s, k, rule)][:max_tools]


def metrics(cases, suggest):
    """cases: [{"truth": set, "reachable": set, ...}]; suggest(case) -> [labels].
    precision: share of suggested tools the turn used; recall: share of prompts with a reachable used tool where one
    was suggested; fire rate over all prompts and over prompts that used no tool."""
    fired = shown = right = need = found = notool = notool_fired = 0
    for c in cases:
        got = suggest(c)
        fired += bool(got)
        shown += len(got)
        right += len(set(got) & c["truth"])
        if c["reachable"]:
            need += 1
            found += bool(set(got) & c["reachable"])
        if not c["truth"]:
            notool += 1
            notool_fired += bool(got)
    n = len(cases) or 1
    return {"prompts": len(cases), "fired": fired, "fire_rate": fired / n, "suggested": shown,
            "precision": right / shown if shown else None, "recall": found / need if need else None,
            "with_tool": need, "no_tool": notool, "no_tool_fire_rate": notool_fired / notool if notool else None}


def load_cases(cfg, days=30, now=None):
    """[{session, text, truth, reachable, tags: [(sim, hits, label)], history: [(sim, session, tools)]}]."""
    import numpy as np

    from mozuk.forge.embed import cached
    from mozuk.forge.parse import _links, brain_path
    from mozuk.forge.router import _turn_tools, keyword_hits, router_path, words
    from mozuk.forge.routerhook import Installed

    data = cfg["data_dir"]
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).strftime("%Y-%m-%d")
    brain = sqlite3.connect(f"file:{brain_path(data).as_posix()}?mode=ro", uri=True)
    try:
        reqs = brain.execute("SELECT r.session_id, r.archive_path, r.line, r.text FROM request r JOIN session s "
                             "USING(session_id) WHERE s.started >= ? ORDER BY r.archive_path, r.line", (since,)).fetchall()
        frus = {(p, ln) for p, ln in brain.execute("SELECT archive_path, line FROM correction_score WHERE score >= ?",
                                                    (FRUSTRATED,))}
    finally:
        brain.close()
    by_file = {}
    for r in reqs:
        by_file.setdefault((r[0], r[1]), []).append(r)
    cases = []
    for (sid, apath), rows in by_file.items():
        children = {d["tool_use_id"]: d["child_archive_path"] for d in _links(data, sid)}
        lines = [r[2] for r in rows]
        tools = _turn_tools(data, apath, lines, children)
        for i, (_, _, line, text) in enumerate(rows):
            bad = any((apath, ln) in frus for ln in lines[i + 1:i + 1 + WITHIN])
            text = text or ""
            if text.lstrip().startswith("/") or len(text.split()) < MIN_WORDS:
                continue
            cases.append({"session": sid, "apath": apath, "text": text, "truth": set() if bad else set(tools[line]),
                          "frustrated": bad, "context": [r[3] or "" for r in rows[max(0, i - CONTEXT):i]]})
    installed = Installed(cfg.get("claude_home"), None)
    idx = sqlite3.connect(router_path(data))
    try:
        tag_rows = idx.execute("SELECT label, keywords, v FROM tag").fetchall()
        hist = [(sid, json.loads(t), np.frombuffer(v, dtype=np.float32))
                for sid, t, v in idx.execute("SELECT session_id, tools, v FROM request")]
    finally:
        idx.close()
    dim = len(hist[0][2]) if hist else 1024
    owner, mats = [], []
    for j, (_, _, blob) in enumerate(tag_rows):
        m = np.frombuffer(blob, dtype=np.float32).reshape(-1, dim)
        owner += [j] * len(m)
        mats.append(m)
    T = np.vstack(mats) if mats else np.zeros((0, dim), np.float32)
    owner = np.array(owner)
    H = np.vstack([h[2] for h in hist]) if hist else np.zeros((0, dim), np.float32)
    tag_labels = {lab for lab, _, _ in tag_rows}
    emb = cached(cfg)
    Q = np.asarray(emb.embed_docs([c["text"] for c in cases]), dtype=np.float32)  # same as the hook: no prefix
    Q /= np.linalg.norm(Q, axis=1, keepdims=True)
    ST, SH = Q @ T.T, Q @ H.T
    for c, st, sh in zip(cases, ST, SH):
        said = words(c["text"])
        best = np.full(len(tag_rows), -1.0)
        np.maximum.at(best, owner, st)
        c["tags"] = [(float(best[j]), keyword_hits(json.loads(kw), said), lab)
                     for j, (lab, kw, _) in enumerate(tag_rows)]
        c["history"] = [(float(sh[k]), hist[k][0], hist[k][1]) for k in np.argsort(-sh)[:50]
                        if hist[k][0] != c["session"]]
        c["reachable"] = {t for t in c["truth"] if t in tag_labels or installed(t)}
    return cases


def history_pick(case, min_sim=0.80, min_sessions=2, max_tools=2):
    seen = {}
    for sim, sid, tools in case["history"]:
        if sim < min_sim:
            break
        for t in tools:
            seen.setdefault(t, set()).add(sid)
    ok = sorted((t for t, s in seen.items() if len(s) >= min_sessions), key=lambda t: (-len(seen[t]), t))
    return ok[:max_tools]


RULES = {"old": {"sim": 2.0, "kw_sim": 0.80, "kw": 2},          # 0.80 and 2 keywords
         "new": {"sim": 0.80, "kw_sim": 0.72, "kw": 2}}          # Doan 2026-12-04


def report(cases, extra_rules=()):
    out = {}
    for name, rule in [*RULES.items(), *extra_rules]:
        def suggest(c, rule=rule):
            return history_pick(c) or pick(c["tags"], rule)
        out[name] = {"rule": rule, **metrics(cases, suggest),
                     "tags_only": metrics(cases, lambda c, rule=rule: pick(c["tags"], rule)),
                     "history_only": metrics(cases, history_pick)}
    return out


def turn_of(starts, line):
    """The request line whose turn holds `line`: the last start at or before it, or None. starts must be sorted."""
    best = None
    for s in starts:
        if s > line:
            break
        best = s
    return best


def history_suggest(hit_tools, min_sessions=2, max_tools=2):
    """hit_tools: [(session, {tools})], best hit first. The tools used in at least min_sessions other sessions,
    most sessions first; a tool seen in one session alone is not suggested."""
    seen = {}
    for sid, tools in hit_tools:
        for t in tools:
            seen.setdefault(t, set()).add(sid)
    ok = sorted((t for t, s in seen.items() if len(s) >= min_sessions), key=lambda t: (-len(seen[t]), t))
    return ok[:max_tools]


def replay(cfg, cases):
    """Part A replay (C1): each case's query is its earlier messages plus the prompt, searched in the history index
    with the prompt's own session left out. The tools of the turns that hold the top hits vote (history_suggest).
    Adds c["hits"] and c["reachable"] (every tool the prompt's turn used) to each case."""
    from mozuk import history_index as hi
    from mozuk.forge.embed import cached
    from mozuk.forge.parse import _links, brain_path
    from mozuk.forge.router import _turn_tools

    data = cfg["data_dir"]
    brain = sqlite3.connect(f"file:{brain_path(data).as_posix()}?mode=ro", uri=True)
    try:
        req = brain.execute("SELECT session_id, archive_path, line FROM request ORDER BY archive_path, line").fetchall()
    finally:
        brain.close()
    sid_of, starts = {}, {}
    for sid, apath, line in req:
        sid_of[apath] = sid
        starts.setdefault(apath, []).append(line)
    turns = {}  # archive path -> (request lines, {request line: tools}), read once

    def tools_at(apath):
        if apath not in sid_of:  # claude.ai chats have no tool calls in the brain
            return [], {}
        if apath not in turns:
            lines = starts.get(apath, [])
            children = {d["tool_use_id"]: d["child_archive_path"] for d in _links(data, sid_of[apath])}
            turns[apath] = (lines, _turn_tools(data, apath, lines, children) if lines else {})
        return turns[apath]

    emb = cached(cfg)
    for c in cases:
        hits, _ = hi.search(cfg, " ".join([*c["context"], c["text"]]), k=TOP_HITS, emb=emb, skip=[c["session"]])
        c["hits"] = []
        for h in hits:
            lines, by_line = tools_at(h["archive_path"])
            t = turn_of(lines, h["line"])
            tools = by_line.get(t, set()) if t is not None else set()
            if tools:
                c["hits"].append((h["doc_id"], tools))
        c["reachable"] = set(c["truth"])
    return cases
