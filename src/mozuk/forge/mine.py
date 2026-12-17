# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge pattern mining (F15 to F19): request embeddings, HDBSCAN patterns, covered-by, ranking, and
delegation prompt clustering with rule-based prompt features (no LLM in this step).

Settings come from [forge.mine] in config.toml, defaults in MINE. Patterns are stored in sessions.brain
(tables pattern, pattern_request); nothing here prints or stores request text beyond what the brain has.
"""
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
import zstandard

from mozuk.forge.embed import cached
from mozuk.forge.lifecycle import _description
from mozuk.forge.parse import _blocks, _child, _read, brain_path
from mozuk.forge.playbook import all_files

MINE = {"min_cluster_size": 3, "min_sessions": 3, "min_days": 7, "covered_sim": 0.80, "high_score": 0.5}

_TABLES = """
CREATE TABLE IF NOT EXISTS pattern(
    cluster_id INTEGER PRIMARY KEY, frequency INTEGER, sessions INTEGER, days REAL, mean_outcome REAL,
    tokens REAL, value REAL, covered_by TEXT, covered_sim REAL);
CREATE TABLE IF NOT EXISTS pattern_request(cluster_id INTEGER, request_id INTEGER);
"""

# F19 rule-based prompt features; "model used" comes from the delegation row, not the text.
FEATURES = {
    "file_paths": re.compile(r"[A-Za-z]:[\\/]|[\w.-]+[/\\][\w.-]+|\b[\w-]+\.(?:py|md|js|ts|tsx|json|toml|ya?ml|txt|"
                             r"sh|ps1|html|css|sql)\b"),
    "output_format": re.compile(r"\b(?:return|report|output|reply|respond|format|json|table|list|summar(?:y|i[sz]e)|"
                                r"bullets?)\b", re.I),
    "scope_stated": re.compile(r"\b(?:only|scope|focus on|limit(?:ed)? to|nothing else|just)\b", re.I),
    "constraints": re.compile(r"\b(?:must|never|do not|don't|avoid|without|no more than|at most|rules?)\b", re.I),
}


def mine_config(cfg):
    """Defaults overridden by [forge.mine] in config.toml."""
    return {**MINE, **cfg.get("forge", {}).get("mine", {})}


def _unit(v):
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(n == 0, 1, n)


def _when(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def cluster(vecs, min_cluster_size):
    """F16: HDBSCAN labels, -1 is noise. Same vectors in the same order give the same labels."""
    if len(vecs) <= min_cluster_size:
        return np.full(len(vecs), -1)
    from sklearn.cluster import HDBSCAN  # here, not at the top: the CLI and the hook import this module
    return HDBSCAN(min_cluster_size=min_cluster_size, copy=True).fit_predict(vecs)  # copy: vecs are reused


def patterns(labels, ids, meta, mc):
    """F16: clusters spanning min_sessions sessions over min_days days. meta: request id -> (session_id, ts, ...).
    -> {cluster id: {"requests", "sessions", "days"}}"""
    groups = defaultdict(list)
    for rid, lab in zip(ids, labels):
        if lab >= 0:
            groups[int(lab)].append(rid)
    out = {}
    for lab, rids in sorted(groups.items()):
        sessions = {meta[r][0] for r in rids}
        stamps = [t for t in (_when(meta[r][1]) for r in rids) if t]
        days = (max(stamps) - min(stamps)).total_seconds() / 86400 if stamps else 0.0
        if len(sessions) >= mc["min_sessions"] and days >= mc["min_days"]:
            out[lab] = {"requests": rids, "sessions": sessions, "days": days}
    return out


def skill_texts(cfg):
    """F17: [(skill name, description)] of playbook skills, ~/.claude/skills and installed plugin skills."""
    out = []
    for kind, path in all_files(cfg).values():
        if kind == "skill" and (d := _description(path)):
            out.append((path.parent.name, d))
    return out


def covered_by(centroid, skills, skill_vecs, threshold):
    """F17: (skill name or None, best cosine or None). Vectors are unit length."""
    if not skills:
        return None, None
    sims = skill_vecs @ centroid
    i = int(np.argmax(sims))
    return (skills[i][0] if sims[i] >= threshold else None), float(sims[i])


def rank(rows):
    """F18: value = frequency x mean outcome x tokens spent; highest first, ties by cluster id."""
    for r in rows:
        r["value"] = r["frequency"] * r["mean_outcome"] * r["tokens"]
    return sorted(rows, key=lambda r: (-r["value"], r["cluster_id"]))


def top_patterns(data_dir, top=15, examples=3, cut=120):
    """F20: [(pattern row dict, [example])] by value, from the last mine run. Examples are stored (scrubbed)
    request text from different sessions, one line, cut."""
    conn = sqlite3.connect(brain_path(data_dir), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_TABLES)
        out = []
        for p in conn.execute("SELECT * FROM pattern ORDER BY value DESC, cluster_id LIMIT ?", (top,)).fetchall():
            seen, ex = set(), []
            for sid, text in conn.execute(
                    "SELECT r.session_id, r.text FROM pattern_request p JOIN request r ON r.id = p.request_id "
                    "WHERE p.cluster_id = ? ORDER BY r.id", (p["cluster_id"],)):
                line = " ".join((text or "").split())[:cut]
                if sid not in seen and line and line not in ex:
                    seen.add(sid)
                    ex.append(line)
                if len(ex) == examples:
                    break
            out.append((dict(p), ex))
        return out
    finally:
        conn.close()


def prompt_features(prompt, model):
    """F19: which rule-based features a delegation prompt has, plus the model used."""
    return {**{k: bool(rx.search(prompt)) for k, rx in FEATURES.items()}, "model": model or "unknown"}


def delegation_prompts(data_dir, conn):
    """[(delegation id, prompt, model, score)] of scored delegations; the prompt is read back from the parent
    transcript (prompt_path, 1-based line, tool_use_id). One parent file in memory at a time."""
    by_file = defaultdict(list)
    for r in conn.execute("SELECT d.id, d.prompt_path, d.line, d.tool_use_id, d.model, s.score FROM delegation d "
                          "JOIN delegation_score s ON s.delegation_id = d.id ORDER BY d.id"):
        by_file[r[1]].append(r)
    out = []
    for path, rows in sorted(by_file.items(), key=lambda kv: str(kv[0])):
        try:
            lines = _read(Path(data_dir) / "archive" / path)
        except (OSError, TypeError, zstandard.ZstdError):
            continue
        for did, _, line, tid, model, score in rows:
            try:
                obj = json.loads(lines[line - 1]) if line and 0 < line <= len(lines) else {}
            except ValueError:
                obj = {}
            blocks = _blocks(obj) if isinstance(obj, dict) else []
            prompt = next((b["input"].get("prompt") or b["input"].get("args") or "" for b in blocks
                           if b.get("type") == "tool_use" and b.get("id") == tid and isinstance(b.get("input"), dict)),
                          "")
            if isinstance(prompt, str) and prompt:
                out.append((did, prompt, model, score))
    out.sort()
    return out


def delegation_table(items, labels, high):
    """F19: per cluster and side (score >= high, else low): n, share of prompts with each feature, model counts."""
    sides = defaultdict(lambda: {"high": [], "low": []})
    for (_, prompt, model, score), lab in zip(items, labels):
        if lab >= 0:
            sides[int(lab)]["high" if score >= high else "low"].append(prompt_features(prompt, model))
    return {lab: {side: {"n": len(fs), **{k: sum(f[k] for f in fs) / len(fs) if fs else None for k in FEATURES},
                         "models": dict(sorted(Counter(f["model"] for f in fs).items()))}
                  for side, fs in t.items()}
            for lab, t in sorted(sides.items())}


def run_mine(cfg, emb=None):
    """F15 to F19 on cfg["data_dir"]. Needs parsed and scored sessions.brain. Returns counts, the ranked
    pattern table (ids and numbers only) and the delegation feature table; stores patterns in the brain."""
    mc = mine_config(cfg)
    data_dir = cfg["data_dir"]
    e = cached(cfg, emb)  # F15: the configured embedder (bge-m3 default, F4) behind the F3 cache
    conn = sqlite3.connect(brain_path(data_dir), timeout=30)
    try:
        conn.executescript(_TABLES)
        rows = conn.execute("SELECT r.id, r.text, r.session_id, r.ts, r.archive_path, s.n_requests FROM request r "
                            "LEFT JOIN session s ON s.archive_path = r.archive_path ORDER BY r.id").fetchall()
        scores = dict(conn.execute("SELECT session_id, score FROM session_score"))
        ids = [r[0] for r in rows]
        meta = {r[0]: r[2:] for r in rows}
        vecs = _unit(e.embed_docs([r[1] or "" for r in rows]))
        labels = cluster(vecs, mc["min_cluster_size"])
        found = patterns(labels, ids, meta, mc)
        skills = skill_texts(cfg) if found else []
        skill_vecs = _unit(e.embed_docs([d for _, d in skills])) if skills else None
        pos = {rid: i for i, rid in enumerate(ids)}
        file_tokens = {}
        table = []
        for lab, p in found.items():
            centroid = _unit(vecs[[pos[r] for r in p["requests"]]].mean(axis=0))
            skill, sim = covered_by(centroid, skills, skill_vecs, mc["covered_sim"])
            tokens = 0.0
            # shortcut: a request's tokens = its transcript's tokens / its requests; upgrade to per-turn usage if
            # sessions with very uneven turns skew the ranking.
            for r in p["requests"]:
                apath, n = meta[r][2], meta[r][3]
                if apath not in file_tokens:
                    _, tin, tout, _ = _child(data_dir, apath)
                    file_tokens[apath] = (tin or 0) + (tout or 0)
                tokens += file_tokens[apath] / n if n else 0.0
            outcome = sum(scores.get(s, 0.0) for s in p["sessions"]) / len(p["sessions"])
            table.append({"cluster_id": lab, "frequency": len(p["requests"]), "sessions": len(p["sessions"]),
                          "days": p["days"], "mean_outcome": outcome, "tokens": tokens,
                          "covered_by": skill, "covered_sim": sim})
        table = rank(table)
        conn.execute("DELETE FROM pattern")
        conn.execute("DELETE FROM pattern_request")
        conn.executemany("INSERT INTO pattern VALUES(?,?,?,?,?,?,?,?,?)",
                         [(t["cluster_id"], t["frequency"], t["sessions"], t["days"], t["mean_outcome"], t["tokens"],
                           t["value"], t["covered_by"], t["covered_sim"]) for t in table])
        conn.executemany("INSERT INTO pattern_request VALUES(?,?)",
                         [(lab, r) for lab, p in found.items() for r in p["requests"]])
        conn.commit()
        items = delegation_prompts(data_dir, conn)
    finally:
        conn.close()
    dlabels = cluster(_unit(e.embed_docs([p for _, p, _, _ in items])), mc["min_cluster_size"]) if items else []
    return {"requests": len(ids), "clusters": len(set(labels.tolist()) - {-1}), "noise": int((labels == -1).sum()),
            "patterns": len(table), "covered": sum(1 for t in table if t["covered_by"]), "table": table,
            "delegations": len(items), "delegation_clusters": len(set(list(dlabels)) - {-1}),
            "delegation_table": delegation_table(items, dlabels, mc["high_score"])}
