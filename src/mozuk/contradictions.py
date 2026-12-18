"""F2: a newer decision or user message that reverses an older decision in force in the same repo. No model: shared
topic words, history_index.stance() on/off, and a scope guard. Precision first: a false alarm costs more than a miss."""
import json
import re

from . import decisions
from . import history_index as hi

SHOWN = 1  # contradiction lines in the handoff
MESSAGE_CAP = 40  # newest user chunks looked at per decision
_PREP = re.compile(r"\b(?:for|in|on|during|inside|under|when|only|per|within)\s+(?:the\s+|a\s+|an\s+|our\s+|my\s+)?(\w+)")
_FILLER = {"now", "future", "good", "real", "this", "that", "it", "there", "default", "general", "all", "case", "my", "our",
           "the", "a", "an", "turn", "switch", "off", "on", "first", "next", "purpose", "again", "too", "instead", "later", "today", "please", "from"}
_NOISE = {"the", "for", "and", "that", "this", "with", "not", "are", "use", "our", "its", "but", "from", "have", "has",
          "was", "will", "should", "never", "now", "then", "also", "all", "any", "can", "you", "your"}


def config(cfg):
    c = cfg.get("f2", {})
    return {"enabled": bool(c.get("enabled", False)), "mute": [m.lower() for m in c.get("mute", [])]}


def _shared(a, b):
    """Topic words both texts hold: 2+ of them, half of the shorter text's words (decisions.propose's rule)."""
    ta, tb = _words(a), _words(b)
    inter = ta & tb
    return sorted(inter) if len(inter) >= 2 and len(inter) / min(len(ta), len(tb)) >= 0.5 else []


def _words(text):
    return {w for w in re.findall(r"\w+", text.lower())
            if len(w) >= 3 and w not in _NOISE and w not in hi._STOP and not (hi._OFF.fullmatch(w) or hi._ON.fullmatch(w))}


def side(text, terms):
    """(stance, qualifiers) of the last sentence that names the topic; ('', set()) when it takes no side."""
    best = ("", set())
    for s in re.split(r"(?<=[.!])\s+|\n+", text):
        st = hi.stance(s, terms)
        if st:
            quals = {q for q in _PREP.findall(s.lower()) if q not in _FILLER and q not in terms}
            best = (st, quals)
    return best


def contradicts(older, newer):
    """True when newer takes the opposite on/off stance of older on their shared topic and neither side narrows the
    scope the other lacks ("for tests", "in CI"). Returns the shared topic words (truthy) or []."""
    terms = _shared(older, newer)
    if not terms:
        return []
    (sa, qa), (sb, qb) = side(older, terms), side(newer, terms)
    return terms if sa and sb and sa != sb and qa == qb else []


def warned_path(data_dir):
    return hi.index_file(data_dir).parent / "f2-warned.json"


def warned(data_dir):
    try:
        return set(json.loads(warned_path(data_dir).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def mark_warned(data_dir, ids):
    p = warned_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(sorted(warned(data_dir) | set(ids))), encoding="utf-8")


def _quote(msg, dec):
    """The message repeats the decision's own text: a copy, not a new word."""
    return " ".join(dec.lower().split())[:60] in " ".join(msg.lower().split())


def pairs(cfg, key=None, like=None):
    """Open contradictions, newest first: [{id, older, newer, kind}]. key: exact project key (handoff); like: part
    of a project folder (mozuk_decisions). Rows: dicts with ts, text, project, source, id. Not muted, not answered."""
    mute = config(cfg)["mute"]
    conn = decisions.open_db(cfg["data_dir"])
    try:
        sql = "SELECT * FROM decision WHERE real='y' AND superseded_by IS NULL"
        args = []
        if key:
            sql += " AND lower(replace(project, '\\', '/'))=?"
            args.append(key)
        elif like:
            sql += " AND project LIKE ?"
            args.append(f"%{like}%")
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY ts, line, id", args)]
        answered = {p for p, r in decisions._read(decisions.pairs_path(cfg["data_dir"]), "pair").items()
                    if decisions._yn(r.get("supersede"))}
        out = {}
        for j, b in enumerate(rows):  # 1. decision vs decision
            for a in rows[:j]:
                pid = f"{a['id']}>{b['id']}"
                if pid in answered or a["project"] != b["project"] or a["ts"] >= b["ts"]:
                    continue
                if contradicts(a["text"], b["text"]):
                    out[pid] = {"id": pid, "older": a, "newer": b, "kind": "decision"}
        own = hi.own_docs(conn)
        for a in rows[-40:]:  # 2. message vs decision, the newest decisions in force
            terms = sorted(_words(a["text"]), key=len, reverse=True)[:5]
            if len(terms) < 2:
                continue
            match = " OR ".join(f'"{t}"' for t in terms)
            for m in conn.execute(
                    "SELECT c.* FROM chunk_fts JOIN chunk c ON c.rowid=chunk_fts.rowid WHERE chunk_fts MATCH ? "
                    "AND c.role='user' AND c.project=? AND c.ts > ? ORDER BY bm25(chunk_fts) LIMIT ?",
                    (match, a["project"], a["ts"], MESSAGE_CAP)):
                pid = f"{a['id']}>{m['id']}"
                if m["doc_id"] in own or pid in answered or _quote(m["text"], a["text"]):
                    continue
                if contradicts(a["text"], m["text"]):
                    out[pid] = {"id": pid, "older": a, "kind": "message",
                                "newer": {"id": m["id"], "ts": m["ts"], "text": m["text"], "project": m["project"],
                                          "source": m["source"], "speaker": "user"}}
    finally:
        conn.close()
    res = [p for p in out.values() if not any(x in (p["older"]["text"] + p["newer"]["text"]).lower() for x in mute)]
    return sorted(res, key=lambda p: p["newer"]["ts"], reverse=True)


def _clip(s, n):
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 3] + "..."


def line(p, n=70):
    o, w = p["older"], p["newer"]
    what = "message" if p["kind"] == "message" else "decision"
    return (f"contradiction: {o['ts'][:10]} decision \"{_clip(o['text'], n)}\" vs {w['ts'][:10]} {what} "
            f"\"{_clip(w['text'], n)}\". Newest wins unless you say otherwise.")


def handoff_line(cfg, key):
    """(line, pair id) for the newest unwarned open pair in this repo, or None. Off unless [f2] enabled."""
    if not config(cfg)["enabled"]:
        return None
    seen = warned(cfg["data_dir"])
    for p in pairs(cfg, key=key):
        if p["id"] not in seen:
            return line(p), p["id"]
    return None


def topic_lines(cfg, topic, project=None):
    """CONTRADICTION lines for open pairs naming the topic: shown every time (the answer to a question)."""
    if not config(cfg)["enabled"]:
        return []
    terms = hi.topic_terms(topic) or topic.lower().split()
    need = max(1, (len(terms) + 1) // 2)
    return ["CONTRADICTION: " + line(p)[len("contradiction: "):] for p in pairs(cfg, like=project)
            if sum(hi._names(p["older"]["text"] + " " + p["newer"]["text"], t) for t in terms) >= need]
