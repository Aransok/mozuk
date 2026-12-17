# SPDX-License-Identifier: AGPL-3.0-or-later
"""Delegation report and model-routing evidence (F32): per subagent type runs, tokens, scores, unknown-report
share, best and worst prompts, task cluster x model, and prompt improvements by plain rules on the F19 features.

The report holds scrubbed prompt text and stays under <data_dir>/reports/; the CLI prints counts and the path.
No model call besides the cached local embedder. Evidence only: nothing here edits routing rules.
"""
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from statistics import median

from mozuk.forge.draft import FEATURE_LINES
from mozuk.forge.embed import EmbedError, cached
from mozuk.forge.mine import FEATURES, _unit, cluster, delegation_prompts, mine_config, prompt_features
from mozuk.forge.parse import brain_path, parse_with_config
from mozuk.forge.score import score_delegations
from mozuk.scrub import scrub_text

CUT = 300       # characters of a prompt shown
MIN_SIDE = 3    # high and low runs a type needs before its features are compared
MIN_GAP = 0.25  # feature share, high minus low, that makes a suggestion
LEN_RATIO = 1.5  # median prompt length, one side over the other, that makes a suggestion
KNOWN = ("as_is", "redone", "corrected")


def _cell(v):
    return " ".join(str(v).split()).replace("|", "\\|")


def _mean(vals):
    return f"{sum(vals) / len(vals):.2f}" if vals else "-"


def _quote(prompt):
    """Scrub the whole prompt first, then cut: a cut secret would no longer match its rule."""
    line = " ".join(scrub_text(prompt)[0].split())
    return "  > " + line[:CUT] + (" [cut]" if len(line) > CUT else "")


def improvements(items, high):
    """items: [(agent type, prompt, score)]. One line per feature that high-score prompts of a type have
    clearly more often than its low-score ones, and one when the two sides differ clearly in length.
    shortcut: shares and medians of small samples, no significance test; add one if suggestions flip between runs."""
    sides = defaultdict(lambda: ([], []))
    for atype, prompt, score in items:
        sides[atype][score < high].append({**prompt_features(prompt, None), "chars": len(prompt)})
    out = []
    for atype, (good, poor) in sorted(sides.items()):
        if len(good) < MIN_SIDE or len(poor) < MIN_SIDE:
            continue
        for k in FEATURES:
            g, p = (sum(f[k] for f in fs) / len(fs) for fs in (good, poor))
            if g - p >= MIN_GAP:
                out.append(f"- {_cell(atype)}: {FEATURE_LINES[k]} Evidence ({k}): {g:.0%} of {len(good)} "
                           f"high-score prompts, {p:.0%} of {len(poor)} low-score ones.")
        g, p = (median(f["chars"] for f in fs) for fs in (good, poor))
        if max(g, p) >= LEN_RATIO * min(g, p):
            tip = "Split the task or cut the brief." if p > g else "Give more context in the brief."
            out.append(f"- {_cell(atype)}: {tip} Evidence (length): median {g:.0f} characters in {len(good)} "
                       f"high-score prompts, {p:.0f} in {len(poor)} low-score ones.")
    return out


