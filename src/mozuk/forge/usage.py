# SPDX-License-Identifier: AGPL-3.0-or-later
"""Usage stats from the archive (specs/usage-stats.md, U1 to U5).

Reads <data_dir>/archive and the index read-only; writes the tables `usage`, `limit_hit` and `usage_scan`
and `model_cmd` (manual /model switches)
in <data_dir>/sessions.brain. Incremental by archive byte offset (every archive frame ends on a line).
One row per API message id. EUR figures are an estimate at API prices.
"""
import json
import re
import sqlite3
import tomllib
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median

import zstandard

from mozuk.forge.parse import brain_path
from mozuk.index_db import index_path

USD_PER_EUR = 1.0827  # ECB reference rate of 2026-12-03; config key `usd_per_eur`
# Fixed system messages seen in real transcripts, matched on API error lines only. Config key `limit_phrases`.
DEFAULT_LIMIT_PHRASES = ["You've hit your 5-hour limit"]
SAVINGS_DATES = ("2026-12-03", "2026-12-04")  # skill diet, rules
ESTIMATE = "estimate, API prices"
TOKENS = ("input", "output", "cache_read", "cache_w5m", "cache_w1h")
PRICES = {i: p for p in tomllib.loads((Path(__file__).parent / "prices.toml").read_text("utf-8"))["price"]
          for i in p["ids"]}

_TABLES = """
CREATE TABLE IF NOT EXISTS usage(
    msg_id TEXT PRIMARY KEY, session_id TEXT, project TEXT, file TEXT, agent TEXT, sub INTEGER, ts TEXT,
    model TEXT, input INTEGER, output INTEGER, cache_read INTEGER, cache_w5m INTEGER, cache_w1h INTEGER);
CREATE TABLE IF NOT EXISTS limit_hit(key TEXT PRIMARY KEY, ts TEXT);
CREATE TABLE IF NOT EXISTS usage_scan(archive_path TEXT PRIMARY KEY, bytes INTEGER, phrases TEXT);
"""
_MODEL_CMD = "<command-name>/model</command-name>"
_SUFFIX = re.compile(r"(\.v\d+)?\.zst$")


def model_key(model):
    """The price table id of a transcript model id, or None when it matches no row exactly."""
    k = re.sub(r"-\d{8}$", "", (model or "").removesuffix("[1m]"))
    return k if k in PRICES else None


def _price(row):
    """[input, cache write 5m, cache write 1h, cache read, output] USD per million for one message, or None."""
    key = model_key(row["model"])
    if key is None:
        return None
    p = PRICES[key]
    prompt = row["input"] + row["cache_read"] + row["cache_w5m"] + row["cache_w1h"]
    return p["long_usd"] if "long_over" in p and prompt > p["long_over"] else p["usd"]


def write_usd(row):
    """API price of the cache writes of one message in USD; None for an unknown model."""
    p = _price(row)
    return None if p is None else (row["cache_w5m"] * p[1] + row["cache_w1h"] * p[2]) / 1e6


def cost_usd(row):
    """API price of one message in USD; None for an unknown model."""
    p = _price(row)
    if p is None:
        return None
    inp, w5, w1h, read, out = p
    return (row["input"] * inp + row["cache_w5m"] * w5 + row["cache_w1h"] * w1h
            + row["cache_read"] * read + row["output"] * out) / 1e6


