# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phase 4c C2-C5: the model benchmark matrix, its baselines, the Pareto chart and the per-step ranking.
See specs/phase-4c-model-choice.md, "C2-C5 build notes".

    mozuk bench models --questions FILE [--presets free,balanced,max] [--try STEP=VALUE] [--out matrix.json]
    mozuk bench chart matrix.json --out pareto.svg
    mozuk bench rank matrix.json [--out ranking.md]

The matrix holds numbers, model names and question ids only: no question, hit or answer text. Claude runs only
through the user's own `claude` CLI (ModelError when it is missing); Mozuk never reads credentials.
"""
import json
import math
import re
import subprocess
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from mozuk import models

PRESETS = ("free", "balanced", "max")
BASELINES = ("nomem", "grep")
ROW_STEPS = ("answer", "expand", "rerank")  # steps a row can vary (embed needs its own index)
TOP = 5
# What the claude CLI aliases point at on the price table's copy date (forge/prices.toml).
CLAUDE_IDS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5"}
STOP = frozenset("the and for with what did does was were why how who when where which that this from about our "
                 "you your are have has had its into not but can use used".split())

NOMEM_PROMPT = """Answer a developer's question about their own past work in 1 to 3 short sentences, in the language
of the question. If you do not know, reply exactly: NOT FOUND.

Question: {q}

Answer:"""

JUDGE_PROMPT = """Does the given answer state the expected answer, or the same thing in other words (any language)?
Expected answer: {expected}
Given answer: {given}

