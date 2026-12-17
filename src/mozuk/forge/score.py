# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge scoring (F12, F13): outcome score per session and per delegation, stored in sessions.brain.

Scores are 0..1. The per-signal breakdown is stored as JSON next to the score. Weights come from
config ([forge.weights], defaults in mozuk.config.FORGE_WEIGHTS); weights_version is a short hash of
the weights used, so a stored score says which weights made it.

Every user message gets a frustration score (mozuk.forge.lexicon, local only). correction_score holds each
flagged correction, plus any other message that scores above 0, with a blame record of the assistant turn
before it, keyed by (archive_path, line) and recomputed on every run.
"""
import hashlib
import io
import json
import sqlite3
from collections import Counter, defaultdict
from itertools import islice
from pathlib import Path
from statistics import median

import zstandard

from mozuk.config import forge_weights
from mozuk.forge import lexicon
from mozuk.forge.parse import _blocks, brain_path, user_request_text

_TABLES = """
CREATE TABLE IF NOT EXISTS session_score(
    session_id TEXT PRIMARY KEY, score REAL, breakdown TEXT, weights_version TEXT);
CREATE TABLE IF NOT EXISTS delegation_score(
    delegation_id INTEGER PRIMARY KEY, session_id TEXT, agent_type TEXT, score REAL, breakdown TEXT,
    weights_version TEXT);
CREATE TABLE IF NOT EXISTS correction_score(
    archive_path TEXT, line INTEGER, session_id TEXT, score INTEGER, reasons TEXT, unconfirmed INTEGER,
    blame TEXT, PRIMARY KEY(archive_path, line));
CREATE TABLE IF NOT EXISTS frustration_review(
    archive_path TEXT, line INTEGER, text_hash TEXT, frustrated INTEGER, PRIMARY KEY(archive_path, line));
"""
MUCH_COSTLIER = 2.0  # a run above this multiple of the agent type's median counts as much costlier


def _clamp(x):
    return round(min(1.0, max(0.0, x)), 6)


def weights_version(w):
    return hashlib.sha256(json.dumps(w, sort_keys=True).encode()).hexdigest()[:8]


def _open(brain_dir):
    conn = sqlite3.connect(brain_path(brain_dir), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(_TABLES)
    return conn


def _band(score, w):
    if score <= 0:
        return 0.0
    return w["intensity_" + ("mild" if score <= 3 else "annoyed" if score <= 6 else
                             "angry" if score <= 8 else "furious")]


def session_breakdown(signals, n_corrections, w, intensities=None):
    """Weighted contributions on top of the start value (sum of these + start = unclamped score).
    With intensity weights in w and the messages' frustration scores, those replace the flat weight."""
    if "intensity_cap" in w and intensities is not None:
        corrections = max(sum(_band(s, w) for s in intensities), w["intensity_cap"])
    else:
        corrections = max(w["correction"] * n_corrections, w["correction_cap"])
    return {
        "commit_or_tests": w["commit_or_tests"] if signals & {"commit", "tests_passed"} else 0.0,
        "corrections": corrections,
        "rollback": w["rollback"] if "rollback" in signals else 0.0,
        "abandoned": w["abandoned"] if "abandoned" in signals else 0.0,
        "error_loop": w["error_loop"] if "error_loop" in signals else 0.0,
        "clean_finish": w["clean_finish"] if "clean_finish" in signals else 0.0,
    }


def turn_blame(lines, prev_assistant_line):
    """What the assistant did between the previous real user message and prev_assistant_line."""
    tools, skills, agents, servers, model = set(), set(), set(), set(), None
    for ln in reversed(lines[:prev_assistant_line]):
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("isSidechain"):
            continue
        if obj.get("type") == "user" and user_request_text(obj) is not None:
            break
        if obj.get("type") != "assistant":
            continue
        m = obj["message"].get("model") if isinstance(obj.get("message"), dict) else None
        if model is None and isinstance(m, str) and not m.startswith("<"):
            model = m  # the latest one in the turn
        for b in _blocks(obj):
            if b.get("type") != "tool_use":
                continue
            name = str(b.get("name"))
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            tools.add(name)
            if name == "Skill" and isinstance(inp.get("skill"), str):
                skills.add(inp["skill"].strip().lstrip("/"))
            elif name in ("Agent", "Task") and isinstance(inp.get("subagent_type"), str):
                agents.add(inp["subagent_type"])
            elif name.startswith("mcp__"):
                servers.add(name.split("__")[1])
    return {"tools": sorted(tools), "skills": sorted(skills), "subagents": sorted(agents),
            "mcp_servers": sorted(servers), "model": model}