def local_day(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().date().isoformat()
    except (AttributeError, ValueError):
        return "-"


def _week(day):
    if day == "-":
        return day
    y, w, _ = date.fromisoformat(day).isocalendar()
    return f"{y}-W{w:02d}"


def _new_lines(path, offset):
    """-> (lines of the complete frames after offset, new offset). A truncated tail is left for next time."""
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    out = []
    while data:
        d = zstandard.ZstdDecompressor().decompressobj()
        try:
            chunk = d.decompress(data)
        except zstandard.ZstdError:
            break
        if not d.eof:
            break
        out.append(chunk)
        offset += len(data) - len(d.unused_data)
        data = d.unused_data
    return b"".join(out).decode("utf-8", "surrogateescape").split("\n"), offset


def _index(data_dir):
    """-> ({session id: project folder}, {child transcript path without version: subagent type})."""
    p = index_path(data_dir)
    projects, agents = {}, {}
    if p.is_file():
        conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            projects = dict(conn.execute("SELECT session_id, project FROM file"))
            for path, kind in conn.execute("SELECT child_archive_path, agent_type FROM delegation_link"):
                if path:
                    agents[_SUFFIX.sub("", path)] = kind or "unknown"
        except sqlite3.OperationalError:  # table not there yet
            pass
        finally:
            conn.close()
    return projects, agents


def _count(v):
    return v if isinstance(v, int) else 0


def _rows(lines, phrases):
    """-> (usage tuples without session/file columns, limit hits) of some transcript lines."""
    usage, hits = [], []
    for ln in lines:
        if '"usage"' not in ln and "isApiErrorMessage" not in ln:
            continue
        try:
            o = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(o, dict) or o.get("type") != "assistant" or not isinstance(o.get("message"), dict):
            continue
        msg, ts = o["message"], o.get("timestamp")
        if o.get("isApiErrorMessage"):
            content = msg.get("content")
            text = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict)) \
                if isinstance(content, list) else str(content)
            if any(p.lower() in text.lower() for p in phrases):
                quota = o.get("quotaLimits")
                reset = quota.get("resetsAt") if isinstance(quota, dict) else None
                # one hit per limit window, however many retries and subagents ran into it
                hits.append((f"reset:{reset}" if reset else f"{local_day(ts)}:{text[:200]}", ts))
        u = msg.get("usage")
        mid = msg.get("id") or o.get("uuid")
        if not isinstance(u, dict) or not mid or msg.get("model") == "<synthetic>":  # synthetic: no API call
            continue
        split = u.get("cache_creation")
        if isinstance(split, dict) and ("ephemeral_5m_input_tokens" in split or "ephemeral_1h_input_tokens" in split):
            w5, w1h = _count(split.get("ephemeral_5m_input_tokens")), _count(split.get("ephemeral_1h_input_tokens"))
        else:
            w5, w1h = _count(u.get("cache_creation_input_tokens")), 0
        usage.append((mid, bool(o.get("isSidechain")), ts, str(msg.get("model") or "-"), _count(u.get("input_tokens")),
                      _count(u.get("output_tokens")), _count(u.get("cache_read_input_tokens")), w5, w1h, o.get("cwd")))
    return usage, hits