def build(cfg, emb=None):
    """Write <data_dir>/reports/delegations-<date>.md from a parsed and scored brain. Returns counts and the path."""
    mc = mine_config(cfg)
    data_dir = Path(cfg["data_dir"])
    conn = sqlite3.connect(brain_path(data_dir), timeout=30)
    try:
        rows = conn.execute("SELECT d.id, d.agent_type, d.model, d.tokens_in, d.tokens_out, d.report_use, s.score "
                            "FROM delegation d LEFT JOIN delegation_score s ON s.delegation_id = d.id "
                            "ORDER BY d.id").fetchall()
        items = delegation_prompts(data_dir, conn)  # scored runs whose prompt is still in the archive
    finally:
        conn.close()
    types, kind, tokens = defaultdict(list), {}, {}
    for did, atype, _, tin, tout, use, score in rows:
        kind[did] = atype or "unknown"
        tokens[did] = (tin or 0) + (tout or 0)
        types[kind[did]].append((tokens[did], use, score))
    ordered = sorted(types, key=lambda t: (-len(types[t]), t))

    out = [f"# Delegation report {date.today().isoformat()}", "",
           f"{len(rows)} runs, {len(types)} subagent types. Evidence only: no routing rule was changed.", "",
           "## Subagent types", "", "| type | runs | tokens | mean score | unknown reports |", "|---|---|---|---|---|"]
    for t in ordered:
        g = types[t]
        unknown = sum(x[1] not in KNOWN for x in g) / len(g)
        out.append(f"| {_cell(t)} | {len(g)} | {sum(x[0] for x in g)} | "
                   f"{_mean([x[2] for x in g if x[2] is not None])} | {unknown:.0%} |")

    out += ["", "## Best and worst prompts", "", f"Scrubbed, cut at {CUT} characters. Ties: the earliest run."]
    scored = defaultdict(list)
    for did, prompt, model, score in items:
        scored[kind[did]].append((did, prompt, model, score))
    for t in ordered:
        g = scored.get(t)
        out += ["", f"### {_cell(t)}", ""]
        if not g:
            out.append("No scored run with a readable prompt.")
            continue
        best = min(g, key=lambda x: (-x[3], x[0]))
        worst = min(g, key=lambda x: (x[3], x[0]))
        picks = [("best", best), ("worst", worst)] if worst[3] < best[3] else [("every scored run, first", best)]
        for label, (did, prompt, model, score) in picks:
            head = f"- {label} (score {score:.2f}, model {_cell(model or 'unknown')}, run {did}):"
            out += [head, "", _quote(prompt), ""]

    labels = []
    if items:
        vecs = _unit(cached(cfg, emb).embed_docs([p for _, p, _, _ in items]))  # same input as `forge mine`
        labels = cluster(vecs, mc["min_cluster_size"])
    cells, in_cluster = defaultdict(list), defaultdict(Counter)
    for (did, _, model, score), lab in zip(items, labels):
        cells[int(lab), model or "unknown"].append((score, tokens[did]))
        in_cluster[int(lab)][kind[did]] += 1
    out += ["", "## Model-routing evidence", "",
            f"Task clusters of {len(items)} scored prompts (of {len(rows)} runs; unknown reports have no score). "
            "`-` is the unclustered rest, not one task.", "",
            "| cluster | main types | model | runs | mean score | tokens |", "|---|---|---|---|---|---|"]
    for lab, model in sorted(cells, key=lambda k: (k[0] < 0, k[0], k[1])):
        g = cells[lab, model]
        main = ", ".join(f"{t} ({n})" for t, n in in_cluster[lab].most_common(2))
        out.append(f"| {lab if lab >= 0 else '-'} | {_cell(main)} | {_cell(model)} | {len(g)} | "
                   f"{_mean([s for s, _ in g])} | {sum(n for _, n in g)} |")

    tips = improvements([(kind[did], p, s) for did, p, _, s in items], mc["high_score"])
    out += ["", "## Prompt improvements", "",
            f"Per type with at least {MIN_SIDE} high (score >= {mc['high_score']}) and {MIN_SIDE} low runs; a feature "
            f"is suggested when high-score prompts have it at least {MIN_GAP:.0%} more often, length when one side's "
            f"median is {LEN_RATIO}x the other's. Correlation, not proof: a harder task also gets a longer brief.",
            "", *(tips or ["- No type has enough high and low runs with a clear feature or length gap."])]

    path = data_dir / "reports" / f"delegations-{date.today().isoformat()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8", errors="replace", newline="\n")
    return {"types": len(types), "runs": len(rows),
            "prompts": len(items), "clusters": len({int(x) for x in labels if x >= 0}), "suggestions": len(tips),
            "path": path}


def run_cli(cfg):
    """Counts and the report path only: never prompt text."""
    parse_with_config(cfg)
    score_delegations(cfg["data_dir"])
    try:
        r = build(cfg)
    except EmbedError as e:
        print(f"mozuk forge delegations: {e}", file=sys.stderr)
        return 1
    print("mozuk forge delegations: " + " ".join(f"{k}={v}" for k, v in r.items() if k != "path"))
    print(f"mozuk forge delegations: wrote {r['path']}")
    return 0
