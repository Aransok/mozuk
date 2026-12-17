# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge weight tuning (F14, T8): fit the F12 session weights on 14 labelled sessions, check on the other 6.

ADVISORY only: the result goes to <data_dir>/eval/weights_recommendation.json. Nothing here touches
the config defaults, the user config file or the live weights. Labels may be Haiku's (source auto): the judge state says so.
Feedback months (F38) join the fit once there are 3: each counts as feedback_weight labels.
"""
import json
import random
from collections import Counter, defaultdict

from mozuk.config import FORGE_WEIGHTS
from mozuk.forge import feedback as F
from mozuk.forge.label import _brain, eval_path, judge_state, labelled_scores, labels_path
from mozuk.forge.score import _clamp, session_breakdown

MIN_LABELS = 20
FIT_SHARE = 0.7  # 14 of 20
STEPS = (-0.5, -0.25, 0.0, 0.25, 0.5)  # F38 cap: each weight stays within +/-50% of its default
PASSES = 3
KEYS = tuple(k for k in ("start", "commit_or_tests", "correction", "correction_cap", "rollback", "abandoned",
                         "error_loop") if FORGE_WEIGHTS[k])  # session keys; clean_finish is 0 (no band)


def _ranks(v):
    """Average ranks (ties share the mean of their positions), 1-based."""
    order = sorted(range(len(v)), key=lambda i: v[i])
    r, i = [0.0] * len(v), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def spearman(a, b):
    """Pearson correlation of the average ranks; None when either side is constant or too short."""
    if len(a) != len(b) or len(a) < 2:
        return None
    ra, rb = _ranks(a), _ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va, vb = sum((x - ma) ** 2 for x in ra), sum((y - mb) ** 2 for y in rb)
    return round(cov / (va * vb) ** 0.5, 6) if va and vb else None


def _features(brain_dir, ids):
    """{session_id: (signal set, correction count)} read from the brain."""
    conn = _brain(brain_dir)
    try:
        sigs, cors = defaultdict(set), Counter()
        for sid, kind in conn.execute("SELECT session_id, kind FROM outcome_signal"):
            sigs[sid].add(kind)
        for sid, n in conn.execute("SELECT session_id, COUNT(*) FROM correction GROUP BY session_id"):
            cors[sid] = n
    finally:
        conn.close()
    return {sid: (sigs[sid], cors[sid]) for sid in ids}


def _score(w, signals, n_corrections):
    return _clamp(w["start"] + sum(session_breakdown(signals, n_corrections, w).values()))


def _corr(w, feats, rows):
    return spearman([_score(w, *feats[sid]) for sid, *_ in rows], [r[1] for r in rows])


def objective(w, feats, rows, months=(), weight=F.FEEDBACK_WEIGHT):
    """Label Spearman, averaged with the feedback months (+1 agree, 0 neutral, -1 disagree), each month
    counting as `weight` labels."""
    c = _corr(w, feats, rows)
    if c is None or not months:
        return c
    said = sum(F.VALUE[F.month_verdict(m, lambda sigs, n, _: _score(w, sigs, n))] for m in months)
    return (len(rows) * c + weight * said) / (len(rows) + weight * len(months))


def fit(feats, rows, months=(), weight=F.FEEDBACK_WEIGHT):
    """Coordinate search over a grid of +/-50% around the defaults; a move needs a strictly better Spearman."""
    w = dict(FORGE_WEIGHTS)
    best = objective(w, feats, rows, months, weight)
    for _ in range(PASSES):
        moved = False
        for k in KEYS:
            for step in STEPS:
                cand = {**w, k: round(FORGE_WEIGHTS[k] * (1 + step), 6)}
                c = objective(cand, feats, rows, months, weight)
                if c is not None and (best is None or c > best + 1e-9):
                    w, best, moved = cand, c, True
        if not moved:
            break
    return w


def tune(brain_dir, cfg, seed=0):
    """Returns the recommendation dict, or {"status": "too_few_labels", "n": n}. Writes nothing itself."""
    rows = labelled_scores(brain_dir, labels_path(cfg["data_dir"]), with_source=True)
    if len(rows) < MIN_LABELS:
        return {"status": "too_few_labels", "n": len(rows), "need": MIN_LABELS}
    rows = sorted(rows)
    random.Random(seed).shuffle(rows)
    k = round(len(rows) * FIT_SHARE)
    train, held = [r[:3] for r in rows[:k]], [r[:3] for r in rows[k:]]
    feats = _features(brain_dir, [r[0] for r in rows])
    months = F.constraints(brain_dir, F.read_feedback(F.lab_repo(cfg))[0])
    weight = cfg.get("forge", {}).get("feedback_weight", F.FEEDBACK_WEIGHT)
    used = len(months) >= F.MIN_MONTHS
    w = fit(feats, train, months if used else (), weight)
    return {
        "status": "ok", "advisory": True, "provisional": True, "judge_state": judge_state(cfg), "seed": seed,
        "n": {"total": len(rows), "fit": len(train), "heldout": len(held)},
        "label_sources": dict(Counter(r[3] for r in rows)),
        "feedback": {"months": len(months), "used_in_fit": used, "weight": weight,
                     "verdicts": {m[0]: F.month_verdict(m) for m in months}},
        "weights": {k: w[k] for k in KEYS}, "defaults": {k: FORGE_WEIGHTS[k] for k in KEYS},
        "spearman": {
            "fit": {"fitted": _corr(w, feats, train), "defaults": _corr(FORGE_WEIGHTS, feats, train)},
            "heldout": {"fitted": _corr(w, feats, held), "defaults": _corr(FORGE_WEIGHTS, feats, held)}},
    }


def run_tune(cfg, seed=0, out=print):
    from mozuk.forge.score import score_sessions
    score_sessions(cfg["data_dir"])
    pulled = F.sync(cfg)
    if pulled:
        out(f"mozuk forge tune: {pulled}")
    rec = tune(cfg["data_dir"], cfg, seed)
    if rec["status"] != "ok":
        out(f"mozuk forge tune: only {rec['n']} labelled sessions, need {rec['need']}; nothing written")
        return 1
    p = eval_path(cfg["data_dir"], "weights_recommendation.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    s, n = rec["spearman"], rec["n"]
    out(f"mozuk forge tune: advisory, provisional, judge={rec['judge_state']} labels={rec['label_sources']}")
    out(f"  fit {n['fit']}: fitted={s['fit']['fitted']} defaults={s['fit']['defaults']}")
    out(f"  held-out {n['heldout']}: fitted={s['heldout']['fitted']} defaults={s['heldout']['defaults']}")
    fb = rec["feedback"]
    out(f"  feedback months {fb['months']}: {'used in the fit' if fb['used_in_fit'] else 'advisory only, need 3'}")
    out("  weights recommendation written; live weights unchanged")
    return 0