def _model_cmds(lines):
    """-> [(key, ts)] of the main-thread user messages that ran /model. Tool results quoting the tag do not count."""
    out = []
    for ln in lines:
        if _MODEL_CMD not in ln:
            continue
        try:
            o = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(o, dict) or o.get("type") != "user" or o.get("isSidechain")                 or not isinstance(o.get("message"), dict) or not o.get("timestamp"):
            continue
        content = o["message"].get("content")
        texts = [content] if isinstance(content, str) else             [b.get("text") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
        if any(str(t).lstrip().startswith(("<command-name>", "<command-message>")) and _MODEL_CMD in t for t in texts):
            out.append((o.get("uuid") or o["timestamp"], o["timestamp"]))
    return out


def extract(data_dir, cfg=None):
    """Read the new archive bytes. -> number of new usage rows."""
    phrases = (cfg or {}).get("limit_phrases") or DEFAULT_LIMIT_PHRASES
    sig = json.dumps(phrases)
    root = Path(data_dir) / "archive"
    if not root.is_dir():  # nothing archived yet: `forge status` must still work
        return 0
    projects, agents = _index(data_dir)
    conn = sqlite3.connect(brain_path(data_dir), timeout=30)
    try:
        conn.executescript(_TABLES)
        if not _has(conn, "model_cmd"):  # an older brain: read the archive once more, every stored row stays
            conn.executescript("BEGIN; CREATE TABLE model_cmd(key TEXT PRIMARY KEY, session_id TEXT, ts TEXT); "
                               "DELETE FROM usage_scan; COMMIT;")
        if conn.execute("SELECT 1 FROM usage_scan WHERE phrases!=?", (sig,)).fetchone():
            with conn:  # other phrases: count the limit hits again from the start
                conn.execute("DELETE FROM limit_hit")
                conn.execute("DELETE FROM usage_scan")
        done = dict(conn.execute("SELECT archive_path, bytes FROM usage_scan"))
        before = conn.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
        # main session files first: a message copied into a subagent file stays with the main session
        files = sorted(root.rglob("*.jsonl*.zst"), key=lambda p: (len(p.relative_to(root).parts) > 4, p.as_posix()))
        for p in files:
            apath = p.relative_to(root).as_posix()
            size, offset = p.stat().st_size, done.get(apath, 0)
            if size == offset:
                continue
            lines, end = _new_lines(p, offset if offset < size else 0)
            usage, hits = _rows(lines, phrases)
            parts = p.relative_to(root).parts
            if len(parts) < 3:  # not a transcript tree, e.g. claude-ai/records.jsonl.zst (no token counts)
                continue
            sid, base = parts[2], _SUFFIX.sub("", apath)
            with conn:
                conn.executemany(
                    "INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(msg_id) DO UPDATE SET "
                    + ", ".join(f"{c}=max({c}, excluded.{c})" for c in TOKENS),  # streamed lines grow
                    [(mid, sid, projects.get(sid) or cwd or "-", base, "main", int(side or len(parts) > 4), ts, model,
                      *tok) for mid, side, ts, model, *tok, cwd in usage])
                conn.executemany("INSERT INTO limit_hit VALUES(?,?) ON CONFLICT(key) DO UPDATE SET "
                                 "ts=min(ts, excluded.ts)", hits)
                if len(parts) == 4:  # the main transcript, not a subagent file
                    conn.executemany("INSERT OR IGNORE INTO model_cmd VALUES(?,?,?)",
                                     [(key, sid, ts) for key, ts in _model_cmds(lines)])
                conn.execute("INSERT OR REPLACE INTO usage_scan VALUES(?,?,?)", (apath, end, sig))
        with conn:  # a delegation link can arrive after the rows
            conn.executemany("UPDATE usage SET agent=? WHERE file=? AND agent!=?",
                             [(a, f, a) for f, a in agents.items()])
        return conn.execute("SELECT COUNT(*) FROM usage").fetchone()[0] - before
    finally:
        conn.close()


def _has(conn, table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone() is not None


def load_model_cmds(conn):
    """-> [(session id, ts)] of the /model commands; empty when the table is not there."""
    return conn.execute("SELECT session_id, ts FROM model_cmd").fetchall() if _has(conn, "model_cmd") else []


def load(conn):
    """-> (usage rows as dicts with `day`, limit hit days); empty when the tables are not there."""
    if not _has(conn, "usage"):
        return [], []
    cur = conn.execute("SELECT * FROM usage")
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r)) for r in cur]
    for r in rows:
        r["day"] = local_day(r["ts"])
    return rows, [local_day(r[0]) for r in conn.execute("SELECT ts FROM limit_hit")]


def load_data(data_dir):
    if not Path(brain_path(data_dir)).is_file():
        return [], []
    conn = sqlite3.connect(brain_path(data_dir), timeout=30)
    try:
        conn.executescript(_TABLES)
        return load(conn)
    finally:
        conn.close()


def total(rows):
    t = dict.fromkeys(TOKENS, 0) | {"messages": 0, "usd": 0.0, "unknown": 0}
    for r in rows:
        t["messages"] += 1
        for c in TOKENS:
            t[c] += r[c]
        usd = cost_usd(r)
        if usd is None:
            t["unknown"] += 1
        else:
            t["usd"] += usd
    return t


