# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phase 3 T3: history index and hybrid search (P2, P4, P12).

Own file <data_dir>/history/index.sqlite, so parse.py's schema rebuild never drops it. Chunk ids are a hash of
(source, doc, line, part), so a rebuild gives the same ids (P2). Vectors come from the content-hash cache, so
unchanged text is never embedded again. Search = FTS5 BM25 top 50 + brute-force vector top 50, fused with RRF.
"""
import datetime
import json
import os
import re
import sqlite3
import sys
import zlib
from pathlib import Path

import numpy as np

from mozuk import history, history_expand
from mozuk.forge.embed import DEFAULT_MODEL, EmbedError, cached
from mozuk.forge.parse import _DECISION_RX
from mozuk.forge.playbook import MAX_TERMS, rrf

TOP = 50
EMBED_BATCH = 200
FTS_SQL = "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(text, project, content='', tokenize='unicode61')"
SCHEMA = """
CREATE TABLE IF NOT EXISTS chunk(
    id TEXT PRIMARY KEY, source TEXT, doc_id TEXT, project TEXT, ts TEXT, role TEXT, lang TEXT,
    archive_path TEXT, line INTEGER, part INTEGER, text TEXT, hash TEXT);
CREATE TABLE IF NOT EXISTS vec(id TEXT PRIMARY KEY, hash TEXT, v BLOB);
CREATE INDEX IF NOT EXISTS chunk_doc ON chunk(doc_id, role, line);
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(text, project, content='', tokenize='unicode61');
CREATE TABLE IF NOT EXISTS quote(id TEXT PRIMARY KEY, original TEXT);
CREATE TABLE IF NOT EXISTS summary(key TEXT PRIMARY KEY, text TEXT, model TEXT, ts TEXT, secs REAL, tokens INTEGER);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE INDEX IF NOT EXISTS chunk_path ON chunk(archive_path);  -- `generation` counts non-live rows from this index, not the table
"""
# A chunk that repeats an older one (a quote, a pasted copy, a recall table) is linked to the oldest copy. Overlap is
# measured on sampled 5-word shingles, so a quote with a few words around it still links and a restatement in fresh
# words does not.
QUOTE_OVERLAP = 0.6
SHINGLE = 5
MIN_SHINGLES = 6  # about 30 words: a shorter chunk is too small to call a quote
MAX_POSTING = 30  # a shingle found in more chunks than this is boilerplate and proves nothing
_WRAP = re.compile(r"</?pasted_content[^>]*>")


def index_file(data_dir):
    return Path(data_dir) / "history" / "index.sqlite"


class _Conn(sqlite3.Connection):
    """`with conn:` takes the write lock before the first read. A row read without it can be replaced by another process
    before its keyword 'delete': the contentless FTS table is then told the wrong text and keeps entries for a row
    that is gone ("database disk image is malformed" on search, while both SQLite integrity checks say ok)."""

    def __enter__(self):
        if not self.in_transaction:
            self.execute("BEGIN IMMEDIATE")
        return self


def open_db(data_dir):
    p = index_file(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=30, factory=_Conn)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")  # the live Stop-hook append and a running sync() do not block each other
    conn.execute("PRAGMA busy_timeout=30000")
    conn.executescript(SCHEMA)
    _adopt_embed_meta(conn)
    return conn


def fts_ghosts(conn):
    """Rows the keyword index still holds although it was told to delete them. Reads only; any number above 0 means
    keyword search fails on the words those entries hold."""
    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.chunk_instance USING fts5vocab(main, chunk_fts, 'instance')")
    return conn.execute("SELECT COUNT(DISTINCT doc) FROM temp.chunk_instance "
                        "WHERE doc NOT IN (SELECT id FROM chunk_fts_docsize)").fetchone()[0]


def rebuild_fts(conn):
    """Make the keyword index again from the messages, in one transaction. The messages are not touched."""
    with conn:
        conn.execute("DROP TABLE chunk_fts")
        conn.execute(FTS_SQL)
        conn.execute("INSERT INTO chunk_fts(rowid, text, project) SELECT rowid, text, project FROM chunk")


class EmbedMismatch(RuntimeError):
    """The embedder is not the one that made the stored vectors; mixing them would rank nonsense."""


def model_of(emb):
    """The model name of an embedder, looking through the cache wrapper; '' when it has none (a test double)."""
    while emb is not None:
        if isinstance(getattr(emb, "name", None), str):
            return emb.name
        emb = getattr(emb, "inner", None)
    return ""


def _adopt_embed_meta(conn):
    """R3.3: an index with vectors and no meta was built before the meta existed, with the default model."""
    if conn.execute("SELECT 1 FROM meta WHERE k='embed_model'").fetchone():
        return
    row = conn.execute("SELECT length(v) FROM vec LIMIT 1").fetchone()
    if row:
        with conn:
            conn.executemany("INSERT OR REPLACE INTO meta VALUES(?,?)",
                             [("embed_model", DEFAULT_MODEL), ("embed_dim", str(row[0] // 4))])


def embed_conflict(conn, name, dim):
    """'' when these vectors may join the stored ones, else the one-line refusal naming both and the fix."""
    m = dict(conn.execute("SELECT k, v FROM meta").fetchall())
    if "embed_model" not in m or not conn.execute("SELECT 1 FROM vec LIMIT 1").fetchone():
        return ""  # nothing stored yet: the first vectors decide
    have, size = m["embed_model"], int(m["embed_dim"])
    if int(dim) == size and (not name or not have or have == "unknown" or name == have):
        return ""
    return (f"the index holds {have} vectors ({size} numbers) but the embedder is {name or 'unnamed'} ({dim}). "
            "Fix: mozuk history index --rebuild-vectors, or set the model back")


def record_embed(conn, name, dim):
    conn.executemany("INSERT OR REPLACE INTO meta VALUES(?,?)",
                     [("embed_model", name or "unknown"), ("embed_dim", str(int(dim)))])


def rebuild_vectors(cfg):
    """Forget every stored vector and the recorded model; the next sync embeds everything with the current model."""
    conn = open_db(cfg["data_dir"])
    try:
        with conn:
            conn.execute("DELETE FROM vec")
            conn.execute("DELETE FROM meta WHERE k IN ('embed_model', 'embed_dim')")
    finally:
        conn.close()
    for n in ("vec.json", "vec_ids.json", "vec.npy"):  # the on-disk matrix would still have the old shape
        (cache_dir(cfg["data_dir"]) / n).unlink(missing_ok=True)


def needs_embedding(conn):
    """How many archive chunks have no vector yet: the mark of a keyword-only index. Summaries and live rows never get
    one here (live.py embeds the live rows)."""
    return conn.execute("SELECT COUNT(*) FROM chunk c LEFT JOIN vec v ON v.id = c.id WHERE v.id IS NULL "
                        "AND c.role != 'summary' AND c.archive_path IS NOT 'live'").fetchone()[0]


def sync(cfg, embedder=None, min_free=None, free=None):
    """Make the index match the chunker: add new chunks, drop chunks that vanished (excluded chats).
    Every chunk is searchable by keyword at once. Vectors (bge-m3 through Ollama) are added when the embedder works and
    min_free bytes of RAM are free (None: no RAM check); otherwise the chunks stay keyword-only, with no vector row,
    and the next sync with enough RAM embeds them (idempotent). Returns counts only, plus why embedding stopped."""
    from mozuk import ram
    data_dir = cfg["data_dir"]
    chunks = list(history.all_chunks(cfg))
    reason = ""
    if min_free is not None and (free or ram.free_ram)() < min_free:
        reason = "low RAM"
    emb = None
    if not reason:
        try:
            emb = embedder or cached(cfg)
        except (EmbedError, OSError, ConnectionError, RuntimeError):
            reason = "Ollama unavailable"
    conn = open_db(data_dir)
    try:
        have = {r["id"]: r["hash"] for r in conn.execute("SELECT id, hash FROM chunk WHERE role != 'summary' "
                                                   "AND archive_path IS NOT 'live'")}  # summaries and live rows (see live.py) are kept
        has_vec = {r[0] for r in conn.execute("SELECT id FROM vec")}
        new = [c for c in chunks if have.get(c.id) != c.hash]
        gone = set(have) - {c.id for c in chunks}
        new_ids = {c.id for c in new}
        backfill = [c for c in chunks if c.id not in new_ids and c.id not in has_vec]  # indexed earlier without a vector
        vecs, name, dim = {}, "", 0
        todo = new + backfill
        if todo and not reason:
            # the embedder gets only texts it has not got in its cache; CachedEmbedder does that itself
            for i in range(0, len(todo), EMBED_BATCH):  # each batch lands in the cache, so a crash loses at most one
                part = todo[i:i + EMBED_BATCH]
                try:
                    arr = emb.embed_docs([c.text for c in part])
                except (EmbedError, OSError, ConnectionError, RuntimeError):
                    reason = "Ollama unavailable"
                    break
                if i == 0:
                    name, dim = model_of(emb), np.asarray(arr).shape[-1]
                    bad = embed_conflict(conn, name, dim)
                    if bad:
                        reason = bad
                        break
                vecs.update({c.id: arr[j] for j, c in enumerate(part)})
                print(f"embedded {min(i + EMBED_BATCH, len(todo))}/{len(todo)}", file=sys.stderr, flush=True)
        with conn:
            if vecs:
                record_embed(conn, name, dim)
            for cid in gone | {c.id for c in new}:
                row = conn.execute("SELECT rowid, text, project FROM chunk WHERE id=?", (cid,)).fetchone()
                if row:
                    conn.execute("INSERT INTO chunk_fts(chunk_fts, rowid, text, project) VALUES('delete',?,?,?)",
                                 (row["rowid"], row["text"], row["project"]))
                    conn.execute("DELETE FROM chunk WHERE id=?", (cid,))
                    conn.execute("DELETE FROM vec WHERE id=?", (cid,))
            for c in new:
                cur = conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, lang, archive_path, "
                                   "line, part, text, hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (c.id, c.source, c.doc_id, c.project, c.ts, c.role, c.lang, c.archive_path,
                                    c.line, c.part, c.text, c.hash))
                conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)",
                             (cur.lastrowid, c.text, c.project))
                if c.id in vecs:
                    conn.execute("INSERT OR REPLACE INTO vec(id, hash, v) VALUES(?,?,?)",
                                 (c.id, c.hash, vecs[c.id].astype(np.float32).tobytes()))
            for c in backfill:
                if c.id in vecs:
                    conn.execute("INSERT OR REPLACE INTO vec(id, hash, v) VALUES(?,?,?)",
                                 (c.id, c.hash, vecs[c.id].astype(np.float32).tobytes()))
        with conn:  # live rows (no vec) are replaced by the archive: drop those it already covers
            covered = conn.execute(
                "SELECT l.id, l.rowid, l.text, l.project FROM chunk l WHERE l.archive_path='live' AND EXISTS "
                "(SELECT 1 FROM chunk a WHERE a.doc_id=l.doc_id AND a.role != 'summary' AND a.archive_path IS NOT 'live' "
                "AND a.ts >= l.ts)").fetchall()
            for row in covered:
                conn.execute("INSERT INTO chunk_fts(chunk_fts, rowid, text, project) VALUES('delete',?,?,?)",
                             (row["rowid"], row["text"], row["project"]))
                conn.execute("DELETE FROM chunk WHERE id=?", (row["id"],))
                conn.execute("DELETE FROM vec WHERE id=?", (row["id"],))  # the live queue may have embedded it
        with conn:  # a summary goes with its session: an excluded or vanished session loses it too
            orphans = [r["id"] for r in conn.execute(
                "SELECT id FROM chunk WHERE role='summary' AND doc_id NOT IN (SELECT doc_id FROM chunk WHERE role != 'summary')")]
            for cid in orphans:
                row = conn.execute("SELECT rowid, text, project, source, doc_id FROM chunk WHERE id=?", (cid,)).fetchone()
                conn.execute("INSERT INTO chunk_fts(chunk_fts, rowid, text, project) VALUES('delete',?,?,?)",
                             (row["rowid"], row["text"], row["project"]))
                conn.execute("DELETE FROM chunk WHERE id=?", (cid,))
                conn.execute("DELETE FROM vec WHERE id=?", (cid,))
                conn.execute("DELETE FROM summary WHERE key=?", (f"{row['source']}:{row['doc_id']}",))
        link_quotes(conn)
        left = needs_embedding(conn)
    finally:
        conn.close()
        if embedder is None:
            close_embedder(emb)  # Windows cannot delete a folder with an open embed cache
    if left:
        print(f"{left} chunks are searchable by keyword only ({reason or 'not embedded yet'}); the next index run with "
              "Ollama up and enough free RAM embeds them", file=sys.stderr, flush=True)
    return {"chunks": len(chunks), "added": len(new), "removed": len(gone), "embedded": len(vecs),
            "needs_embedding": left, "reason": reason}


def _shingles(text):
    words = re.findall(r"\w+", _WRAP.sub(" ", text).lower())
    keep = set()
    for i in range(len(words) - SHINGLE + 1):
        h = zlib.crc32(" ".join(words[i:i + SHINGLE]).encode())
        if h & 3 == 0:  # a quarter of them is plenty to measure overlap
            keep.add(h)
    return keep


def link_quotes(conn):
    """Fill the quote table: every chunk with at least QUOTE_OVERLAP of its shingles inside one older chunk (another
    message) points at the oldest chunk holding that text. Originals are never linked, so there are no chains.
    Returns the number of links."""
    rows = conn.execute("SELECT id, doc_id, line, text FROM chunk ORDER BY ts, line, part, id").fetchall()
    post, meta, out = {}, [], []
    for r in rows:
        idx, sh = len(meta), _shingles(r["text"])
        meta.append((r["id"], r["doc_id"], r["line"]))
        if len(sh) < MIN_SHINGLES:
            continue
        seen = {}
        for s in sh:
            owners = post.get(s, ())
            if len(owners) <= MAX_POSTING:
                for j in owners:
                    if meta[j][1:] != meta[idx][1:]:  # the parts of one message are not quotes of each other
                        seen[j] = seen.get(j, 0) + 1
        best = max(seen, key=lambda j: (seen[j], -j), default=None)
        if best is not None and seen[best] / len(sh) >= QUOTE_OVERLAP:
            out.append((r["id"], meta[best][0]))
        else:
            for s in sh:
                post.setdefault(s, []).append(idx)
    with conn:
        conn.execute("DELETE FROM quote")
        conn.executemany("INSERT INTO quote(id, original) VALUES(?,?)", out)
    return len(out)


SELF_MINUTES = 30


def migrate_projects(data_dir, apply=False):
    """One-time: rewrite stored project values that are not the long form of their folder (paths.canon), so an 8.3
    short path or a junction and the real path are one project. Dry run unless apply. Counts only."""
    from .paths import canon
    conn = open_db(data_dir)
    try:
        scanned = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]  # every row is read by the project scan
        changes = {}
        for (p,) in conn.execute("SELECT DISTINCT project FROM chunk WHERE project IS NOT NULL AND project != ''"):
            new = canon(p)
            if new != p:
                changes[p] = new
        rows = decisions = 0
        with conn:
            for old, new in changes.items():
                for r in conn.execute("SELECT rowid, text FROM chunk WHERE project=?", (old,)).fetchall():
                    rows += 1
                    if not apply:
                        continue
                    if conn.execute("SELECT 1 FROM chunk_fts WHERE rowid=?", (r["rowid"],)).fetchone():
                        conn.execute("INSERT INTO chunk_fts(chunk_fts, rowid, text, project) VALUES('delete',?,?,?)",
                                     (r["rowid"], r["text"], old))
                        conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)", (r["rowid"], r["text"], new))
                    conn.execute("UPDATE chunk SET project=? WHERE rowid=?", (new, r["rowid"]))
                n = conn.execute("SELECT COUNT(*) FROM decision WHERE project=?", (old,)).fetchone()[0]
                decisions += n
                if apply and n:
                    conn.execute("UPDATE decision SET project=? WHERE project=?", (new, old))
        return {"scanned": scanned, "projects": len(changes), "chunks": rows, "decisions": decisions,
                "applied": bool(apply)}
    finally:
        conn.close()


def own_docs(conn, session=None, now=None):
    """Doc ids a caller never gets back: its own session (CLAUDE_CODE_SESSION_ID, which Claude Code gives the MCP
    server, hooks and shells it starts). When that is unknown: every code session with a chunk from the last
    SELF_MINUTES, since one of them is probably the caller."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "") if session is None else session
    if sid:
        return {sid}
    cutoff = ((now or datetime.datetime.now(datetime.timezone.utc))
              - datetime.timedelta(minutes=SELF_MINUTES)).strftime("%Y-%m-%dT%H:%M:%S")
    return {r[0] for r in conn.execute("SELECT doc_id FROM chunk WHERE source='code' GROUP BY doc_id "
                                       "HAVING MAX(ts) >= ?", (cutoff,))}


