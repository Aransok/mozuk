# SPDX-License-Identifier: AGPL-3.0-or-later
"""Calibration marks (specs/frustration.md R9): the 10 highest frustration scores, listed locally, and Doan's marks.

A mark moves the lexicon entry that set the message's base score by 1 point (too-high -1, too-low +1, right 0). Marks
are stored with their date in <data_dir>/forge/calibration.jsonl and applied by lexicon.load_lexicon(data_dir=...),
so every rescore (mozuk forge score, or the one after a mark) recomputes the old scores too.
"""
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from mozuk.forge.label import _plain
from mozuk.forge.lexicon import KINDS, scorable
from mozuk.forge.parse import brain_path

MARKS = {"too-high": -1, "right": 0, "too-low": 1}
TOP = 10
SHOWN = 160  # characters of each message shown locally


def marks_path(data_dir):
    return Path(data_dir) / "forge" / "calibration.jsonl"


def marks(data_dir):
    p = marks_path(data_dir)
    if not p.is_file():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _entry(reasons):
    """The lexicon entry with the highest base severity among the hits, or None (caps or "!!!" alone)."""
    hits = []
    for r in reasons:
        kind, sep, rest = r.partition(":")
        pattern, eq, sev = rest.rpartition("=")
        if kind in KINDS and sep and eq and sev.isdigit():
            hits.append((int(sev), pattern))
    return max(hits, key=lambda h: h[0])[1] if hits else None


def top(data_dir, n=TOP):
    """[{score, entry, text}] of the n highest scores, highest first; scripted sessions never count."""
    conn = sqlite3.connect(brain_path(data_dir))
    try:
        rows = conn.execute(
            "SELECT c.score, c.reasons, q.text FROM correction_score c JOIN request q USING(archive_path, line) "
            "WHERE c.score > 0 AND c.session_id NOT IN (SELECT session_id FROM session WHERE automation=1) "
            "ORDER BY c.score DESC, c.archive_path, c.line LIMIT ?", (n,)).fetchall()
    finally:
        conn.close()
    return [{"score": s, "entry": _entry(json.loads(r)), "text": t or ""} for s, r, t in rows]


def mark(data_dir, n, value, now=None):
    """Mark item n (1-based) of top(); -> the entry it moves. ValueError for a bad value or an item without one."""
    if value not in MARKS:
        raise ValueError(f"mark must be one of {', '.join(MARKS)}")
    items = top(data_dir)
    if not 1 <= n <= len(items):
        raise ValueError(f"no item {n}; the list has {len(items)}")
    entry = items[n - 1]["entry"]
    if entry is None:
        raise ValueError(f"item {n} has no lexicon entry to move (caps or '!!!' alone)")
    p = marks_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    row = {"date": (now or datetime.now(timezone.utc)).date().isoformat(), "entry": entry, "mark": value}
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return entry


def apply(entries, rows):
    """Severity of each entry after the marks, in date order: 1 point per mark, 1..10, an insult never below 7
    (one that starts lower is never moved down)."""
    by = {e["pattern"]: e for e in entries}
    for r in sorted(rows, key=lambda r: r["date"]):
        e = by.get(r["entry"])
        if e is None or r.get("mark") not in MARKS:
            continue
        low = min(e["severity"], 7) if e["kind"] == "insult" else 1
        by[r["entry"]] = {**e, "severity": max(low, min(10, e["severity"] + MARKS[r["mark"]]))}
    return list(by.values())


def run_cli(cfg, n=None, value=None, out=print):
    """No arguments: list the top 10 locally (scrubbed text). With n and value: store the mark and rescore."""
    data_dir = cfg["data_dir"]
    if n is None:
        items = top(data_dir)
        out(f"mozuk forge calibrate: the {len(items)} highest scores (local only). "
            f"Mark one with: mozuk forge calibrate N {'|'.join(MARKS)}")
        enc = sys.stdout.encoding or "utf-8"  # a redirect on Windows may be cp1252: never crash on Cyrillic
        for i, it in enumerate(items, 1):
            line = f"{i:>2}. score {it['score']}, entry {it['entry'] or '-'}: {_plain(scorable(it['text']))[:SHOWN]}"
            out(line.encode(enc, "replace").decode(enc))
        return 0
    try:
        entry = mark(data_dir, n, value)
    except ValueError as e:
        out(f"mozuk forge calibrate: refused: {e}")
        return 1
    from mozuk.forge.score import score_sessions
    score_sessions(data_dir)
    out(f"mozuk forge calibrate: marked {entry} {value}; scores recomputed")
    return 0
