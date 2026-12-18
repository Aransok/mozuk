# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phase 3 P10: eval of history search on a question set kept outside git (<data_dir>/eval/history_questions.json).

Each question: {"id", "q", "tags", "gold": [{"source", "doc_id", "line"}]}. A question is a hit when a chunk of a gold
document (session or chat id) is in the top 5; a location hit also needs a chunk within LINE_SLACK lines of a gold
line. Output is numbers only: question text never leaves the data folder.
"""
import json
import sys
from pathlib import Path

from mozuk import history_index

LINE_SLACK = 5
MIN_LEAK_WORDS = 4
MODES = ("hybrid", "keyword", "vector")


def questions_path(data_dir):
    return Path(data_dir) / "eval" / "history_questions.json"


def load(data_dir):
    return json.loads(questions_path(data_dir).read_text("utf-8"))


def _rank(hits, gold, loc):
    """1-based rank of the first hit that matches a gold entry, 0 when none does."""
    for i, h in enumerate(hits, 1):
        for g in gold:
            if h["doc_id"] != g["doc_id"]:
                continue
            if not loc or g.get("line") is None or abs(h["line"] - g["line"]) <= LINE_SLACK:
                return i
    return 0


def _norm(s):
    return " ".join(s.split()).casefold()


def leaked(text, queued):
    """True when a chunk contains a queued held-out question word for word (a question typed into a chat)."""
    t = _norm(text)
    return any(q in t for q in queued)


def score(cfg, questions, mode="hybrid", k=5, emb=None, queued=(), skip_docs=()):
    """{"rows": [(id, tags, doc_rank, loc_rank)], "hit": n, "loc": n, "mrr": x, "recall": x}.
    A chunk that contains a queued held-out question (or one of the scored questions) is ignored, so a question that
    leaked into a chat cannot answer itself."""
    # a one-word or two-word question appears in ordinary text, so only questions of MIN_LEAK_WORDS or more count
    queued = [x for x in (_norm(q) for q in [*queued, *(q["q"] for q in questions)]) if len(x.split()) >= MIN_LEAK_WORDS]
    rows, found, total, tops = [], 0, 0, []
    for q in questions:
        hits = history_index.lookup(cfg, q["q"], k=k + 10, mode=mode, emb=emb)  # the path mozuk_history uses
        skip = set(skip_docs) | set(q.get("skip", ()))  # per question: e.g. the chat it was asked in
        hits = [h for h in hits if h["doc_id"] not in skip and not leaked(h["text"], queued)][:k]
        tops.append([h["text"] for h in hits])
        rows.append((q["id"], q.get("tags", []), _rank(hits, q["gold"], False), _rank(hits, q["gold"], True)))
        gold_docs = {g["doc_id"] for g in q["gold"]}
        found += len(gold_docs & {h["doc_id"] for h in hits})
        total += len(gold_docs)
    n = len(rows) or 1
    return {"rows": rows, "hit": sum(r[2] > 0 for r in rows), "loc": sum(r[3] > 0 for r in rows),
            "mrr": round(sum(1 / r[2] for r in rows if r[2]) / n, 3), "recall": round(found / (total or 1), 3),
            "tops": tops}


JUDGE = """Does any of the numbered search results below contain this answer, or say the same thing in other words
(any language)? Expected answer: {answer}

{results}

Reply with one word: yes or no."""
JUDGE_CHARS = 1200  # per result: a sub-chunk is at most 700 chars, an older chunk more


def yes(reply):
    return int(str(reply).strip().lower().startswith("yes"))


def vote(judge, prompt):
    """(0 or 1, calls). The claude CLI has no temperature setting, so one call can differ from the next: two calls,
    and a third breaks the tie when they disagree."""
    a, b = yes(judge(prompt)), yes(judge(prompt))
    return (a, 2) if a == b else (yes(judge(prompt)), 3)


def answered(result, questions, judge=None, chars=None):
    """Per question 1 when a Haiku judge finds the expected answer in its top hits, else 0. A question with no
    expected answer (the coverage group) scores 0 without a call. The hits go to the judge scrubbed and are never
    printed."""
    if judge is None:
        from mozuk.forge.tags import haiku_runner as judge
    from mozuk.scrub import scrub_text
    out = []
    for q, texts in zip(questions, result["tops"]):
        if not q.get("answer") or not texts:
            out.append(0)
            continue
        listed = "\n\n".join(f"[{i}] {scrub_text(t)[0][:chars or JUDGE_CHARS]}" for i, t in enumerate(texts, 1))
        out.append(vote(judge, JUDGE.format(answer=q["answer"], results=listed))[0])
    return out


def answer_by_tag(result, flags):
    """{tag: [questions, answered]} next to by_tag's counts."""
    out = {}
    for (_, tags, _, _), f in zip(result["rows"], flags):
        for t in tags:
            c = out.setdefault(t, [0, 0])
            c[0] += 1
            c[1] += f
    return dict(sorted(out.items()))


def by_tag(result):
    out = {}
    for _, tags, doc, loc in result["rows"]:
        for t in tags:
            c = out.setdefault(t, [0, 0, 0])
            c[0] += 1
            c[1] += doc > 0
            c[2] += loc > 0
    return dict(sorted(out.items()))