def _quote_map(conn):
    return {r["id"]: r["original"] for r in conn.execute("SELECT id, original FROM quote")}


def _collapse(scores, links, allowed):
    """The original of a group takes the group's best score and its copies drop out. A copy whose original is not
    visible (filtered out) stays."""
    out = {}
    for cid, s in scores.items():
        key = links[cid] if links.get(cid) in allowed else cid
        out[key] = max(out.get(key, 0.0), s)
    return out


def _matrix(conn, ids=None):
    rows = conn.execute("SELECT id, v FROM vec").fetchall()
    rows = [r for r in rows if ids is None or r["id"] in ids]
    if not rows:
        return [], np.zeros((0, 0), dtype=np.float32)
    m = np.stack([np.frombuffer(r["v"], dtype=np.float32) for r in rows])
    m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-12
    return [r["id"] for r in rows], m


_CACHE = {}


def generation(conn):
    """What the in-process caches depend on: the archive rows (live rows excluded) and the vectors. A live append (the
    Stop hook, after every turn) changes the file but not this, so it no longer throws the caches away; a sync, a
    delete or a new vector does change it."""
    n, mx = conn.execute("SELECT COUNT(*), IFNULL(MAX(rowid), 0) FROM chunk WHERE archive_path IS NOT 'live'").fetchone()
    return (int(n), int(mx)) + _table_key(conn, "vec")