def _head(path, n):
    """First n lines of an archive file. Streamed: parse._read takes minutes on the large ones."""
    with open(path, "rb") as f, zstandard.ZstdDecompressor().stream_reader(f, read_across_frames=True) as r:
        return [ln.decode("utf-8", "surrogateescape") for ln in islice(io.BufferedReader(r, 1 << 20), n)]


def _score_messages(conn, data_dir):
    """Rebuild correction_score. Returns {session_id: [score, ...]}. blame is NULL without the archive file."""
    lex = lexicon.load_lexicon(data_dir=data_dir)
    reviews = {(p, ln): (h, f) for p, ln, h, f in conn.execute("SELECT * FROM frustration_review")}
    found = conn.execute("SELECT session_id, archive_path, line, text, is_correction FROM request "
                         "ORDER BY session_id, archive_path, line").fetchall()
    need = {}
    for r in found:
        need[r["archive_path"]] = max(need.get(r["archive_path"], 0), r["line"] or 0)
    heads = {}

    def blame_of(path, line):
        if path not in heads:
            heads.clear()  # rows come grouped by file: keep one in memory
            try:
                heads[path] = _head(Path(data_dir) / "archive" / path, need[path])
            except (OSError, TypeError, zstandard.ZstdError):
                heads[path] = None
        return turn_blame(heads[path], line - 1) if heads[path] is not None and line else None

    rows, earlier, out = [], defaultdict(list), defaultdict(list)
    for r in found:
        text, sid, path = r["text"] or "", r["session_id"], r["archive_path"]
        before = blame_of(path, r["line"]) if lexicon.bare_short(text, lex) else None
        value, reasons = lexicon.score(text, earlier[sid], lex, after_action=bool(before and before["tools"]))
        if not (r["is_correction"] or value or "unclear" in reasons):
            continue
        rev = reviews.get((path, r["line"]))
        if r["is_correction"] and "unclear" in reasons and rev and rev[0] == _text_hash(text):
            value, reasons = _reviewed(value, reasons, rev[1])
        earlier[sid].append(text)
        out[sid].append(value)
        before = before or blame_of(path, r["line"])
        blame = json.dumps(before, sort_keys=True) if before and (before["tools"] or before["model"]) else None
        rows.append((path, r["line"], sid, value, json.dumps(reasons, ensure_ascii=False),
                     int("unclear" in reasons), blame))
    conn.execute("DELETE FROM correction_score")
    conn.executemany("INSERT OR REPLACE INTO correction_score VALUES(?,?,?,?,?,?,?)", rows)
    return out


def _text_hash(text):
    return hashlib.sha256((text or "").encode("utf-8", "surrogateescape")).hexdigest()[:16]


NOT_FRUSTRATED_CAP = 3  # R4b


def _reviewed(score, reasons, frustrated):
    """R4b: a "frustrated" answer keeps the lexicon score; "not frustrated" caps it at NOT_FRUSTRATED_CAP and logs
    haiku_disagree=true."""
    reasons = [x for x in reasons if x != "unclear"] + ["haiku:" + ("frustrated" if frustrated else "not-frustrated")]
    if frustrated:
        return score, reasons
    return min(score, NOT_FRUSTRATED_CAP), reasons + ["haiku_disagree=true"]


