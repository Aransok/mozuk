# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rule effect (F44): how often an approved rule's source patterns show up per session before and after the
rule's start date. Watch file <data_dir>/forge/rule_watch.json; output is rule names and numbers only.
"""
import json
import sqlite3
from datetime import date
from pathlib import Path

import numpy as np

from mozuk.forge.draft import NAME
from mozuk.forge.embed import cached
from mozuk.forge.mine import _unit
from mozuk.forge.parse import brain_path
from mozuk.forge.report import _open_ro

MIN_SIM, MIN_AFTER = 0.60, 5


def watch_path(data_dir):
    return Path(data_dir) / "forge" / "rule_watch.json"


def load_watch(data_dir):
    p = watch_path(data_dir)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def add_watch(cfg, rule, since, cluster_ids, emb=None):
    """Watch `rule` from `since` (YYYY-MM-DD) with the given mined patterns. -> the stored entry."""
    if not NAME.match(rule):
        raise ValueError("rule name must be kebab-case and start with forge-")
    date.fromisoformat(since)
    e = cached(cfg, emb)
    conn = sqlite3.connect(brain_path(cfg["data_dir"]), timeout=30)
    try:
        pats = []
        for cid in cluster_ids:
            texts = [r[0] or "" for r in conn.execute("SELECT r.text FROM pattern_request p JOIN request r "
                                                      "ON r.id = p.request_id WHERE p.cluster_id=? ORDER BY r.id",
                                                      (cid,))]
            if not texts:
                raise ValueError(f"no pattern {cid}; run `mozuk forge mine` first")
            vecs = _unit(e.embed_docs(texts))
            c = _unit(vecs.mean(axis=0))
            pats.append({"label": f"pattern {cid}", "centroid": c.tolist(),
                         "min_sim": max(MIN_SIM, float((vecs @ c).min()))})
    finally:
        conn.close()
    watch = load_watch(cfg["data_dir"])
    watch[rule] = {"since": since, "embedder": e.name, "digest": e.digest, "patterns": pats}
    p = watch_path(cfg["data_dir"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(watch, indent=2) + "\n", encoding="utf-8", newline="\n")
    return watch[rule]


def _side(sids, match):
    sessions, matches = len(set(sids)), int(sum(match))
    return {"sessions": sessions, "matches": matches, "rate": round(matches / sessions, 3) if sessions else None}


def measure(cfg, emb=None):
    """Per watched rule: before/after `since` (by request date) sessions, matching requests and matches per session.
    A rule watched with another embedder digest is stale and never compared."""
    watch = load_watch(cfg["data_dir"])
    if not watch:
        return []
    e = cached(cfg, emb)
    fresh = {r: w for r, w in watch.items() if (w.get("embedder"), w.get("digest")) == (e.name, e.digest)}
    rows = []
    if fresh:
        conn = _open_ro(cfg["data_dir"])
        try:
            rows = [r for r in conn.execute("SELECT session_id, ts, text FROM request ORDER BY id") if r[1]]
        finally:
            conn.close()
    vecs = _unit(e.embed_docs([r[2] or "" for r in rows])) if rows else None
    out = []
    for rule in sorted(watch):
        w = watch[rule]
        if rule not in fresh:
            out.append({"rule": rule, "stale": True})
            continue
        if rows:
            sims = vecs @ np.array([p["centroid"] for p in w["patterns"]]).T
            match = (sims >= np.array([p["min_sim"] for p in w["patterns"]])).any(axis=1)
        else:
            match = []
        after = [r[1][:10] >= w["since"] for r in rows]
        side = lambda a: _side([r[0] for r, x in zip(rows, after) if x == a],  # noqa: E731
                               [m for m, x in zip(match, after) if x == a])
        b, a = side(False), side(True)
        change = round(a["rate"] - b["rate"], 3) if None not in (a["rate"], b["rate"]) else None
        out.append({"rule": rule, "since": w["since"], "before": b, "after": a, "change": change,
                    "too_few": a["sessions"] < MIN_AFTER})
    return out


def lines(rows):
    """The table as text lines: rule names and numbers only."""
    num = lambda v, f="g": "-" if v is None else format(v, f)  # noqa: E731
    out = []
    for r in rows:
        if r.get("stale"):
            out.append(f"rule {r['rule']}: stale (embedder changed)")
        elif r.get("unreachable"):
            out.append(f"rule {r['rule']}: embedder not reachable")
        else:
            b, a = r["before"], r["after"]
            out.append(f"rule {r['rule']}: since {r['since']}, before {b['sessions']} sessions {b['matches']} matches "
                       f"rate {num(b['rate'])}, after {a['sessions']} sessions {a['matches']} matches "
                       f"rate {num(a['rate'])}, change {num(r['change'], '+g')}"
                       + (", too few sessions yet" if r["too_few"] else ""))
    return out