def _cached(conn, data_dir, key, build):
    """In-process memo keyed on the index generation (see `generation`): a sync makes it stale, a search or a live
    append never does."""
    full = (key, str(index_file(data_dir)), generation(conn))
    if full not in _CACHE:
        for k in [k for k in _CACHE if k[:2] == full[:2]]:
            del _CACHE[k]
        _CACHE[full] = build(conn)
    return _CACHE[full]


def cache_dir(data_dir):
    return Path(data_dir) / "history" / "cache"


def _table_key(conn, table):
    n, mx = conn.execute(f"SELECT COUNT(*), IFNULL(MAX(rowid), 0) FROM {table}").fetchone()
    return int(n), int(mx)


def _write_atomic(path, write):
    """Write to a temp file and swap it in. A reader holding the old file (Windows) only means: try next time."""
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        write(tmp)
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)


def _disk_matrix(conn, data_dir):
    """(ids, normalised float32 matrix) of every vector, kept on disk between processes: a new process loads one
    file instead of decoding every row. New rows are appended; a delete or replace rebuilds the file."""
    d = cache_dir(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    key = _table_key(conn, "vec")
    meta_p, ids_p, mat_p = d / "vec.json", d / "vec_ids.json", d / "vec.npy"
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        ids = json.loads(ids_p.read_text(encoding="utf-8"))
        m = np.load(mat_p) if ids else np.zeros((0, 0), dtype=np.float32)
        if len(ids) != meta["n"] or (ids and m.shape[0] != len(ids)):
            raise ValueError("cache files disagree")
    except (OSError, ValueError, KeyError):
        meta, ids, m = None, None, None
    if meta and [meta["n"], meta["max"]] == list(key):
        return ids, m
    if meta and key[1] >= meta["max"]:
        new = conn.execute("SELECT id, v FROM vec WHERE rowid > ? ORDER BY rowid", (meta["max"],)).fetchall()
        if meta["n"] + len(new) == key[0] and not ({r["id"] for r in new} & set(ids)):  # only appends since last time
            if new:
                add = np.stack([np.frombuffer(r["v"], dtype=np.float32) for r in new])
                add /= np.linalg.norm(add, axis=1, keepdims=True) + 1e-12
                m = add if not ids else np.vstack([m, add])
                ids = ids + [r["id"] for r in new]
            _save_matrix(d, key, ids, m)
            return ids, m
    ids, m = _matrix(conn)
    _save_matrix(d, key, ids, m)
    return ids, m


def _save_matrix(d, key, ids, m):
    def npy(t):
        with open(t, "wb") as f:  # closed before the swap: Windows will not replace an open file
            np.save(f, np.ascontiguousarray(m, dtype=np.float32))
    _write_atomic(d / "vec.npy", npy)
    _write_atomic(d / "vec_ids.json", lambda t: t.write_text(json.dumps(ids), encoding="utf-8"))
    _write_atomic(d / "vec.json", lambda t: t.write_text(json.dumps({"n": key[0], "max": key[1]}), encoding="utf-8"))


def _subset(conn, data_dir, allowed):
    """(ids of the allowed chunks, their row numbers in the full matrix, the full matrix)."""
    ids, m = _cached(conn, data_dir, "mat", lambda c: _disk_matrix(c, data_dir))
    pos = _cached(conn, data_dir, "pos", lambda c: {cid: i for i, cid in enumerate(ids)})
    keep = sorted(pos[i] for i in allowed if i in pos)
    return [ids[i] for i in keep], keep, m


def _filter_sql(source, project, since, until, lang):
    where, args = [], []
    if source:
        where.append("c.source=?")
        args.append(source)
    if project:
        where.append("c.project LIKE ?")
        args.append(f"%{project}%")
    if since:
        where.append("substr(c.ts,1,10)>=?")
        args.append(since)
    if until:
        where.append("substr(c.ts,1,10)<=?")
        args.append(until)
    if lang:
        where.append("c.lang=?")
        args.append(lang)
    return (" AND " + " AND ".join(where)) if where else "", args


DECAY_DAYS = 30
EXPAND = True  # the eval switches it off to measure the expansion; the config decides whether it runs at all
EXPAND_WEIGHT = 0.7
# Short queries (few rare words) are usually a name, an identifier or a keyword pair: there exact words beat meaning,
# so the keyword side counts more in the fusion (eval Q1, a short vague code question: gold was keyword #3, fused #6).
SHORT_TERMS = 3
KW_WEIGHT_SHORT = 1.5
# Fusion weights of the ranked lists (the vector list is the unit). Phase 4b E3 fits them on the dev set.
KW_WEIGHT, DEC_WEIGHT = 1.0, 1.0
KW_WEIGHT_BG = 1.0  # E3: keyword-list weight for Bulgarian questions; most sessions are English, so their words rarely match
MAX_DF = 0.10  # a query word found in more than this share of chunks is a stopword for this corpus
MIN_COMMON = 20  # ...and in at least this many: in a tiny archive 10% rounds to 0 chunks and every word matching anything looks common


# Bulgarian puts the article and the plural at the end of the word ("цена", "цените", "цената"), and FTS5 matches whole
# words only. A Cyrillic word of 5+ letters is searched by its stem as a prefix. Latin words stay exact.
_BG_ENDINGS = ("ията", "овете", "ият", "ите", "ата", "ото", "ето", "ове", "ия", "та", "то", "те", "ът", "ят",
               "а", "я", "и", "е", "о", "у")
STEM_MIN = 4


def _stem(word):
    """(stem, is_prefix). A Cyrillic word of 5+ letters loses one ending when STEM_MIN letters stay."""
    if len(word) < 5 or not _CYR.search(word):
        return word, False
    for end in _BG_ENDINGS:
        if word.endswith(end) and len(word) - len(end) >= STEM_MIN:
            return word[:-len(end)], True
    return word, True


def _fts_term(word):
    stem, prefix = _stem(word)
    return f'"{stem}"*' if prefix else f'"{stem}"'


def _term_hits(terms, text, stems=None):
    """How many of the query terms the text holds, a stemmed term by prefix. stems: [_stem(t) for t in terms],
    passed by callers that count many texts against the same terms."""
    words = set(re.findall(r"\w+", text.lower()))
    n = 0
    for stem, prefix in stems or [_stem(t) for t in terms]:
        n += any(w.startswith(stem) for w in words) if prefix else stem in words
    return n


def _keyword_terms(conn, query):
    """Query words without those that sit in over MAX_DF of the chunks. RRF uses ranks only, so a chunk that
    matches just "the" would otherwise get full keyword weight (P5: hybrid 46/90 against vector 79/90).
    If every word is that common, all of them are kept. The count is of the word as typed, not of its stem: a stem
    matches every form, and would turn a rare word into a common one."""
    words = list(dict.fromkeys(w for w in re.findall(r"\w+", query.lower()) if len(w) > 1))[:MAX_TERMS]
    total = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0] or 1
    limit = max(MAX_DF * total, MIN_COMMON)
    rare = [w for w in words
            if conn.execute("SELECT COUNT(*) FROM chunk_fts WHERE chunk_fts MATCH ?", (f'"{w}"',)).fetchone()[0] <= limit]
    return rare or words


def _keyword_ids(conn, query, allowed):
    """BM25-ordered ids (best first, at most TOP) of allowed chunks holding at least half of the query's terms:
    one shared word among many is noise, and RRF would still give it a top keyword rank. The chat title or project
    counts too: the index holds it, and "the hosting chat about the brochure" names the title."""
    terms = _keyword_terms(conn, query)
    if not terms:
        return []
    need, out = (len(terms) + 1) // 2, []
    match = " OR ".join(_fts_term(w) for w in terms)
    try:
        top = conn.execute("SELECT c.id, c.text, c.project FROM chunk_fts JOIN chunk c ON c.rowid=chunk_fts.rowid "
                           "WHERE chunk_fts MATCH ? ORDER BY bm25(chunk_fts), c.id LIMIT 500", (match,)).fetchall()
    except sqlite3.DatabaseError:  # damaged keyword index: the vectors still answer; `mozuk doctor` reports it
        return []
    for r in top:
        if r["id"] in allowed and _term_hits(terms, f"{r['text']} {r['project']}") >= need:
            out.append(r["id"])
            if len(out) >= TOP:
                break
    return out