Reply with one word: yes or no."""

# demo questions for the public dataset (mozuk demo's synthetic history; nothing in it is real)
DEMO_QUESTIONS = [
    {"id": "d1", "q": "what database do we use for the cart now?", "expect": ["postgres"]},
    {"id": "d2", "q": "how did we fix the CSRF token error on checkout?", "expect": ["x-csrftoken", "csrftoken"]},
    {"id": "d3", "q": "why did we pick MapLibre for the map?", "expect": ["vector tile"]},
    {"id": "d4", "q": "what do recipe URLs use instead of numeric ids?", "expect": ["slug"]},
    {"id": "d5", "q": "what is the rate limit on the recipe search endpoint?", "expect": ["60"]},
    {"id": "d6", "q": "what was the next step after adding the coupon field?", "expect": ["expired coupon"]},
    {"id": "d7", "q": "what was wrong with the elevation totals?", "expect": ["last point"]},
    {"id": "d8", "q": "which payment provider did we choose for demo-shop?", "expect_none": True},
]


class BenchError(RuntimeError):
    """A bad question file, matrix file or option."""


# Section: questions

def load_questions(path):
    """Any question file: a JSON list or {"questions": [...]}; each item needs an id and q."""
    try:
        data = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise BenchError(f"cannot read the question file {path}: {e}") from e
    return parse_questions(data, path)


def parse_questions(data, path="questions"):
    qs = data.get("questions") if isinstance(data, dict) else data
    if not isinstance(qs, list) or not qs:
        raise BenchError(f"{path}: expected a non-empty JSON list of questions (or {{\"questions\": [...]}})")
    out = []
    for i, q in enumerate(qs, 1):
        if not isinstance(q, dict) or not str(q.get("q", "")).strip():
            raise BenchError(f"{path}: question {i} has no 'q'")
        exp = q.get("expect")
        out.append({"id": str(q.get("id", i)), "q": str(q["q"]),
                    "expect": [exp] if isinstance(exp, str) else list(exp or []),
                    "expect_none": bool(q.get("expect_none")), "answer": str(q.get("answer") or "")})
    return out


def scored_by(q):
    if q["expect"]:
        return "expect"
    if q["expect_none"]:
        return "none"
    if q["answer"]:
        return "judge"
    return ""


# Section: runners: prompt -> {"text", "in", "out", "cache_read", "cache_write", "measured"}

def _est(prompt, text):
    return {"text": text, "in": math.ceil(len(prompt) / 4), "out": math.ceil(len(text) / 4), "cache_read": 0,
            "cache_write": 0, "measured": False}


def _claude_runner(model, step):
    path = models.claude_path(step)  # ModelError when the CLI is missing: never a fallback, never credentials
    from mozuk.forge.label import CLAUDE_CMD
    cmd = [path, *CLAUDE_CMD[1:], "--setting-sources", ""]
    cmd[cmd.index("--model") + 1] = model
    cmd[cmd.index("--output-format") + 1] = "json"

    def run(prompt):
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", cwd=tmp,
                               timeout=models.CLAUDE_TIMEOUT)
        if r.returncode != 0:
            raise RuntimeError(f"claude exited {r.returncode}: {r.stderr.strip()[:200]}")
        try:
            data = json.loads(r.stdout)
        except ValueError:
            return _est(prompt, r.stdout)
        u = data.get("usage") or {}
        text = str(data.get("result") or "")
        if not u:
            return _est(prompt, text)
        return {"text": text, "in": int(u.get("input_tokens", 0)), "out": int(u.get("output_tokens", 0)),
                "cache_read": int(u.get("cache_read_input_tokens", 0)),
                "cache_write": int(u.get("cache_creation_input_tokens", 0)), "measured": True}
    return run


def _ollama_runner(cfg, model):
    url = cfg.get("ollama_url", "http://127.0.0.1:11434").rstrip("/")

    def run(prompt):
        body = json.dumps({"model": model, "prompt": prompt, "stream": False, "keep_alive": "10m",
                           "options": {"temperature": 0, "num_predict": 160}}).encode()
        req = urllib.request.Request(url + "/api/generate", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=models.OLLAMA_TIMEOUT) as r:  # noqa: S310 - the configured Ollama
            data = json.loads(r.read())
        text = str(data.get("response") or "")
        if "prompt_eval_count" not in data:
            return _est(prompt, text)
        return {"text": text, "in": int(data.get("prompt_eval_count", 0)), "out": int(data.get("eval_count", 0)),
                "cache_read": 0, "cache_write": 0, "measured": True}
    return run


def make_runner(cfg, backend, model, step):
    """The measuring runner for one resolved step. A Claude step with no CLI raises ModelError here, before any call."""
    if backend == "claude":
        return _claude_runner(model, step)
    if backend == "ollama":
        return _ollama_runner(cfg, model)
    raise models.ModelError(f"the {step} step is {backend or 'off'}; the benchmark needs a model for it")


# Section: prices

def price_table(cfg=None):
    from mozuk.forge import usage
    meta = _prices_meta()
    rate = float((cfg or {}).get("usd_per_eur", usage.USD_PER_EUR))
    return {"source": meta.get("source", ""), "copied": meta.get("copied", ""), "usd_per_eur": rate,
            "usd_per_mtok": {alias: dict(zip(("input", "cache_w5m", "cache_w1h", "cache_read", "output"),
                                             usage.PRICES[mid]["usd"]), id=mid)
                             for alias, mid in CLAUDE_IDS.items()}, "local": 0}


def _prices_meta():
    import tomllib
    from mozuk.forge import usage
    return tomllib.loads((Path(usage.__file__).parent / "prices.toml").read_text("utf-8"))


def eur(backend, model, tok, prices):
    """EUR of one call at API prices; 0 for a local model."""
    if backend != "claude":
        return 0.0
    from mozuk.forge import usage
    usd = usage.cost_usd({"model": CLAUDE_IDS.get(model, model), "input": tok["in"], "output": tok["out"],
                          "cache_read": tok["cache_read"], "cache_w5m": tok["cache_write"], "cache_w1h": 0})
    if usd is None:
        raise BenchError(f"no API price for the Claude model {model!r} in forge/prices.toml")
    return usd / prices["usd_per_eur"]


# Section: search and answers

def grep_hits(cfg, question, k=TOP):
    """Baseline: plain substring count of the question words over the index text. No embeddings, no rerank."""
    from mozuk import history_index
    words = [w for w in dict.fromkeys(re.findall(r"\w{3,}", question.casefold())) if w not in STOP]
    if not words:
        return []
    conn = history_index.open_db(cfg["data_dir"])
    try:
        rows = conn.execute("SELECT id, source, doc_id, project, ts, line, text FROM chunk").fetchall()
    finally:
        conn.close()
    scored = []
    for r in rows:
        low = (r["text"] or "").casefold()
        n = sum(w in low for w in words)
        if n:
            scored.append((n, r["ts"] or "", dict(r)))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)  # most words, then newest
    return [h for _, _, h in scored[:k]]


def mozuk_hits(cfg, question, k=TOP):
    from mozuk import history_index
    hits = history_index.lookup(cfg, question, k=k)[:k]
    if hits and history_index.no_record_why(cfg, question, history_index.evidence(hits)):
        return []
    return hits


def answer_one(kind, cfg, question, run, search):
    """(answer text or ask.NOT_FOUND, token dict or None, secs). kind: mozuk | grep | nomem."""
    from mozuk import ask
    t0 = time.perf_counter()
    if kind == "nomem":
        tok = run(NOMEM_PROMPT.format(q=question))
        reply = " ".join(tok["text"].split())
        text = ask.NOT_FOUND if not reply or reply.upper().startswith("NOT FOUND") else reply
        return text, tok, time.perf_counter() - t0
    hits = (search or (grep_hits if kind == "grep" else mozuk_hits))(cfg, question)
    if not hits:
        return ask.NOT_FOUND, None, time.perf_counter() - t0
    tok = run(ask.PROMPT.format(q=question, notes=ask.notes(hits)))
    reply = " ".join(tok["text"].split())
    ok = ask.cited(reply, len(hits)) and not reply.upper().startswith("NOT FOUND")
    return (reply if ok else ask.NOT_FOUND), tok, time.perf_counter() - t0


def correct(q, text, judge):
    """(1, 0 or None when the question is not scored, judge token dicts)."""
    from mozuk import ask, history_eval
    how = scored_by(q)
    found = text != ask.NOT_FOUND
    if how == "expect":
        low = text.casefold()
        return int(found and any(e.casefold() in low for e in q["expect"])), []
    if how == "none":
        return int(not found), []
    if how == "judge":
        if not found:
            return 0, []
        used = []

        def call(prompt):
            tok = judge(prompt)
            used.append(tok)
            return tok["text"]
        return history_eval.vote(call, JUDGE_PROMPT.format(expected=q["answer"], given=text))[0], used
    return None, []


def pct(values, p):
    """Nearest-rank percentile."""
    if not values:
        return 0.0
    v = sorted(values)
    return v[max(0, math.ceil(p / 100 * len(v)) - 1)]


# Section: rows

def parse_try(text):
    step, sep, value = str(text).partition("=")
    step = step.strip()
    if not sep or not value.strip():
        raise BenchError(f"--try {text!r}: use STEP=VALUE, like answer=ollama:llama3.2:3b")
    if step == "embed":
        raise BenchError("--try embed=...: a new embedder needs its own index; benchmark it on a separate data dir")
    if step not in ROW_STEPS:
        raise BenchError(f"--try {step}: steps you can try: {', '.join(ROW_STEPS)}")
    return step, value.strip()


def default_preset(cfg):
    return models.preset_name(cfg) or "free"


def row_cfg(base, preset, overrides=()):
    """The search cfg for one row: the preset plus the overrides; the user's own answer, summary and judge keys are
    dropped so the preset decides them. Embed, rerank and expand keys stay (they shape the search)."""
    m = {k: v for k, v in base.get("models", {}).items() if k in ("embed", "rerank", "expand")}
    m["preset"] = preset
    m.update(dict(overrides))
    return {**base, "models": m}


def plan(base, presets, tries=(), baselines=BASELINES):
    """[{"name", "kind", "cfg", "base"}]: one row per preset, per --try, and per baseline per preset."""
    for p in presets:
        if p not in models.PRESETS:
            raise BenchError(f"unknown preset {p!r}; presets: {', '.join(models.PRESETS)}")
    for b in baselines:
        if b not in BASELINES:
            raise BenchError(f"unknown baseline {b!r}; baselines: {', '.join(BASELINES)}")
    rows = [{"name": p, "kind": "preset", "cfg": row_cfg(base, p), "search": "mozuk"} for p in presets]
    d = default_preset(base)
    for step, value in tries:
        rows.append({"name": f"{d}+{step}={value}", "kind": "try", "cfg": row_cfg(base, d, [(step, value)]),
                     "search": "mozuk"})
    for p in presets:
        for b in baselines:
            rows.append({"name": f"{p}+{b}", "kind": "baseline", "cfg": row_cfg(base, p), "search": b})
    return rows


def steps_of(cfg):
    out = {}
    for s in ROW_STEPS:
        r = models.resolve(cfg, s)
        out[s] = r["backend"] + (":" + r["model"] if r["model"] else "")
    return out


def run_row(row, questions, judge, prices, runner_factory, search=None):
    cfg = row["cfg"]
    a = models.resolve(cfg, "answer")
    run = runner_factory(cfg, a["backend"], a["model"], "answer")
    from mozuk import ask
    secs, flags, cost, tin, tout, measured, nf, errors = [], {}, 0.0, 0, 0, True, 0, 0
    kind = row["search"] if row["search"] in BASELINES else "mozuk"
    for q in questions:
        try:
            text, tok, s = answer_one(kind, cfg, q["q"], run, search if kind == "mozuk" else None)
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired):
            errors += 1  # counted as wrong (never as a right "not found"), never dropped
            secs.append(0.0)
            nf += 1
            flags[q["id"]] = (0 if scored_by(q) else None, [])
            continue
        secs.append(s)
        nf += text == ask.NOT_FOUND
        if tok:
            tin, tout = tin + tok["in"] + tok["cache_read"] + tok["cache_write"], tout + tok["out"]
            measured = measured and tok["measured"]
            cost += eur(a["backend"], a["model"], tok, prices)
        flags[q["id"]] = correct(q, text, judge)
    scored = [f for f, _ in flags.values() if f is not None]
    jt = [t for _, used in flags.values() for t in used]
    n = len(questions)
    steps = steps_of(cfg)
    if row["search"] == "grep":
        steps.update(expand="off", rerank="off")
    elif row["search"] == "nomem":
        steps.update(expand="-", rerank="-")
    return {"name": row["name"], "kind": row["kind"], "search": row["search"], "steps": steps,
            "questions": n, "scored": len(scored), "correct": sum(scored),
            "accuracy": round(sum(scored) / len(scored), 4) if scored else None,
            "not_found": nf, "errors": errors,
            "tokens_in_per_100": round(tin * 100 / n), "tokens_out_per_100": round(tout * 100 / n),
            "tokens_measured": measured, "eur_per_100": round(cost * 100 / n, 4),
            "p50_s": round(pct(secs, 50), 3), "p95_s": round(pct(secs, 95), 3),
            "judge_calls": len(jt), "judge_tokens": sum(t["in"] + t["out"] for t in jt),
            "per_question": {k: f for k, (f, _) in flags.items()}}


def build_matrix(base, questions, presets=PRESETS, tries=(), baselines=BASELINES, judge_value=None,
                 runner_factory=make_runner, search=None, dataset="custom"):
    """The matrix dict. Every runner is built before the first question, so a missing `claude` CLI fails at once."""
    rows = plan(base, presets, tries, baselines)
    jcfg = {**base, "models": {**base.get("models", {}), **({"judge": judge_value} if judge_value else {})}}
    j = models.resolve(jcfg, "judge")
    judge = None
    if any(scored_by(q) == "judge" for q in questions):
        judge = runner_factory(base, j["backend"], j["model"], "judge")
    for r in rows:  # fail fast: a Claude row with no CLI stops here, not halfway through
        a = models.resolve(r["cfg"], "answer")
        runner_factory(r["cfg"], a["backend"], a["model"], "answer")
    prices = price_table(base)
    out = [run_row(r, questions, judge, prices, runner_factory, search) for r in rows]
    return {"version": 1, "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "dataset": dataset,
            "questions": len(questions), "question_ids": [q["id"] for q in questions],
            "default_preset": default_preset(base), "judge": j["backend"] + (":" + j["model"] if j["model"] else ""),
            "prices": prices, "rows": out}


# Section: C5 ranking

def _key(r):
    acc = r["accuracy"] if r["accuracy"] is not None else -1
    return (-acc, r["eur_per_100"], r["p50_s"])


def ranking(matrix):
    """{"rows": [names best first], "steps": {step: [{"value", "row", "accuracy", "eur_per_100", "p50_s"}]},
    "flags": [str]}. Only preset and --try rows rank steps; baselines are listed in the row ranking."""
    rows = sorted(matrix["rows"], key=_key)
    ours = [r for r in matrix["rows"] if r["kind"] in ("preset", "try")]
    default = next((r for r in ours if r["name"] == matrix.get("default_preset")), None)
    steps, flags = {}, []
    for s in ROW_STEPS:
        best = {}
        for r in ours:
            v = r["steps"].get(s)
            if v not in best or _key(r) < _key(best[v]):
                best[v] = r
        if len(best) < 2:
            continue
        table = [{"value": v, "row": r["name"], "accuracy": r["accuracy"], "eur_per_100": r["eur_per_100"],
                  "p50_s": r["p50_s"]} for v, r in sorted(best.items(), key=lambda x: _key(x[1]))]
        steps[s] = table
        if default is None:
            flags.append(f"{s}: the default preset {matrix.get('default_preset')!r} is not in the matrix")
        elif default["steps"].get(s) != table[0]["value"]:
            flags.append(f"{s}: default preset {default['name']!r} uses {default['steps'].get(s)}, "
                         f"top row is {table[0]['value']} ({table[0]['row']})")
    return {"rows": [r["name"] for r in rows], "steps": steps, "flags": flags}


def _acc(a):
    return "-" if a is None else f"{a * 100:.1f}%"


def ranking_md(matrix):
    rk = ranking(matrix)
    by = {r["name"]: r for r in matrix["rows"]}
    out = [f"# Model ranking ({matrix.get('dataset', '')}, {matrix['questions']} questions, judge "
           f"{matrix.get('judge', '-')}, default preset {matrix.get('default_preset')})", "",
           "Sorted by accuracy, then EUR per 100 questions, then p50 latency. Generated from the matrix file.", "",
           "| # | row | kind | answer | accuracy | EUR / 100 | p50 s | p95 s |", "|---|---|---|---|---|---|---|---|"]
    for i, name in enumerate(rk["rows"], 1):
        r = by[name]
        out.append(f"| {i} | {name} | {r['kind']} | {r['steps'].get('answer', '-')} | {_acc(r['accuracy'])} | "
                   f"{r['eur_per_100']:.4f} | {r['p50_s']} | {r['p95_s']} |")
    for s, table in rk["steps"].items():
        out += ["", f"## Step: {s}", "", "| # | value | best row | accuracy | EUR / 100 | p50 s |",
                "|---|---|---|---|---|---|"]
        for i, t in enumerate(table, 1):
            out.append(f"| {i} | {t['value']} | {t['row']} | {_acc(t['accuracy'])} | {t['eur_per_100']:.4f} | "
                       f"{t['p50_s']} |")
    if not rk["steps"]:
        out += ["", "No step varies across the preset rows, so there is no per-step ranking."]
    out += ["", "## Flags", ""] + ([f"- FLAG {f}" for f in rk["flags"]] or
                                    ["- none: the default preset is the top row of every ranked step"])
    return "\n".join(out) + "\n"


# Section: C4 chart

COLORS = {"ours": "#257de0", "baseline": "#f47230"}  # dataviz default slots 1 and 2 (light surface)
INK, INK2, GRID, SURFACE = "#191919", "#666666", "#e6e6e6", "#ffffff"


def pareto(rows):
    """Names on the front: no other row is at most as costly and at least as accurate, and better in one."""
    pts = [r for r in rows if r["accuracy"] is not None]
    front = []
    for r in pts:
        dominated = any(o is not r and o["eur_per_100"] <= r["eur_per_100"] and o["accuracy"] >= r["accuracy"]
                        and (o["eur_per_100"] < r["eur_per_100"] or o["accuracy"] > r["accuracy"]) for o in pts)
        if not dominated:
            front.append(r)
    return sorted(front, key=lambda r: (r["eur_per_100"], r["accuracy"]))


def _nice_step(v):
    """The smallest 1, 2, 2.5 or 5 times a power of ten that is at least v."""
    if v <= 0:
        return 0.25
    e = 10 ** math.floor(math.log10(v))
    return next(m * e for m in (1, 2, 2.5, 5, 10) if v <= m * e * (1 + 1e-9))


def _overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _place_labels(groups, marks, bounds):
    """[(text x, baseline y, leader or None)] per group: right of the mark if free, else left, above, below, then
    further down or up, never over another label or mark and inside bounds."""
    taken, out = list(marks), []
    for (px, py), text, bold in groups:
        w, h = len(text) * (7.2 if bold else 6.6), 14
        cands = [(px + 10, py - 7), (px - 10 - w, py - 7), (px + 4, py - 22), (px + 4, py + 8)]
        for k in range(1, 12):
            cands += [(px + 14, py - 7 + 15 * k), (px + 14, py - 7 - 15 * k)]
        for i, (bx, by) in enumerate(cands):
            box = (bx, by, bx + w, by + h)
            if bx < bounds[0] or box[2] > bounds[2] or by < bounds[1] or box[3] > bounds[3]:
                continue
            if not any(_overlap(box, t) for t in taken):
                break
        else:
            bx, by, i = px + 10, py - 7, 0
        taken.append((bx, by, bx + w, by + h))
        out.append((bx, by + 11, None if i < 4 else (bx - 1, by + 7)))
    return out


def chart_svg(matrix, width=760, height=460):
    rows = [r for r in matrix["rows"] if r["accuracy"] is not None]
    if not rows:
        raise BenchError("no scored rows in the matrix: nothing to chart")
    ml, mr, mt, mb = 64, 190, 56, 56
    pw, ph = width - ml - mr, height - mt - mb
    step = _nice_step(max(r["eur_per_100"] for r in rows) / 4)
    ticks = max(1, math.ceil(max(r["eur_per_100"] for r in rows) / step - 1e-9))
    xmax = step * ticks

    def x(v):
        return ml + v / xmax * pw

    def y(a):
        return mt + (1 - a) * ph

    dec = max(0, -math.floor(math.log10(step)) + (1 if round(step / 10 ** math.floor(math.log10(step)), 1) == 2.5
                                                   else 0))

    def fmt(v):
        return f"{v:.{dec}f}"
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
         f'font-family="system-ui, -apple-system, Segoe UI, sans-serif" font-size="12" role="img" '
         f'aria-label="Answer accuracy against cost per 100 questions">',
         f'<rect width="{width}" height="{height}" fill="{SURFACE}"/>',
         f'<text x="{ml}" y="24" font-size="15" font-weight="600" fill="{INK}">Answer accuracy vs cost</text>',
         f'<text x="{ml}" y="42" fill="{INK2}">{escape(str(matrix.get("dataset", "")))}, {matrix["questions"]} '
         f'questions, judge {escape(str(matrix.get("judge", "-")))}. Up and left is better.</text>']
    for i in range(6):
        a = i / 5
        s.append(f'<line x1="{ml}" x2="{ml + pw}" y1="{y(a):.1f}" y2="{y(a):.1f}" stroke="{GRID}"/>')
        s.append(f'<text x="{ml - 8}" y="{y(a) + 4:.1f}" text-anchor="end" fill="{INK2}">{a * 100:.0f}%</text>')
    for i in range(ticks + 1):
        v = step * i
        s.append(f'<line x1="{x(v):.1f}" x2="{x(v):.1f}" y1="{mt}" y2="{mt + ph}" stroke="{GRID}"/>')
        s.append(f'<text x="{x(v):.1f}" y="{mt + ph + 18}" text-anchor="middle" fill="{INK2}">{fmt(v)}</text>')
    s.append(f'<text x="{ml + pw / 2:.1f}" y="{height - 14}" text-anchor="middle" fill="{INK2}">EUR per 100 questions '
             f'(API prices, local = 0)</text>')
    s.append(f'<text transform="translate(16 {mt + ph / 2:.1f}) rotate(-90)" text-anchor="middle" fill="{INK2}">'
             f'Answer accuracy</text>')
    front = pareto(rows)
    if len(front) > 1:
        pts = []
        for a, b in zip(front, front[1:]):
            pts += [(x(a["eur_per_100"]), y(a["accuracy"])), (x(b["eur_per_100"]), y(a["accuracy"]))]
        pts.append((x(front[-1]["eur_per_100"]), y(front[-1]["accuracy"])))
        s.append('<polyline fill="none" stroke="' + INK2 + '" stroke-width="2" stroke-dasharray="4 3" points="'
                 + " ".join(f"{px:.1f},{py:.1f}" for px, py in pts) + '"/>')
    on_front = {r["name"] for r in front}
    groups, marks = {}, []
    # baselines first, presets on top; rows on the same spot share one label
    for r in sorted(rows, key=lambda r: (r["kind"] != "baseline", r["eur_per_100"], -r["accuracy"])):
        px, py = x(r["eur_per_100"]), y(r["accuracy"])
        col = COLORS["baseline" if r["kind"] == "baseline" else "ours"]
        tip = (f'{r["name"]}: {_acc(r["accuracy"])}, EUR {r["eur_per_100"]:.4f} per 100, p50 {r["p50_s"]} s, '
               f'p95 {r["p95_s"]} s')
        s.append(f'<g><title>{escape(tip)}</title>')
        if r["kind"] == "baseline":
            s.append(f'<rect x="{px - 5:.1f}" y="{py - 5:.1f}" width="10" height="10" rx="2" fill="{col}" '
                     f'stroke="{SURFACE}" stroke-width="2"/></g>')
        else:
            s.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="6" fill="{col}" stroke="{SURFACE}" '
                     f'stroke-width="2"/></g>')
        marks.append((px - 7, py - 7, px + 7, py + 7))
        g = groups.setdefault((round(px), round(py)), [px, py, [], False])
        g[2].insert(0 if r["kind"] != "baseline" else len(g[2]), r["name"])
        g[3] = g[3] or r["name"] in on_front
    order = sorted(groups.values(), key=lambda g: (g[1], g[0]))
    labels = _place_labels([((g[0], g[1]), ", ".join(g[2]), g[3]) for g in order], marks,
                           (ml + 2, mt - 4, ml + pw + 16, mt + ph + 4))
    for g, (tx, ty, leader) in zip(order, labels):
        if leader:
            s.append(f'<line x1="{g[0]:.1f}" y1="{g[1]:.1f}" x2="{leader[0]:.1f}" y2="{leader[1]:.1f}" '
                     f'stroke="{INK2}" stroke-width="1"/>')
        weight = ' font-weight="600"' if g[3] else ""
        s.append(f'<text x="{tx:.1f}" y="{ty:.1f}" fill="{INK}"{weight}>{escape(", ".join(g[2]))}</text>')
    lx, ly0 = ml + pw + 24, mt + 8
    s.append(f'<circle cx="{lx}" cy="{ly0}" r="6" fill="{COLORS["ours"]}"/>'
             f'<text x="{lx + 12}" y="{ly0 + 4}" fill="{INK}">Mozuk preset or step</text>')
    s.append(f'<rect x="{lx - 5}" y="{ly0 + 17}" width="10" height="10" rx="2" fill="{COLORS["baseline"]}"/>'
             f'<text x="{lx + 12}" y="{ly0 + 26}" fill="{INK}">Baseline</text>')
    s.append(f'<line x1="{lx - 6}" x2="{lx + 6}" y1="{ly0 + 44}" y2="{ly0 + 44}" stroke="{INK2}" stroke-width="2" '
             f'stroke-dasharray="4 3"/><text x="{lx + 12}" y="{ly0 + 48}" fill="{INK}">Pareto front (bold)</text>')
    s.append("</svg>")
    return "\n".join(s) + "\n"


# Section: CLI

def add_parsers(bench):
    m = bench.add_parser("models", help="C2/C3: presets and baselines on a question file; writes a numbers-only matrix")
    m.add_argument("--questions", help="question JSON file (with --demo: optional, the bundled demo set)")
    m.add_argument("--presets", default=",".join(PRESETS), help="comma-separated, default: %(default)s")
    m.add_argument("--try", dest="tries", action="append", default=[], metavar="STEP=VALUE",
                   help="add a row: the default preset with one step override (answer, expand or rerank)")
    m.add_argument("--baselines", default=",".join(BASELINES), help="comma-separated or none, default: %(default)s")
    m.add_argument("--judge", help="judge model for questions scored by an expected answer (default: [models] judge)")
    m.add_argument("--demo", action="store_true", help="search the bundled synthetic demo history (public numbers)")
    m.add_argument("--out", default="matrix.json", help="default: %(default)s")
    c = bench.add_parser("chart", help="C4: Pareto chart (SVG) from a matrix file")
    c.add_argument("matrix")
    c.add_argument("--out", default="pareto.svg", help="default: %(default)s")
    r = bench.add_parser("rank", help="C5: ranking table per step from a matrix file; flags a default that is not top")
    r.add_argument("matrix")
    r.add_argument("--out", help="also write the table to this markdown file")


def _split(text):
    return [x.strip() for x in str(text or "").split(",") if x.strip() and x.strip() != "none"]


def read_matrix(path):
    try:
        m = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise BenchError(f"cannot read the matrix {path}: {e}") from e
    if not isinstance(m, dict) or not isinstance(m.get("rows"), list):
        raise BenchError(f"{path} is not a benchmark matrix (no rows)")
    return m


def run_cli(cfg, args, out=print, runner_factory=make_runner):
    try:
        if args.bench_cmd == "chart":
            Path(args.out).write_text(chart_svg(read_matrix(args.matrix)), "utf-8")
            out(f"wrote {args.out}")
            return 0
        if args.bench_cmd == "rank":
            m = read_matrix(args.matrix)
            md = ranking_md(m)
            if args.out:
                Path(args.out).write_text(md, "utf-8")
            out(md.rstrip())
            return 0
        tries = [parse_try(t) for t in args.tries]
        base, dataset = cfg, "custom"
        if args.demo:
            from mozuk import demo
            if not demo._is_demo(demo.root_for(cfg)):
                out("building the demo history (synthetic, nothing real)...")
                demo.build(cfg)
            base, dataset = demo_base(cfg), "mozuk-demo"
        if args.questions:
            qs = load_questions(args.questions)
            dataset = Path(args.questions).stem if not args.demo else dataset
        elif args.demo:
            qs = parse_questions(DEMO_QUESTIONS, "demo")
        else:
            raise BenchError("--questions FILE is required (or --demo for the bundled demo set)")
        m = build_matrix(base, qs, _split(args.presets), tries, _split(args.baselines), args.judge,
                         runner_factory=runner_factory, dataset=dataset)
    except (BenchError, models.ModelError) as e:
        out(f"mozuk bench: {e}")
        return 2
    Path(args.out).write_text(json.dumps(m, indent=1) + "\n", "utf-8")
    out(f"wrote {args.out}: {len(m['rows'])} rows x {m['questions']} questions")
    for r in m["rows"]:
        out(f"  {r['name']:<28} acc={_acc(r['accuracy']):>6}  EUR/100={r['eur_per_100']:.4f}  "
            f"p50={r['p50_s']}s  p95={r['p95_s']}s")
    return 0


def demo_base(cfg):
    from mozuk import demo
    d = demo.demo_cfg(cfg)
    # the same search on every machine (as mozuk demo): the user's expand and rerank keys are not used
    d["models"] = {k: v for k, v in cfg.get("models", {}).items() if k not in ("expand", "rerank")}
    return d

