# SPDX-License-Identifier: AGPL-3.0-or-later
"""Session-grouped search results.

search() ranks chunks, so five hits can be five pieces of the same long session, or one piece each of five sessions
with no way to tell which one holds the answer. grouped() returns the top SESSIONS sessions as one block each: the
session's summary (when [history] summary is on), then its best PER chunks. Within a session the chunks that hold the
most query terms win, as in history_index._best_line.
"""
from mozuk import history_index as hx
from mozuk import history_rerank
from mozuk import history_summary

SESSIONS, PER, MIN_PER = 3, 3, 2
CANDIDATES = 20  # chunks asked of lookup(): enough to find three different sessions
EXCERPT = 380


def _best_in_session(conn, source, doc_id, terms, have, n):
    """Up to n more chunks of the session, most query terms first, newest message order breaking ties."""
    rows = conn.execute("SELECT * FROM chunk WHERE source=? AND doc_id=? AND role != 'summary' ORDER BY line, part",
                        (source, doc_id)).fetchall()
    scored = sorted(((hx._term_hits(terms, r["text"]), r) for r in rows if r["id"] not in have),
                    key=lambda x: (-x[0], x[1]["line"]))
    return [dict(r) for sc, r in scored[:n] if sc > 0]


def grouped(cfg, query, sessions=SESSIONS, per=PER, mode="hybrid", emb=None, keep=None, ensure_summaries=None, runner=None, **filters):
    """([block, ...], stats). block = {source, doc_id, project, ts, archive_path, summary, chunks: [hit, ...]}.
    keep: optional predicate on a hit (the eval drops leaked chunks and skipped documents with it).
    stats: {"made", "secs", "tokens"} for the summaries made during this call. Summaries are made at query time only
    with ensure_summaries=True or [history] summary_on_demand = true; otherwise existing ones are shown."""
    k = max(CANDIDATES, history_rerank.settings(cfg)["pool"]) if history_rerank.on(cfg) else CANDIDATES
    hits = hx.lookup(cfg, query, k=k, mode=mode, emb=emb, **filters)
    if keep:
        hits = [h for h in hits if keep(h)]
    evidence = hx.evidence(hits)  # before the reranker reorders them: it measures the fused candidates
    hits = history_rerank.rerank(cfg, query, hits)  # session order and the chunks inside each session; off: unchanged
    rerank_top = max((h["rerank"] for h in hits if "rerank" in h), default=None)  # the reranker's best score, if it ran
    order, by_doc = [], {}
    for h in hits:
        k = (h["source"], h["doc_id"])
        if k not in by_doc:
            order.append(k)
        by_doc.setdefault(k, []).append(h)
    order = order[:sessions]
    stats = {"made": 0, "secs": 0.0, "tokens": 0, "evidence": evidence, "rerank_top": rerank_top}
    if not order:
        return [], stats
    conn = hx.open_db(cfg["data_dir"])
    try:
        if ensure_summaries or (ensure_summaries is None and history_summary.settings(cfg)["on_demand"]):
            stats = {**history_summary.ensure(cfg, conn, emb or hx._search_embedder(cfg), order, runner=runner), "evidence": evidence,
                 "rerank_top": rerank_top}
        terms = hx._keyword_terms(conn, query)
        blocks = []
        for source, doc_id in order:
            mine = [h for h in by_doc[(source, doc_id)] if h["role"] != "summary"][:per]
            if len(mine) < MIN_PER:
                mine += _best_in_session(conn, source, doc_id, terms, {h["id"] for h in mine}, MIN_PER - len(mine))
            first = by_doc[(source, doc_id)][0]
            blocks.append({"source": source, "doc_id": doc_id, "project": first["project"], "ts": first["ts"],
                           "archive_path": first["archive_path"], "summary": history_summary.get(conn, source, doc_id),
                           "chunks": mine, "terms": terms})
    finally:
        conn.close()
    return blocks, stats