# Latin-letter Bulgarian ("kakav hosting izbrahme li za brosurata") names nothing in a Cyrillic chat, so the keyword side
# rewrites such words to the Cyrillic words the index really holds. The vector side keeps the query as typed.
_LAT2 = (("sht", ("щ",)), ("sh", ("ш",)), ("ch", ("ч",)), ("zh", ("ж",)), ("ts", ("ц",)), ("yu", ("ю",)),
         ("ju", ("ю",)), ("ya", ("я",)), ("ja", ("я",)), ("yo", ("ьо", "йо")))
_LAT1 = {"a": "аъ", "b": "б", "c": "цчк", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "ий", "j": "йж",
         "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "яч", "r": "р", "s": "сш", "t": "т",
         "u": "уъ", "v": "в", "w": "в", "x": ("х", "кс"), "y": "йъу", "z": "зж", "4": "ч", "6": "ш"}
_ARTICLE = {"ta", "to", "te", "at", "yt", "ut", "qt", "a", "i", "ite", "ia", "ya"}  # "brosura-ta": the index may hold only the stem
_CYR = re.compile("[Ѐ-ӿ]")


def _vocab(conn):
    """(sorted Cyrillic terms, {term: chunks holding it}) for every indexed word."""
    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.chunk_vocab USING fts5vocab(main, chunk_fts, 'row')")
    df = {r[0]: r[1] for r in conn.execute("SELECT term, doc FROM temp.chunk_vocab")}
    return sorted(t for t in df if _CYR.search(t)), df


def _to_cyrillic(word, terms, df):
    """Indexed Cyrillic words a Latin-letter word can stand for, most used first, two at most: the word itself
    and, when it ends in an article, its stem. [] when the index holds neither."""
    import bisect
    found = {}

    def walk(pos, built):
        if len(found) >= 12:
            return
        if pos == len(word):
            if built in df:
                found[built] = df[built]
            return
        if len(built) >= 4 and built in df and word[pos:] in _ARTICLE:
            found[built] = df[built]
        opts = [(len(lat), c) for lat, cyr in _LAT2 if word.startswith(lat, pos) for c in cyr]
        opts += [(1, c) for c in _LAT1.get(word[pos], ())]
        for n, c in opts:
            i = bisect.bisect_left(terms, built + c)
            if i < len(terms) and terms[i].startswith(built + c):  # some indexed word starts like this
                walk(pos + n, built + c)

    walk(0, "")
    return sorted(found, key=lambda t: (-found[t], t))[:2]


def latin_bg(conn, data_dir, query):
    """The query with Latin-letter Bulgarian words swapped for indexed Cyrillic ones. Unchanged unless at least two
    words of 4+ letters are better known in Cyrillic than as typed, so an English query stays as it is."""
    words = re.findall(r"\w+", query.lower())
    if not words or _CYR.search(query):
        return query
    terms, df = _cached(conn, data_dir, "vocab", _vocab)
    cand = {w: _to_cyrillic(w, terms, df) for w in dict.fromkeys(words) if w.isascii() and len(w) >= 2}
    better = {w: c for w, c in cand.items() if c and df[c[0]] > df.get(w, 0)}
    if sum(len(w) >= 4 for w in better) < 2:
        return query
    # a word also common as typed ("hosting") keeps both forms: in a Bulgarian sentence it may be either
    return " ".join(x for w in words for x in (better.get(w) or [w, *cand.get(w, [])[:1]]))