def run_cli(cfg, mode="hybrid", held=False, judge=None):
    """held: score the held-out queue instead, without its excluded chats, and never name a missed question.
    Held-out also reports answer-recall@5: a Haiku judge checks the top 5 for each question's expected answer."""
    from mozuk import heldout, models
    if held and judge is None:  # the judge step of mozuk.models: Haiku unless a preset or [models] judge says else
        try:
            judge = models.runner(cfg, "judge")
            if judge is None:
                raise models.ModelError("the judge step is off ([models] judge = \"off\"); held-out scoring needs a judge")
        except models.ModelError as e:
            print(f"mozuk history eval: {e}", file=sys.stderr)
            return 2
    data = cfg["data_dir"]
    qs = heldout.as_questions(data) if held else load(data)
    queued = [x["q"] for x in heldout.load(data)]
    skip = heldout.excluded(data) if held else ()
    modes = MODES if mode == "all" else (mode,)
    lines = [f"questions={len(qs)}" + (f" excluded_docs={len(skip)}" if held else "")]
    for m in modes:
        r = score(cfg, qs, m, queued=queued, skip_docs=skip)
        head = f"{m}: hit@5={r['hit']}/{len(qs)} loc@5={r['loc']}/{len(qs)} mrr@5={r['mrr']} recall@5={r['recall']}"
        if held:
            flags = answered(r, qs, judge)
            lines.append(head + f" answer@5={sum(flags)}/{len(qs)}")
            ans = answer_by_tag(r, flags)
            for t, (n, d, loc) in by_tag(r).items():
                rr = [1 / x[2] for x in r["rows"] if t in x[1] and x[2]]
                lines.append(f"  {t}: hit={d}/{n} loc={loc}/{n} mrr={round(sum(rr) / n, 3)} answer={ans[t][1]}/{n}")
            continue
        lines.append(head)
        lines.append("  " + " ".join(f"{t}={d}/{n}" for t, (n, d, _) in by_tag(r).items()))
        lines.append("  misses: " + (" ".join(str(i) for i, _, d, _ in r["rows"] if not d) or "none"))
    print("\n".join(lines))
    return 0


def _cell(text, limit=200):
    """One table cell: scrubbed, whitespace folded, cut, and with no pipe that would split the row."""
    from mozuk.scrub import scrub_text
    return " ".join(scrub_text(text)[0].split())[:limit].replace("|", "¦")


def _gold_text(conn, g):
    """(label, text) for one gold entry: the chunk at that line, else the chat or session's first chunk."""
    rows = conn.execute("SELECT project, ts, role, line, text FROM chunk WHERE doc_id=? AND source=? ORDER BY line, part",
                        (g["doc_id"], g["source"])).fetchall()
    if not rows:
        return f"{g['source']} {g['doc_id'][:8]}", "(no chunk in the index)"
    if g.get("line") is not None:
        near = [r for r in rows if abs(r["line"] - g["line"]) <= LINE_SLACK]
        row = min(near or rows, key=lambda r: abs(r["line"] - g["line"]))
        suffix = f" line {row['line']} {row['role']}" + ("" if near else " (NO CHUNK NEAR THAT LINE)")
    else:
        row, suffix = rows[0], " whole chat (no line)"
    title = _cell(row["project"], 40)
    text = "\n\n".join(r["text"] for r in rows if r["line"] == row["line"])  # a long message is split in parts
    return f"{g['source']} {title}, {row['ts'][:10]},{suffix}", text


def _around(text, question, limit=200):
    """The `limit` characters around the longest question phrase (3, 2, then 1 words of 5+ letters) found, else the
    start. A phrase beats a lone word, and a long word beats a short one."""
    low, words = text.lower(), question.lower().split()
    i = 0
    for n in (3, 2, 1):
        found = [(-len(p), low.find(p)) for p in (" ".join(words[j:j + n]) for j in range(len(words) - n + 1))
                 if len(p) >= 5 and p in low]
        if found:
            i = min(found)[1]
            break
    start = max(0, i - limit // 3)
    return ("..." if start else "") + text[start:start + limit]


def write_sheet(cfg):
    """Rewrite eval/history_questions.md with the real text at every gold location and an empty ok? column."""
    qs = load(cfg["data_dir"])
    conn = history_index.open_db(cfg["data_dir"])
    try:
        out = ["# History eval questions (local only, never in git)", "",
               "Mark the last column ok or wrong (and what is right) for each row. Text is scrubbed and cut to 200 characters.", "",
               "| # | tags | question | gold: where, and the text there | ok? |", "|---|---|---|---|---|"]
        for q in qs:
            gold = []
            for g in q["gold"]:
                label, text = _gold_text(conn, g)
                gold.append(f"[{_cell(label, 120)}] {_cell(_around(text, q['q']), 203)}")
            out.append(f"| {q['id']} | {', '.join(q.get('tags', []))} | {_cell(q['q'], 120)} | " + " <br> ".join(gold) + " | |")
    finally:
        conn.close()
    path = Path(cfg["data_dir"]) / "eval" / "history_questions.md"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path