MIN_EXCERPT = 80  # characters: a shorter excerpt says nothing, so it is dropped instead


def _parts(b):
    """[head, summary or None, [(pointer, excerpt), ...]] of one block."""
    head = f"{b['ts'][:10]} {b['source']} {b['project']} session={b['doc_id'][:8]}"
    ex = [(f"  {h['archive_path']}:{h['line']} id={h['id']}  ", " ".join(hx.around(h["text"], b["terms"], EXCERPT).split()))
          for h in b["chunks"]]
    return [head, f"  summary: {b['summary']}" if b["summary"] else None, ex]


def _render(parts):
    return "\n\n".join("\n".join([p[0]] + ([p[1]] if p[1] else []) + [a + e for a, e in p[2]]) for p in parts)


def format_block(b):
    return _render([_parts(b)])


def budget_of(cfg):
    """[history] budget: the most tokens a mozuk_history answer may use (default HIT_TOKENS, 1,500)."""
    return int(cfg.get("history", {}).get("budget", hx.HIT_TOKENS))


def format_groups(blocks, note="", budget=hx.HIT_TOKENS):
    """One block per session within `budget` tokens. Over budget, excerpts are cut last-first: the last session's last
    excerpt is shortened, then dropped, then the one before it; summaries go next, last-first. Session heads are never
    cut, so every session found stays visible."""
    parts = [_parts(b) for b in blocks]
    tail = [note] if note else []

    def size():
        return hx._tokens(_render(parts) + ("\n" + note if note else ""))
    while parts and size() > budget:
        ex = next((p for p in reversed(parts) if p[2]), None)
        if ex is not None:
            ptr, text = ex[2][-1]
            keep = len(text) - (size() - budget) * 4 - 3
            if keep >= MIN_EXCERPT:
                ex[2][-1] = (ptr, text[:keep].rstrip() + "...")
            else:
                ex[2].pop()
            continue
        summ = next((p for p in reversed(parts) if p[1]), None)
        if summ is None:
            break  # heads only: nothing left to trim
        summ[1] = None
    out = _render(parts)
    return "\n".join([out, *tail]) if out else ("\n".join(tail) if tail else "no hits")


def score_groups(cfg, questions, mode="hybrid", emb=None, queued=(), skip_docs=(), summaries=None, runner=None):
    """The shape history_eval.score returns, for grouped output: the rank of a question is the position (1 to
    SESSIONS) of the first session block that is a gold document, and tops holds each block as the user sees it.
    Leaked chunks and skipped documents are dropped before grouping, as in history_eval.score."""
    from mozuk import history_eval as ev
    queued = [x for x in (ev._norm(q) for q in [*queued, *(q["q"] for q in questions)]) if len(x.split()) >= ev.MIN_LEAK_WORDS]
    rows, tops, found, total = [], [], 0, 0
    made = {"made": 0, "secs": 0.0, "tokens": 0}
    for q in questions:
        skip = set(skip_docs) | set(q.get("skip", ()))
        blocks, st = grouped(cfg, q["q"], mode=mode, emb=emb, ensure_summaries=summaries, runner=runner,
                             keep=lambda h, skip=skip: h["doc_id"] not in skip and not ev.leaked(h["text"], queued))
        for k in made:
            made[k] += st[k]
        gold = {g["doc_id"] for g in q["gold"]}
        rank = next((i for i, b in enumerate(blocks, 1) if b["doc_id"] in gold), 0)
        rows.append((q["id"], q.get("tags", []), rank, rank))
        tops.append([format_block(b) for b in blocks])
        found += len(gold & {b["doc_id"] for b in blocks})
        total += len(gold)
    n = len(rows) or 1
    return {"rows": rows, "hit": sum(r[2] > 0 for r in rows), "loc": sum(r[3] > 0 for r in rows),
            "mrr": round(sum(1 / r[2] for r in rows if r[2]) / n, 3), "recall": round(found / (total or 1), 3),
            "tops": tops, "summaries": made}