def _decision_ids(conn, query, allowed):
    """Chunks holding a decision Doan judged real, best first, when the decision text holds at least half of the
    query's words (two at least). A short answer such as "2 try ocr first, then ai" is a decision the keyword side
    ranks low, because its only rare word is in many chats."""
    words = {w for w in re.findall(r"\w+", query.lower()) if len(w) > 1} - _STOP
    need = max(2, (len(words) + 1) // 2)
    try:
        rows = conn.execute("SELECT doc_id, line, text, ts FROM decision WHERE real='y' AND source!='rules'").fetchall()
    except sqlite3.OperationalError:
        return []  # no decision sync yet
    scored = []
    for r in rows:
        n = len(words & set(re.findall(r"\w+", r["text"].lower())))
        if n >= need:
            scored.append((-n, r["ts"], r["doc_id"], r["line"]))
    out = []
    for _, _, doc, line in sorted(scored, key=lambda s: (s[0], s[1]), reverse=False):
        parts = conn.execute("SELECT id, text FROM chunk WHERE doc_id=? AND line=? ORDER BY part", (doc, line)).fetchall()
        parts = [p for p in parts if p["id"] in allowed]
        if parts:  # of a long message, the part that shares most words with the query
            best = max(parts, key=lambda p: len(words & set(re.findall(r"\w+", p["text"].lower()))))
            if best["id"] not in out:
                out.append(best["id"])
    return out[:TOP]


def _has_decision(text):
    t = text.replace("’", "'")
    return any(rx.search(t) for rx in _DECISION_RX)


def _decision_chunk_ids(conn, data_dir):
    """Ids of assistant chunks that hold a decision phrase, kept on disk and grown with new rows only: the regexes
    run once per chunk, not once per process."""
    d = cache_dir(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    p = d / "decision_ids.json"
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
        have, last = set(st["ids"]), int(st["max"])
    except (OSError, ValueError, KeyError):
        have, last = set(), 0
    rows = conn.execute("SELECT rowid, id, text FROM chunk WHERE role='assistant' AND rowid > ?", (last,)).fetchall()
    if rows or not p.is_file():
        have |= {r["id"] for r in rows if _has_decision(r["text"])}
        last = max([last] + [r["rowid"] for r in rows])
        _write_atomic(p, lambda t: t.write_text(json.dumps({"max": last, "ids": sorted(have)}), encoding="utf-8"))
    return have  # ids of rows deleted since stay in the set: harmless, the decay query never returns them


def _decayed(conn, today, data_dir=None):
    """Ids hidden from the default view (P9): assistant chunks older than DECAY_DAYS, except the last reply of
    a document and any chunk that holds a decision phrase. Nothing is deleted."""
    cutoff = (today - datetime.timedelta(days=DECAY_DAYS)).isoformat()
    if data_dir is None:
        rows = conn.execute("SELECT c.id, c.text FROM chunk c JOIN (SELECT doc_id, MAX(line) ml FROM chunk "
                            "WHERE role='assistant' GROUP BY doc_id) m ON m.doc_id=c.doc_id "
                            "WHERE c.role='assistant' AND substr(c.ts,1,10)<? AND c.line<m.ml", (cutoff,))
        return {r["id"] for r in rows if not _has_decision(r["text"])}
    keep = _decision_chunk_ids(conn, data_dir)
    rows = conn.execute("SELECT c.id FROM chunk c JOIN (SELECT doc_id, MAX(line) ml FROM chunk "
                        "WHERE role='assistant' GROUP BY doc_id) m ON m.doc_id=c.doc_id "
                        "WHERE c.role='assistant' AND substr(c.ts,1,10)<? AND c.line<m.ml", (cutoff,))
    return {r["id"] for r in rows} - keep


# "the last thing we changed", "latest", "последната": the asker wants the newest of the good candidates, so the best
# RECENT_POOL fused hits are put newest first. The rest keep their fused order.
_RECENT = re.compile(r"\b(?:last|latest|newest|most recent)\b|последн\w*|най-нов\w*|скорошн\w*", re.I)
RECENT_POOL = 10
RERANK = True
RERANK_MARGIN = 2


def _newest_first(conn, order):
    head = order[:RECENT_POOL]
    ts = {r["id"]: r["ts"] for r in conn.execute(f"SELECT id, ts FROM chunk WHERE id IN ({','.join('?' * len(head))})", head)}
    return sorted(head, key=lambda c: ts.get(c, ""), reverse=True) + order[RECENT_POOL:]


def _best_line(conn, cid, terms, sims, allowed, cache=None):
    """Within-session rerank: fusion finds the right session through any of its chunks. Another chunk of that
    session replaces cid only when it holds RERANK_MARGIN more of the query's terms; ties go to the closer meaning.
    A looser rule (any better chunk) moved hits off the right line in the eval set.
    cache: a dict kept for one search (same terms and allowed), so each session's chunks are counted once."""
    doc = conn.execute("SELECT source, doc_id FROM chunk WHERE id=?", (cid,)).fetchone()
    key = (doc["source"], doc["doc_id"])
    kw = None if cache is None else cache.get(key)
    if kw is None:
        stems = [_stem(t) for t in terms]
        kw = {r["id"]: _term_hits(terms, r["text"], stems)
              for r in conn.execute("SELECT id, text FROM chunk WHERE source=? AND doc_id=?", key) if r["id"] in allowed}
        if cache is not None:
            cache[key] = kw
    best = max(kw, key=lambda i: (kw[i], sims.get(i, -1.0), i))
    return best if kw[best] >= kw.get(cid, 0) + RERANK_MARGIN else cid


def close_embedder(e):
    """Close the embed cache an embedder holds open, if any. Safe on None and on fakes."""
    c = getattr(e, "cache", None)
    try:
        if c is not None and hasattr(c, "close"):
            c.close()
        elif c is not None and getattr(c, "conn", None) is not None:
            c.conn.close()
    except Exception:  # noqa: BLE001 - closing never breaks a search
        pass


def _search_embedder(cfg):
    """The configured embedder, set to keep bge-m3 loaded for [history] keep_alive (default 10m) after a search.
    Only history search does this: indexing and other embed callers keep Ollama's own setting."""
    e = cached(cfg)
    inner = getattr(e, "inner", e)
    if hasattr(inner, "query_keep_alive"):
        inner.query_keep_alive = cfg.get("history", {}).get("keep_alive", "10m")
    if hasattr(inner, "digest_ttl"):
        from mozuk.forge.embed import DIGEST_TTL
        inner.digest_ttl = DIGEST_TTL  # queries only: no /api/tags round trip on every search
    return e


def warm(cfg, today=None):
    """Fill the in-process caches (vector matrix, position map, decay set) without touching the model.
    A missing or empty index is fine: the first search builds them as before."""
    if not index_file(cfg["data_dir"]).is_file():
        return
    conn = open_db(cfg["data_dir"])
    try:
        _subset(conn, cfg["data_dir"], set())
        day = today or datetime.date.today()
        _cached(conn, cfg["data_dir"], ("decay", day), lambda c: _decayed(c, day, cfg["data_dir"]))
    finally:
        conn.close()


def warm_all(cfg, today=None):
    """warm() plus the two caches a search builds next: the Cyrillic vocabulary and the quote links."""
    warm(cfg, today)
    if not index_file(cfg["data_dir"]).is_file():
        return
    conn = open_db(cfg["data_dir"])
    try:
        _cached(conn, cfg["data_dir"], "vocab", _vocab)
        _cached(conn, cfg["data_dir"], "quote", _quote_map)
    finally:
        conn.close()


def generation_of(cfg):
    """The index generation, or None without an index (used by the server to notice a sync)."""
    if not index_file(cfg["data_dir"]).is_file():
        return None
    conn = open_db(cfg["data_dir"])
    try:
        return generation(conn)
    finally:
        conn.close()


def search(cfg, query, k=6, source=None, project=None, since=None, until=None, lang=None, emb=None,
           include_old=False, today=None, mode="hybrid", short_boost=True, collapse=True, skip=None):
    """(hits, note). hits: [{id, score, ...chunk fields}] best first. note is '' or says what degraded.
    mode: hybrid (default), keyword or vector. The other two exist for the eval, to compare the two sides."""
    conn = open_db(cfg["data_dir"])
    try:
        f_sql, f_args = _filter_sql(source, project, since, until, lang)
        allowed = {r["id"] for r in conn.execute(f"SELECT c.id FROM chunk c WHERE 1=1{f_sql}", f_args)}
        if not include_old:
            day = today or datetime.date.today()
            allowed -= _cached(conn, cfg["data_dir"], ("decay", day), lambda c: _decayed(c, day, cfg["data_dir"]))
        own = own_docs(conn) if skip is None else set(skip)  # the caller's own session never comes back
        if own:
            allowed -= {r[0] for r in conn.execute(f"SELECT id FROM chunk WHERE doc_id IN ({','.join('?' * len(own))})",
                                                   sorted(own))}
        if not allowed:
            return [], ""
        # keyword side
        kq = latin_bg(conn, cfg["data_dir"], query) if mode != "vector" else query
        recent = bool(_RECENT.search(query))
        if recent and _RECENT.sub(" ", kq).strip():
            kq = _RECENT.sub(" ", kq)  # "last" asks for an order, it is not a word to look for
        fts_ids = _keyword_ids(conn, kq, allowed) if mode != "vector" else []
        dec_ids = _decision_ids(conn, kq, allowed) if mode != "vector" else []
        exp_ids = []  # the model's extra keywords, searched as one more keyword list; the query itself is kept above
        if mode != "vector" and EXPAND:
            extra = history_expand.expand(cfg, query)
            exp_ids = _keyword_ids(conn, extra, allowed) if extra else []
        # vector side; a dead or cold embedder leaves keyword results only (P12)
        vec_ids, note, sim_of = [], "", {}
        try:
            if mode == "keyword":
                raise ConnectionError("keyword mode")  # skip the model; the note is dropped below
            e = emb or _search_embedder(cfg)
            try:
                qv = e.embed_query(query)
            finally:
                if emb is None:
                    close_embedder(e)
            bad = embed_conflict(conn, model_of(e), len(qv))
            if bad:
                raise EmbedMismatch(bad)
            ids, keep, full = _subset(conn, cfg["data_dir"], allowed)
            if ids:
                sims = (full @ (np.asarray(qv, dtype=np.float32) / (np.linalg.norm(qv) + 1e-12)))[keep]
                order = sorted(range(len(ids)), key=lambda i: (-sims[i], ids[i]))[:TOP]
                vec_ids = [ids[i] for i in order]
                sim_of = {cid: float(x) for cid, x in zip(ids, sims)}
        except EmbedMismatch as ex:
            note = f"{ex}. Keyword results only."
        except (EmbedError, OSError, ConnectionError, RuntimeError) as ex:
            note = "" if mode == "keyword" else f"embedder unavailable ({type(ex).__name__}): keyword results only"
        scores = {}
        w_kw = KW_WEIGHT * (KW_WEIGHT_SHORT if short_boost and fts_ids and vec_ids and len(_keyword_terms(conn, kq)) <= SHORT_TERMS else 1.0)
        if _CYR.search(kq):  # a Bulgarian question (typed in Cyrillic or rewritten from Latin letters)
            w_kw *= KW_WEIGHT_BG
        for rank, cid in enumerate(fts_ids, 1):
            scores[cid] = scores.get(cid, 0.0) + rrf(rank, None, w_fts=w_kw)
        for rank, cid in enumerate(dec_ids, 1):  # judged decisions: a third ranked list
            scores[cid] = scores.get(cid, 0.0) + rrf(rank, None, w_fts=DEC_WEIGHT)
        for rank, cid in enumerate(exp_ids, 1):  # expansion keywords: weighted less than the words the user typed
            scores[cid] = scores.get(cid, 0.0) + rrf(rank, None, w_fts=EXPAND_WEIGHT)
        for rank, cid in enumerate(vec_ids, 1):
            scores[cid] = scores.get(cid, 0.0) + rrf(None, rank)
        if collapse:
            scores = _collapse(scores, _cached(conn, cfg["data_dir"], "quote", _quote_map), allowed)
        order = sorted(scores, key=lambda c: (-scores[c], c))
        if recent:
            order = _newest_first(conn, order)
        terms = _keyword_terms(conn, kq) if RERANK and mode != "vector" else []
        hits, seen, counted = [], set(), {}
        for cid in order:
            best = _best_line(conn, cid, terms, sim_of, allowed, counted) if terms else cid
            if best in seen:
                continue
            seen.add(best)
            r = conn.execute("SELECT * FROM chunk WHERE id=?", (best,)).fetchone()
            hit = {**dict(r), "score": round(scores[cid], 6)}
            if sim_of:  # evidence for "no clear record": the cosine of this chunk and how many query words it holds
                hit["sim"] = round(sim_of.get(best, 0.0), 4)
            if terms:
                hit["cover"] = round(_term_hits(terms, r["text"]) / len(terms), 3)
            hits.append(hit)
            if len(hits) >= k:
                break
        # a note is model-written: it never ranks above a chat chunk or a decision (specs/note-index.md N5b)
        hits = [h for h in hits if h["role"] != "note"] + [h for h in hits if h["role"] == "note"]
        return hits, note
    finally:
        conn.close()


HIT_TOKENS, GET_TOKENS, MAX_HITS = 1500, 3000, 6


def _tokens(s):
    return (len(s) + 3) // 4  # shortcut: 4 chars per token, close enough for a budget; swap in a tokenizer if it drifts


_PATH = re.compile(r"(?:[A-Za-z]:)?[\w.~-]*(?:[\\/][\w.@-]+)+\.[A-Za-z][A-Za-z0-9]{0,5}\b")
SNIPPET = 300  # chars of a hit in the answer; the whole chunk is one mozuk_get(id) away
MAX_FILES = 3


def files_in(text, n=MAX_FILES):
    """Up to n distinct file paths the text mentions, each cut to its last 48 chars."""
    seen = []
    for m in _PATH.finditer(text):
        f = m.group(0)[-48:]
        if f not in seen:
            seen.append(f)
        if len(seen) == n:
            break
    return seen


def format_hits(hits, note="", budget=HIT_TOKENS):
    """At most MAX_HITS hits and `budget` tokens, compact: date, project, source, id, file paths the hit mentions,
    then a snippet of at most SNIPPET chars. Full text: mozuk_get(id)."""
    out, used = [], 0
    for h in hits[:MAX_HITS]:
        files = files_in(h["text"])
        head = f"{h['ts'][:10]} {h['project']} {h['source']} id={h['id']}" + (f" files={','.join(files)}" if files else "")
        room = max(0, budget - used - _tokens(head) - 5) * 4
        excerpt = " ".join(h["text"].split())[:min(SNIPPET, room)]
        block = f"{head}\n  {excerpt}"
        if used + _tokens(block) > budget:
            break
        out.append(block)
        used += _tokens(block)
    if note:
        out.append(note)
    return "\n".join(out) if out else "no hits"


_ZST_PTR = re.compile(r"^(\s+)\S+\.zst:\d+ ")


def fit(text, k):
    """Cap an answer at 500 bytes per wanted hit plus 48 (2,048 B for k=4, under 4,096 B for any k up to 6): context-mode
    replaces any tool result over 4,096 B with a search stub, so the model would never see it. A hit (or session) is a
    head line plus indented lines. Over the cap, the archive pointer in front of an id goes, every head stays, and each
    hit keeps as many of its indented lines (cut to SNIPPET chars) as its share of the cap allows."""
    cap = 500 * max(1, min(k, MAX_HITS)) + 48
    if len(text.encode()) <= cap:
        return text
    blocks, cur = [], []
    for line in text.splitlines():
        if cur and not line.startswith(" "):
            blocks.append(cur)
            cur = []
        cur.append(_ZST_PTR.sub(r"\1", line)[:SNIPPET + 100])
    blocks.append(cur)
    share = cap // len(blocks)
    out = []
    for b in blocks:
        size = len(b[0].encode()) + 1
        keep = {0}
        for i in sorted(range(1, len(b)), key=lambda i: "id=" not in b[i]):  # lines with an id first: mozuk_get needs it
            room = share - size - 1
            if room < (60 if "id=" in b[i] else SNIPPET // 2) or (len(keep) > 2 and "id=" in b[i]):
                continue
            b[i] = b[i][:min(SNIPPET, room)]
            size += len(b[i].encode()) + 1
            keep.add(i)
        out.extend(b[i] for i in sorted(keep))
    text = "\n".join(out)
    return text if len(text.encode()) <= cap else text.encode()[:cap - 40].decode("utf-8", "ignore").rsplit("\n", 1)[0] + "\n[cut to stay small; mozuk_get(id) reads one in full]"


PAGE_BYTES = 3600  # one mozuk_get page; with the header and the past-data frame it stays under 4,000 B


def _pieces(block, size=PAGE_BYTES):
    """A message cut into parts of at most `size` UTF-8 bytes, at fixed offsets so a page is the same on every call."""
    b = block.encode()
    out, at = [], 0
    while at < len(b):
        end = min(len(b), at + size)
        while end < len(b) and (b[end] & 0xC0) == 0x80:  # never inside a character
            end -= 1
        out.append(b[at:end].decode())
        at = end
    return out or [""]


def get_chunk(cfg, cid, expand=2, budget=GET_TOKENS, page=1):
    """One chunk and up to `expand` neighbours each side in the same document, by position, within `budget`, in pages
    of at most PAGE_BYTES: context-mode replaces any tool result over 4,096 B. Pages break between messages; only a
    message bigger than a page is cut inside. The header says "page N of M"."""
    conn = open_db(cfg["data_dir"])
    try:
        row = conn.execute("SELECT * FROM chunk WHERE id=?", (cid,)).fetchone()
        if not row:
            return f"no chunk with id {cid}"
        order = "ts, line, part" if row["source"] == "commit" else "line, part"  # a commit's line is a hash, not a position
        docs = conn.execute("SELECT id, role, ts, text, line, part, archive_path FROM chunk WHERE doc_id=? AND source=? "
                            f"ORDER BY {order}", (row["doc_id"], row["source"])).fetchall()
    finally:
        conn.close()
    i = next(n for n, r in enumerate(docs) if r["id"] == cid)
    lo, hi = max(0, i - expand), min(len(docs), i + expand + 1)
    blocks, used = [], 0
    for r in docs[lo:hi]:
        mark = ">>" if r["id"] == cid else "  "
        block = f"{mark} {r['role']} {r['ts'][:10]} {r['archive_path']}:{r['line']}\n{r['text']}"
        if used + _tokens(block) > budget:
            block = block[:max(0, (budget - used) * 4)]
        blocks.append(block)
        used += _tokens(block)
        if used >= budget:
            break
    pages, cur = [], ""
    for block in blocks:
        for piece in _pieces(block):
            joined = f"{cur}\n\n{piece}" if cur else piece
            if cur and len(joined.encode()) > PAGE_BYTES:
                pages.append(cur)
                joined = piece
            cur = joined
    pages.append(cur)
    n = len(pages)
    if not 1 <= page <= n:
        return f"no page {page}: chunk {cid} has {n} page(s)"
    more = f"; next: mozuk_get(id=\"{cid}\", page={page + 1})" if page < n else ""
    return f"page {page} of {n}{more}\n{pages[page - 1]}"


def run_cli(cfg, args):
    import time
    from mozuk import ram
    t = time.time()
    if args.history_cmd == "bench":
        bench(cfg)
        return 0
    if args.history_cmd == "index":
        if getattr(args, "rebuild_vectors", False):
            rebuild_vectors(cfg)
        r = sync(cfg, min_free=None if getattr(args, "ignore_ram", False) else ram.INDEX_FLOOR)
        print(f"chunks={r['chunks']} added={r['added']} removed={r['removed']} embedded={r['embedded']} "
              f"keyword_only={r['needs_embedding']} seconds={time.time() - t:.0f}")
        if r["needs_embedding"]:
            print(f"keyword_only means searchable by keyword, not yet by meaning ({r['reason'] or 'not embedded yet'}).")
        return 0
    hits, note = search(cfg, args.query, k=args.k)
    for h in hits:
        head = f"[{h['score']}] {h['source']} {h['ts'][:10]} {h['project']} {h['archive_path']}:{h['line']}"
        print(head + "\n  " + h["text"][:300].replace("\n", " "))
    if note:
        print(note)
    return 0


def bench(cfg, n=50, seed=0):
    """P11: wall time of n real searches, warm model. Queries are the first 8 words of random indexed chunks,
    so they use real vocabulary. Prints and returns numbers only."""
    import random
    import time
    conn = open_db(cfg["data_dir"])
    try:
        texts = [r["text"] for r in conn.execute("SELECT text FROM chunk WHERE length(text) > 40")]
    finally:
        conn.close()
    rnd = random.Random(seed)
    queries = [" ".join(t.split()[:8]) for t in rnd.sample(texts, min(n, len(texts)))]
    emb = cached(cfg)
    search(cfg, queries[0], emb=emb)  # warm up: loads the model and the matrix
    times = []
    for q in queries:
        t = time.perf_counter()
        search(cfg, q, emb=emb)
        times.append((time.perf_counter() - t) * 1000)
    times.sort()
    out = {"n": len(times), "p50_ms": round(times[len(times) // 2]), "p95_ms": round(times[int(len(times) * 0.95) - 1]),
           "max_ms": round(times[-1])}
    print(" ".join(f"{k}={v}" for k, v in out.items()))
    return out


# ---- T5: decision questions (newest first, dated, contradictions flagged)

_DECISION_Q = re.compile(
    r"^\s*(?:what|why|when|where|how)?\s*(?:did|do|have|had|are|were)\s+(?:we|i|you)\s+"
    r"(?:decide|decided|agree|agreed|choose|chose|pick|picked|settle|settled|say|said|end up|go with)?\s*"
    r"(?:on|about|with|for|to)?\s*|^\s*(?:какво|защо|кога)?\s*(?:решихме|избрахме|казахме)\s*(?:за|ли)?\s*", re.I)
_DECISION_HINT = re.compile(r"\b(?:decide|decided|decision|agree|agreed|approve|approved|chose|choose|go with|turn(?:ed)? (?:on|off)|"
                            r"install|installed|did we|have we|why did we)\b|"
                            r"^\s*(?:is|are)\b.*\b(?:on|off|installed|enabled|disabled)\W*$|решихме|избрахме|решение", re.I)
_OFF = re.compile(r"\bturn(?:ed|ing|s)? (?:\w+ ){0,4}off\b|\bswitch(?:ed)? (?:\w+ ){0,3}off\b|\bdisabl\w*|\buninstall\w*|"
                  r"\bremov\w*|\brevert\w*|\broll(?:ed)? back\b|\bdrop(?:ped)?\b|\bno longer\b|\bpark(?:ed)?\b|\breject\w*|"
                  r"\bstays? off\b|изключ\w*|махн\w*|спр\w*", re.I)
_ON = re.compile(r"\bturn(?:ed|ing|s)? (?:\w+ ){0,4}on\b|\bswitch(?:ed)? (?:\w+ ){0,3}on\b|\benabl\w*|\binstall(?:ed|ing|s)?\b|"
                 r"\bapprov\w*|\bactivat\w*|\bstays? on\b|включ\w*|инсталир\w*", re.I)
_STOP = {"the", "a", "an", "we", "did", "do", "about", "on", "and", "or", "to", "of", "it", "is", "was", "that", "this",
         "approve", "approved", "install", "installed", "decide", "decided", "за", "ли", "на"}


def is_decision_question(query):
    return bool(_DECISION_HINT.search(query))


def topic_terms(query):
    """The words that name the topic: the question frame ("what did we decide about") and filler removed."""
    rest = _DECISION_Q.sub("", query, count=1)
    return [w for w in dict.fromkeys(re.findall(r"\w+", rest.lower())) if len(w) > 1 and w not in _STOP]


def stance(text, terms):
    """'off', 'on' or '' from the last sentence that names the topic and is not a question."""
    found = ""
    for s in re.split(r"(?<=[.!])\s+|\n+", text):
        low = s.lower()
        if "?" in s or not terms or sum(_names(low, t) for t in terms) < (len(terms) + 1) // 2:
            continue
        marks = [(m.start(), "off") for m in _OFF.finditer(s)] + [(m.start(), "on") for m in _ON.finditer(s)]
        if marks:
            found = max(marks)[1]
    return found


def _names(text, key):
    """True when text holds key; a multi-word key matches with any spacing or punctuation between its words."""
    if " " not in key:
        return key in text.lower()
    return re.search(r"(?<!\w)" + r"\W+".join(re.escape(w) for w in key.split()) + r"(?!\w)", text, re.I) is not None


def _all_naming(cfg, terms, project=None, cap=300, phrase=False):
    """{id: chunk} of the newest `cap` chunks holding every topic word (FTS AND), so a late reversal is never cut."""
    conn = open_db(cfg["data_dir"])
    try:
        sql = ("SELECT c.* FROM chunk_fts JOIN chunk c ON c.rowid=chunk_fts.rowid WHERE chunk_fts MATCH ?"
               + (" AND c.project LIKE ?" if project else "") + " ORDER BY c.ts DESC, c.line DESC LIMIT ?")
        match = f'"{" ".join(terms)}"' if phrase else " AND ".join(f'"{t}"' for t in terms)
        args = [match] + ([f"%{project}%"] if project else []) + [cap]
        return {r["id"]: {**dict(r), "score": 0.0} for r in conn.execute(sql, args)}
    finally:
        conn.close()


def _fold_quotes(cfg, pool, own=()):
    """A chunk that repeats an older one stands behind the original: the copy leaves the pool and the original takes
    its place with the better score. search() folds its own results; _all_naming does not. An original from the
    caller's own session (own) is never brought in, so its copy stays."""
    conn = open_db(cfg["data_dir"])
    try:
        links = _cached(conn, cfg["data_dir"], "quote", _quote_map)
        for i in [i for i in pool if i in links]:
            root = links[i]
            if root in pool:
                pool[root]["score"] = max(pool[root]["score"], pool.pop(i)["score"])
            elif (r := conn.execute("SELECT * FROM chunk WHERE id=?", (root,)).fetchone()) and r["doc_id"] not in own:
                pool[root] = {**dict(r), "score": pool.pop(i)["score"]}
    finally:
        conn.close()


def _judged(cfg):
    """({(doc_id, line)} judged real, {(doc_id, line)} judged not real) from the decision table; empty before a sync."""
    conn = open_db(cfg["data_dir"])
    try:
        rows = conn.execute("SELECT doc_id, line, real FROM decision WHERE real IN ('y','n')").fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        conn.close()
    return ({(r[0], r[1]) for r in rows if r[2] == "y"}, {(r[0], r[1]) for r in rows if r[2] == "n"})


def _states(h, keys, judged):
    """True when the chunk itself states a stance: a decision Doan judged real, or a stance phrase in a message that
    is not a table or pasted material. Plain mentions, quotes and recall or eval tables are not statements."""
    at = (h["doc_id"], h["line"])
    if at in judged[0]:
        return True
    t = h["text"]
    if at in judged[1] or sum(ln.lstrip().startswith("|") for ln in t.splitlines()) >= 2:
        return False
    if h["role"] == "user" and "<pasted_content" in t:
        return False
    return bool(stance(t, keys))


def decision_hits(cfg, query, k=6, project=None, mode="hybrid", emb=None, skip=None):
    """(hits, note, flag). Hits must name the topic; old replies are included, because an old decision is exactly
    what a later one may overturn. Order: 1) decisions Doan judged real, newest first; 2) other chunks that state a
    stance, newest first; 3) plain mentions, quotes and tables in search order, so they never outrank a statement.
    The caller's own session is skipped (see own_docs). flag says when a newer stance contradicts an older one."""
    if skip is None:
        conn = open_db(cfg["data_dir"])
        try:
            skip = own_docs(conn)
        finally:
            conn.close()
    own = set(skip)
    terms = topic_terms(query) or re.findall(r"\w+", query.lower())
    pool, note = search(cfg, " ".join(terms), k=40, project=project, include_old=True, mode=mode, emb=emb,
                        short_boost=False, skip=own)  # the pool is re-sorted below; the boost only reshuffles it
    pool = {h["id"]: h for h in pool}
    # a 2 or 3 word topic is matched as a phrase ("admin share") when the phrase exists: its words alone are common
    keys, phrased = terms, {}
    if 2 <= len(terms) <= 3 and mode != "vector":
        phrased = {i: h for i, h in _all_naming(cfg, terms, project, phrase=True).items() if h["doc_id"] not in own}
        if phrased:
            keys = [" ".join(terms)]
    if mode != "vector" and terms:
        found = phrased if keys != terms else _all_naming(cfg, terms, project)
        # every chunk naming the topic that states something (a stance or a decision phrase), however it ranks
        pool.update({i: h for i, h in found.items() if h["doc_id"] not in own
                     and (i in pool or stance(h["text"], keys) or _has_decision(h["text"]))})
    _fold_quotes(cfg, pool, own)
    need = max(1, len(keys) - len(keys) // 3)  # 2 words need both, 3 need 2, 4 need 3; a phrase needs itself
    named = [h for h in pool.values() if sum(_names(h["text"], t) for t in keys) >= need]
    cand, judged = named or list(pool.values()), _judged(cfg)
    tier = {h["id"]: 0 if h["role"] != "note" and (h["doc_id"], h["line"]) in judged[0]
            else 1 if _states(h, keys, judged) else 2 for h in cand}
    anchors = [h for h in cand if tier[h["id"]] < 2 and h["source"] != "commit"]
    cand = [h for h in cand if h["source"] != "commit" or _commit_linked(h, anchors)]
    newest = lambda h: (h["ts"], h["line"], h["id"])  # noqa: E731
    hits = (sorted((h for h in cand if tier[h["id"]] == 0), key=newest, reverse=True)
            + sorted((h for h in cand if tier[h["id"]] == 1), key=newest, reverse=True)
            + sorted((h for h in cand if tier[h["id"]] == 2), key=lambda h: (-h["score"], h["id"])))[:k]
    terms = keys
    origin = _origin(cand, tier, terms, newest)
    if origin and origin["id"] not in {h["id"] for h in hits}:
        hits = (hits[:k - 1] if len(hits) >= k else hits) + [origin]  # the original decision is never cut
    for h in hits:
        h["tier"] = tier[h["id"]]  # 0 judged real, 1 states a stance, 2 plain mention
        h["stance"] = stance(h["text"], terms) if tier[h["id"]] < 2 else ""
    flag = ""
    dated = sorted((h for h in hits if h["stance"] and h["role"] != "note"), key=newest, reverse=True)  # by date
    if dated and any(h["stance"] != dated[0]["stance"] for h in dated[1:]):
        old = next(h for h in dated[1:] if h["stance"] != dated[0]["stance"])
        flag = (f"CONTRADICTION: newest says {dated[0]['stance'].upper()} ({dated[0]['ts'][:10]}, id={dated[0]['id']}), "
                f"older says {old['stance'].upper()} ({old['ts'][:10]}, id={old['id']}). Newer; check it covers the same scope.")
    conflict = note_conflict(hits, newest)
    flag = "\n".join(x for x in (flag, conflict) if x)
    return hits, note, flag


def note_conflict(hits, newest):
    """N5b: a note and a chat line or decision disagree. Both are named with dates and ids, no winner is picked; only a
    decision the user confirmed (tier 0) is said to come first."""
    notes = [h for h in hits if h["role"] == "note" and h["stance"]]
    other = [h for h in hits if h["role"] != "note" and h["stance"]]
    pair = next(((n, o) for n in sorted(notes, key=newest, reverse=True) for o in sorted(other, key=newest, reverse=True)
                 if n["stance"] != o["stance"]), None)
    if not pair:
        return ""
    n, o = pair
    kind = "decision" if o.get("tier") == 0 else "chat"
    line = (f"NOTE CONFLICT: note ({n['ts'][:10]}, id={n['id']}) says {n['stance'].upper()}, {kind} ({o['ts'][:10]}, "
            f"id={o['id']}) says {o['stance'].upper()}. Not resolved: check both.")
    confirmed = next((h for h in hits if h.get("tier") == 0), None)
    if confirmed:
        line += f" A decision you confirmed ({confirmed['ts'][:10]}, id={confirmed['id']}) is listed first."
    return line


def _commit_linked(c, anchors):
    """A commit pointer belongs to a decision only through its session (same doc) or the same day and repo as a
    statement: a commit that merely names the topic words is not evidence for it."""
    repo = c["project"].lower()
    return any(a["doc_id"] == c["doc_id"] or (a["ts"][:10] == c["ts"][:10]
               and re.split(r"[\\/]", a["project"].lower().rstrip("\\/"))[-1] == repo) for a in anchors)


def _origin(cand, tier, terms, newest):
    """The statement that made the current decision: the earliest one with the newest stance after the last
    statement of the opposite stance. It gets "decided"; later restatements get "reconfirmed" and are listed on it,
    so a restatement's date is never shown as the decision date. None when no statement has a stance."""
    dated = sorted(((h, stance(h["text"], terms)) for h in cand if tier[h["id"]] < 2), key=lambda x: newest(x[0]))
    dated = [(h, s) for h, s in dated if s]
    if not dated:
        return None
    now = dated[-1][1]
    start = max((i + 1 for i, (_, s) in enumerate(dated) if s != now), default=0)
    run = [h for h, _ in dated[start:]]
    for h in cand:
        h.pop("dstate", None)
    run[0]["dstate"], run[0]["reconfirmed"] = "decided", [h["ts"][:10] for h in run[1:]]
    for h in run[1:]:
        h["dstate"] = "reconfirmed"
    return run[0]


def around(text, terms, limit=400):
    """`limit` characters around the first topic term, else the start."""
    low = text.lower()
    spots = [low.find(t) for t in terms if t in low]
    start = max(0, min(spots) - limit // 3) if spots else 0
    return ("..." if start else "") + " ".join(text[start:start + limit].split())


def format_decisions(hits, note, flag, query, budget=HIT_TOKENS):
    terms = topic_terms(query)
    out = [flag] if flag else []
    first = next((h for h in hits if h.get("dstate") == "decided"), None)
    if first:
        again = sorted(set(first["reconfirmed"]))
        out.append(f"DECISION: {first['stance'].upper()}, decided {first['ts'][:10]} (id={first['id']})"
                   + (f", reconfirmed {', '.join(again)}" if again else "")
                   + ". The decision date is the first statement; later ones only restate it."
                   + ("" if first.get("tier", 1) == 0 else " unconfirmed: no y from the user on this one."))
    out.append("decision search: newest first, old replies included")
    used = sum(_tokens(x) for x in out)
    for h in hits[:MAX_HITS]:
        tag = f"{h['stance'] or '-'}{' ' + h['dstate'] if h.get('dstate') else ''}"
        head = (f"{h['ts'][:10]} [{tag}] {h['source']} {h['project']} {h['archive_path']}:{h['line']} "
                f"{h['role']} id={h['id']}{'' if h.get('tier', 1) == 0 else ' unconfirmed'}")
        block = f"{head}\n  {around(h['text'], terms, max(80, min(400, (budget - used) * 4 - len(head) - 8)))}"
        if used + _tokens(block) > budget:
            break
        out.append(block)
        used += _tokens(block)
    if note:
        out.append(note)
    return "\n".join(out) if len(out) > (2 if flag else 1) + bool(first) else "no hits"


# The narrow form: the asker wants a decision or an on/off state, so the answer keeps the newest-stance format.
# Any other "what/why did we ..." is a recall question that happens to start the same way.
_STANCE_Q = re.compile(r"\b(?:decide|decided|decision|approve|approved|pick|picked|chose|choose|go with|"
                       r"turn(?:ed|ing)? (?:\w+ ){0,4}(?:on|off))\b|решихме|избрахме|решение", re.I)


def is_stance_question(query):
    return bool(_STANCE_Q.search(query))


def merged_hits(cfg, query, k=6, mode="hybrid", emb=None, **filters):
    """A decision-shaped question runs decision_hits AND search(). Hits that state a decision (judged real, or a
    stance phrase) come first, newest first as decision_hits orders them; the rest of the list is search() in its own
    order, without repeats. A plain mention in decision_hits is not a decision, so it is left to search()."""
    dh, _, _ = decision_hits(cfg, query, k=k, project=filters.get("project"), mode=mode, emb=emb)
    first = [h for h in dh if h.get("tier", 2) < 2]
    seen = {h["id"] for h in first}
    plain = [h for h in dh if h["id"] not in seen]  # a search over the topic words alone, question frame removed
    full = [h for h in search(cfg, query, k=k + len(first), mode=mode, emb=emb, **filters)[0] if h["id"] not in seen]
    pool, score = {h["id"]: h for h in plain + full}, {}
    for rank, h in enumerate(plain, 1):  # the two searches see the question differently: neither alone is enough
        score[h["id"]] = score.get(h["id"], 0.0) + rrf(rank, None)
    for rank, h in enumerate(full, 1):
        score[h["id"]] = score.get(h["id"], 0.0) + rrf(None, rank)
    return (first + [pool[i] for i in sorted(score, key=lambda i: (-score[i], i))])[:k]


# Honest not-found (alpha A4): when the best evidence is weak, say "no clear record" and mark the closest hits weak.
# Three signals, measured on the dev set plus 15 unanswerable questions (eval/results/2026-12-08-honest-not-found.md).
# (1) The question names a thing (a product or identifier) the history never mentions: always on, labels 0 of 100 dev
# questions. (2) The reranker's best score is under NO_RECORD_RERANK: on only when the optional reranker runs, labels
# 2 of 72 correct answers weak. (3) The best cosine among the first three hits is under NO_RECORD_SIM: OFF by default,
# because at 0.55 it labels 7 correct answers weak to flag 4 misses. `[history] no_record = false` turns all off;
# `no_record_sim` and `no_record_rerank` move the floors.
NO_RECORD_SIM = 0.0
NO_RECORD_RERANK = -5.0
_NAME = re.compile(r"\b[A-Za-z][A-Za-z0-9_]{4,}\b")
NO_RECORD_HEAD = ("no clear record: the history has nothing that clearly answers this ({why}). The closest matches "
                  "are marked [weak]; do not present them as the answer.")


def evidence(hits):
    """Best cosine among the first three hits, or None when there is no vector evidence (embedder down, keyword mode)."""
    sims = [h["sim"] for h in hits[:3] if h.get("sim") is not None]
    return max(sims) if sims else None


def unknown_names(conn, query):
    """Names in the question (a Latin-script word of 5+ letters with an inner capital, a digit or an underscore, or a
    capitalised word that is not the first) that no chunk in the index contains."""
    first = query.split()[0] if query.split() else ""
    out = []
    for w in _NAME.findall(query):
        if w == first or not (re.search(r"[a-z][A-Z]|[0-9_]", w) or w[0].isupper()):
            continue
        if conn.execute("SELECT COUNT(*) FROM chunk_fts WHERE chunk_fts MATCH ?", (f'"{w.lower()}"',)).fetchone()[0] == 0:
            out.append(w)
    return out


def no_record_why(cfg, query, ev, rerank_top=None):
    """"" when the evidence is enough; else the short reason. ev: evidence() of the candidate hits; rerank_top: the
    reranker's best score when it ran."""
    h = cfg.get("history", {})
    if not h.get("no_record", True):
        return ""
    conn = open_db(cfg["data_dir"])
    try:
        names = unknown_names(conn, query)
    finally:
        conn.close()
    if names:
        return f"never mentioned: {', '.join(names[:3])}"
    rfloor = float(h.get("no_record_rerank", NO_RECORD_RERANK))
    if rerank_top is not None and rerank_top < rfloor:
        return f"best rerank score {rerank_top:.1f} is under {rfloor:.1f}"
    floor = float(h.get("no_record_sim", NO_RECORD_SIM))
    if floor > 0 and ev is not None and ev < floor:
        return f"best match {ev:.2f} is under {floor:.2f}"
    return ""


def weak_text(text, why):
    """The no-clear-record answer: the header, then the closest matches with every line marked [weak]."""
    body = chr(10).join(f"[weak] {line}" for line in text.splitlines() if line.strip())
    return NO_RECORD_HEAD.format(why=why) + (chr(10) + body if body else "")


def lookup(cfg, query, k=6, mode="hybrid", emb=None, **filters):
    """What mozuk_history and the eval use. A stance question ("decided", "turn off") is answered by decision_hits;
    any other decision-shaped question is merged (merged_hits); the rest is search."""
    if is_stance_question(query):
        return decision_hits(cfg, query, k=k, project=filters.get("project"), mode=mode, emb=emb)[0]
    if is_decision_question(query):
        return merged_hits(cfg, query, k=k, mode=mode, emb=emb, **filters)
    return search(cfg, query, k=k, mode=mode, emb=emb, **filters)[0]