def aggregate(rows, by):
    """{value of `by` (session_id, day, project, model, agent): total()}."""
    groups = {}
    for r in rows:
        groups.setdefault(r[by], []).append(r)
    return {k: total(v) for k, v in sorted(groups.items())}


def eur(t, cfg=None):
    """EUR estimate of a total: `?` when no price is known, `x+?` when only some messages have one."""
    if t["unknown"] and t["unknown"] == t["messages"]:
        return "?"
    return f"{t['usd'] / float((cfg or {}).get('usd_per_eur', USD_PER_EUR)):.2f}" + ("+?" if t["unknown"] else "")


def tokens_text(t):
    return (f"input {t['input']}, output {t['output']}, cache read {t['cache_read']}, "
            f"cache write 5m {t['cache_w5m']}, cache write 1h {t['cache_w1h']}")


def cache_read_share(t):
    all_in = t["input"] + t["cache_read"] + t["cache_w5m"] + t["cache_w1h"]
    return round(t["cache_read"] / all_in, 3) if all_in else None


def start_context(rows):
    """{date: ((median tokens, sessions) before, (median, sessions) on or after)}; the first main-session
    message of each session."""
    first = {}
    for r in rows:
        if not r["sub"] and r["day"] != "-" and (r["session_id"] not in first or r["ts"] < first[r["session_id"]]["ts"]):
            first[r["session_id"]] = r
    side = lambda v: (int(median(v)) if v else None, len(v))  # noqa: E731
    size = [(r["day"], r["input"] + r["cache_read"] + r["cache_w5m"] + r["cache_w1h"]) for r in first.values()]
    return {d: (side([n for day, n in size if day < d]), side([n for day, n in size if day >= d]))
            for d in SAVINGS_DATES}


def hits_per_week(days):
    return dict(sorted(Counter(map(_week, days)).items()))


def savings_lines(rows, share_rows, hit_days):
    """The three savings numbers (D4)."""
    num = lambda v: "-" if v is None else v  # noqa: E731
    out = [f"start context median tokens, split at {d}: before {num(b[0])} (sessions {b[1]}), "
           f"after {num(a[0])} (sessions {a[1]})" for d, (b, a) in start_context(rows).items()]
    out.append(f"cache read share of input: {num(cache_read_share(total(share_rows)))}")
    weeks = hits_per_week(hit_days)
    out.append("limit hits per week: " + (", ".join(f"{w}={n}" for w, n in weeks.items()) or "0"))
    return out


def status_lines(data_dir, cfg=None, today=None):
    """The three `forge status` lines: the last 7 local days, today included."""
    rows, hits = load_data(data_dir)
    since = ((today or date.today()) - timedelta(days=6)).isoformat()
    t = total([r for r in rows if r["day"] >= since])
    return [f"tokens last 7 days: {tokens_text(t)}",
            f"API-equivalent last 7 days: EUR {eur(t, cfg)} ({ESTIMATE})",
            f"limit hits last 7 days: {sum(d >= since for d in hits)}"]


def table_lines(data_dir, cfg=None, by="day", since=None):
    """Local tables for `mozuk usage` (may name projects: never goes into the report)."""
    rows, hits = load_data(data_dir)
    if since:
        rows, hits = [r for r in rows if r["day"] >= since], [d for d in hits if d >= since]
    head = [by, "messages", "input", "output", "cache_read", "cache_w5m", "cache_w1h", "EUR"]
    body = [[k, *(str(t[c]) for c in ("messages", *TOKENS)), eur(t, cfg)]
            for k, t in [*aggregate(rows, by).items(), ("total", total(rows))]]
    widths = [max(map(len, col)) for col in zip(head, *body)]
    table = ["  ".join(v.ljust(w) if i == 0 else v.rjust(w) for i, (v, w) in enumerate(zip(line, widths)))
             for line in (head, *body)]
    rate = (cfg or {}).get("usd_per_eur", USD_PER_EUR)
    return [f"mozuk usage by {by} (EUR: {ESTIMATE}, USD per EUR {rate})", *table, *savings_lines(rows, rows, hits)]
