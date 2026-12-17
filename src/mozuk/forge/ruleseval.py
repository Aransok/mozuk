# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rules search eval (F29): hit@1, hit@3 and MRR of playbook.search (kinds skill and agent, one hit per
file) on a private query set, and a grid over the keyword weight `rules_w_fts` with the vector weight at 1.0.

Usage: python -m mozuk.forge.ruleseval --queryset PATH --data-dir DIR
Query set JSON: [{"task": "...", "expected": ["skill-or-agent-name", ...]}, ...]. It holds real request wording,
so keep it under <data_dir>/eval, never in git. Prints metrics only, never task text.
"""
import argparse
import json
import random
from pathlib import Path

from ..config import load_config
from . import playbook
from .embed import cached

GRID = (0.0, 0.25, 0.5, 0.75, 1.0, 1.5)
KINDS = ("skill", "agent")
SEED = 14
TUNE_SHARE = 0.6


def hit_name(path: str) -> str:
    """Skill name is its folder, agent name its file stem."""
    parts = path.split("/")
    return parts[-2] if parts[-1] == "SKILL.md" else parts[-1].removesuffix(".md")


def split(items, seed=SEED):
    """Fixed seeded shuffle: TUNE_SHARE to tune, the rest held out."""
    order = list(items)
    random.Random(seed).shuffle(order)
    n = round(len(order) * TUNE_SHARE)
    return order[:n], order[n:]


def evaluate(cfg, items, emb) -> dict:
    hit1 = hit3 = rr = 0
    for it in items:
        names = [hit_name(h["path"]) for h in playbook.search(cfg, it["task"], emb, KINDS)]
        rank = next((n + 1 for n, x in enumerate(names) if x in it["expected"]), None)
        hit1 += rank == 1
        hit3 += bool(rank and rank <= 3)
        rr += 1 / rank if rank else 0
    n = len(items)
    return {"n": n, "hit1": hit1, "hit3": hit3, "mrr": rr / n if n else 0.0}


def grid(cfg, tune, held, emb, weights=GRID) -> list[dict]:
    return [{"w_fts": w, "tune": evaluate(dict(cfg, rules_w_fts=w), tune, emb),
             "held": evaluate(dict(cfg, rules_w_fts=w), held, emb)} for w in weights]


def best(rows) -> dict:
    """Best on tune by MRR, then hit@1, then hit@3; ties go to the lower weight."""
    return max(rows, key=lambda r: (r["tune"]["mrr"], r["tune"]["hit1"], r["tune"]["hit3"], -r["w_fts"]))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m mozuk.forge.ruleseval")
    ap.add_argument("--queryset", required=True)
    ap.add_argument("--data-dir", required=True)
    a = ap.parse_args(argv)
    cfg = dict(load_config(), data_dir=Path(a.data_dir))
    items = json.loads(Path(a.queryset).read_text("utf-8"))
    emb = cached(cfg)
    print("index:", playbook.index(cfg, emb))
    tune, held = split(items)
    rows = grid(cfg, tune, held, emb)
    print(f"tune n={len(tune)}, held-out n={len(held)}")
    print("w_fts | tune hit@1 hit@3 MRR   | held hit@1 hit@3 MRR")
    for r in rows:
        t, h = r["tune"], r["held"]
        print(f"{r['w_fts']:5.2f} | {t['hit1']:5d} {t['hit3']:5d} {t['mrr']:.3f} | {h['hit1']:5d} {h['hit3']:5d} {h['mrr']:.3f}")
    print("best on tune: w_fts =", best(rows)["w_fts"])
    return rows


if __name__ == "__main__":
    main()
