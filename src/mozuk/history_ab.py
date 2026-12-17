# SPDX-License-Identifier: AGPL-3.0-or-later
"""Paired comparison of two search variants on one question set: the Phase 4b keep rule.

Inputs are per-question lists in the same order: answered (0/1), reciprocal rank of the gold session, and the cluster
(session) a question came from. Questions written from one session are correlated, so the bootstrap resamples whole
sessions and the clustered sign test counts a session once. Numbers only: no question text passes through here.
"""
import math
import random
from collections import defaultdict

RESAMPLES = 10_000
P95_LIMIT = 1.0  # seconds a change may add to p95 search latency


def _two_sided(lo, n):
    """Exact two-sided binomial p for the smaller count `lo` of n at p = 0.5."""
    return min(1.0, 2 * sum(math.comb(n, k) for k in range(lo + 1)) / 2 ** n) if n else 1.0


def mcnemar(a, b):
    """(only a right, only b right, exact two-sided p) for paired 0/1 lists."""
    a_only = sum(1 for x, y in zip(a, b) if x and not y)
    b_only = sum(1 for x, y in zip(a, b) if y and not x)
    return a_only, b_only, _two_sided(min(a_only, b_only), a_only + b_only)


def sign_by_cluster(a, b, clusters):
    """McNemar's question with each session counted once: (sessions worse, sessions better, exact p). A session is
    better when its questions gain more than they lose."""
    net = defaultdict(int)
    for x, y, c in zip(a, b, clusters):
        net[c] += int(bool(y)) - int(bool(x))
    worse, better = sum(v < 0 for v in net.values()), sum(v > 0 for v in net.values())
    return worse, better, _two_sided(min(worse, better), worse + better)


def boot_mrr(a_rr, b_rr, clusters, n=RESAMPLES, seed=0):
    """(mean b - a, lower, upper): the 95% interval of the MRR difference from `n` resamples of whole sessions."""
    groups = defaultdict(list)
    for x, y, c in zip(a_rr, b_rr, clusters):
        groups[c].append(y - x)
    sums = [(sum(v), len(v)) for v in groups.values()]
    if not sums:
        return 0.0, 0.0, 0.0
    rnd, m, out = random.Random(seed), len(sums), []
    for _ in range(n):
        tot = cnt = 0
        for _ in range(m):
            s, k = sums[rnd.randrange(m)]
            tot += s
            cnt += k
        out.append(tot / cnt)
    out.sort()
    mean = sum(s for s, _ in sums) / sum(k for _, k in sums)
    return round(mean, 4), round(out[int(0.025 * n)], 4), round(out[min(n - 1, int(0.975 * n))], 4)


def p95(xs):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, math.ceil(0.95 * len(xs)) - 1)] if xs else 0.0


def verdict(base, new, clusters, insample_ok=None, n=RESAMPLES, seed=0):
    """base and new: {"answer": [0/1], "rr": [float], "secs": [float]}. Keep when the change adds under P95_LIMIT
    seconds at p95, does not regress the in-sample set, and either (a) the answer gain is significant (the larger
    of the per-question McNemar p and the per-session sign test p is under 0.05), or (b) the MRR interval is fully
    above 0 and answer@5 does not drop.
    insample_ok: True or False from a measured in-sample run; None (not measured) reports "NOT MEASURED" and blocks
    the keep, so an unmeasured check can never count as passed."""
    a_only, b_only, p_q = mcnemar(base["answer"], new["answer"])
    worse, better, p_c = sign_by_cluster(base["answer"], new["answer"], clusters)
    diff, lo, hi = boot_mrr(base["rr"], new["rr"], clusters, n, seed)
    added = p95(new["secs"]) - p95(base["secs"])
    gain = sum(new["answer"]) - sum(base["answer"])
    rule_a = gain > 0 and max(p_q, p_c) < 0.05
    rule_b = lo > 0 and gain >= 0
    fast = added < P95_LIMIT
    return {"answer": [sum(base["answer"]), sum(new["answer"])], "flips": [a_only, b_only], "p_mcnemar": round(p_q, 4),
            "sessions": [worse, better], "p_sessions": round(p_c, 4), "mrr_diff": diff, "mrr_ci": [lo, hi],
            "p95_added": round(added, 3), "rule_a": rule_a, "rule_b": rule_b, "fast": fast,
            "insample": "NOT MEASURED" if insample_ok is None else ("ok" if insample_ok else "REGRESSED"),
            "keep": bool((rule_a or rule_b) and fast and insample_ok is True)}