def review_unclear(brain_dir, runner, calls, max_calls):
    """R4: Haiku says whether a flagged correction the lexicon left unclear is really frustrated, highest score first,
    while calls["haiku"] < max_calls (each ask counts). The answer is stored by message and kept on every rescore:
    frustrated keeps the lexicon score, not frustrated caps it (R4b). No usable answer: the row stays unconfirmed.
    -> how many were asked. Scrubbed, capped text only (the R13 prompt and JSON check)."""
    from mozuk.forge.judgecheck import CAP, _frustrated
    from mozuk.forge.label import _plain
    conn = _open(brain_dir)
    asked = 0
    try:
        rows = conn.execute("SELECT c.archive_path, c.line, c.score, c.reasons, q.text FROM correction_score c "
                            "JOIN request q USING(archive_path, line) WHERE c.unconfirmed=1 AND q.is_correction=1 "
                            "ORDER BY c.score DESC, c.archive_path, c.line").fetchall()
        for r in rows:
            if calls["haiku"] >= max_calls:
                break
            calls["haiku"] += 1
            asked += 1
            ans = _frustrated(runner, _plain(lexicon.scorable(r["text"] or ""))[:CAP])
            if not isinstance(ans, bool):
                continue
            conn.execute("INSERT OR REPLACE INTO frustration_review VALUES(?,?,?,?)",
                         (r["archive_path"], r["line"], _text_hash(r["text"]), int(ans)))
            score, reasons = _reviewed(r["score"], json.loads(r["reasons"]), ans)
            conn.execute("UPDATE correction_score SET score=?, reasons=?, unconfirmed=0 WHERE archive_path=? AND line=?",
                         (score, json.dumps(reasons, ensure_ascii=False), r["archive_path"], r["line"]))
        conn.commit()
    finally:
        conn.close()
    return asked


def score_sessions(brain_dir, weights=None):
    """Score every session in the brain. Returns {"sessions": n}."""
    w = weights or forge_weights()
    ver = weights_version(w)
    conn = _open(brain_dir)
    try:
        sigs, cors = defaultdict(set), Counter()
        for r in conn.execute("SELECT session_id, kind FROM outcome_signal"):
            sigs[r["session_id"]].add(r["kind"])
        for r in conn.execute("SELECT session_id, COUNT(*) n FROM correction GROUP BY session_id"):
            cors[r["session_id"]] = r["n"]
        intensities = _score_messages(conn, brain_dir)
        ids = [r[0] for r in conn.execute("SELECT DISTINCT session_id FROM session WHERE automation=0 ORDER BY session_id")]
        rows = []
        for sid in ids:
            b = session_breakdown(sigs[sid], cors[sid], w, intensities.get(sid, []))
            rows.append((sid, _clamp(w["start"] + sum(b.values())), json.dumps(b, sort_keys=True), ver))
        conn.execute("DELETE FROM session_score")
        conn.executemany("INSERT INTO session_score VALUES(?,?,?,?)", rows)
        conn.commit()
    finally:
        conn.close()
    return {"sessions": len(rows)}


def _cost_terms(value, med, w, name):
    if value is None or not med:
        return 0.0
    if value < med:
        return w[name + "_cheaper"]
    return w[name + "_costlier"] if value > MUCH_COSTLIER * med else 0.0


def score_delegations(brain_dir, weights=None):
    """Score delegations; report_use unknown rows are excluded and only counted. Returns {"scored", "excluded"}."""
    w = weights or forge_weights()
    ver = weights_version(w)
    conn = _open(brain_dir)
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM delegation WHERE session_id NOT IN "
                                              "(SELECT session_id FROM session WHERE automation=1) ORDER BY id")]
        use = [r for r in rows if r["report_use"] in ("as_is", "redone", "corrected")]
        excluded = len(rows) - len(use)
        by_type = defaultdict(list)
        for r in use:
            r["tokens"] = None if r["tokens_in"] is None and r["tokens_out"] is None \
                else (r["tokens_in"] or 0) + (r["tokens_out"] or 0)
            by_type[r["agent_type"]].append(r)

        def med(agent_type, key):
            vals = [r[key] for r in by_type[agent_type] if r[key] is not None]
            return median(vals) if vals else None

        out = []
        for r in use:
            b = {"report_use": w["report_" + r["report_use"]],
                 "tokens": _cost_terms(r["tokens"], med(r["agent_type"], "tokens"), w, "tokens"),
                 "duration": _cost_terms(r["duration_s"], med(r["agent_type"], "duration_s"), w, "duration")}
            out.append((r["id"], r["session_id"], r["agent_type"], _clamp(w["delegation_start"] + sum(b.values())),
                        json.dumps(b, sort_keys=True), ver))
        conn.execute("DELETE FROM delegation_score")
        conn.executemany("INSERT INTO delegation_score VALUES(?,?,?,?,?,?)", out)
        conn.execute("INSERT OR REPLACE INTO meta VALUES('delegations_scored', ?)", (str(len(out)),))
        conn.execute("INSERT OR REPLACE INTO meta VALUES('delegations_excluded', ?)", (str(excluded),))
        conn.commit()
    finally:
        conn.close()
    return {"scored": len(out), "excluded": excluded}
