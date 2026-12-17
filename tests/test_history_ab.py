"""The Phase 4b keep rule: exact McNemar, a per-session sign test, a session bootstrap on MRR. Numbers only."""
import pytest

from mozuk import history_ab as ab


def test_mcnemar_is_exact_and_two_sided():
    a = [1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 1]
    b = [1, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1]
    assert ab.mcnemar(a, b) == (1, 8, 2 * (1 + 9) / 2 ** 9)  # 1 against 8 discordant: p = 20/512
    assert ab.mcnemar([1, 0], [1, 0]) == (0, 0, 1.0)  # no discordant pair says nothing


def test_one_session_with_many_questions_counts_once():
    a, b = [0] * 6, [1] * 6
    assert ab.mcnemar(a, b)[2] < 0.05  # six questions flip
    assert ab.sign_by_cluster(a, b, ["s"] * 6) == (0, 1, 1.0)  # but they are one session: no evidence
    assert ab.sign_by_cluster(a, b, list("abcdef"))[2] < 0.05


def test_bootstrap_interval_and_seed():
    gain = ab.boot_mrr([0.0] * 30, [0.5] * 30, list(range(30)), n=500)
    assert gain == (0.5, 0.5, 0.5)
    mixed = ab.boot_mrr([0.5, 0.0] * 20, [0.0, 0.5] * 20, list(range(40)), n=500)
    assert mixed[0] == 0.0 and mixed[1] < 0 < mixed[2]
    assert mixed == ab.boot_mrr([0.5, 0.0] * 20, [0.0, 0.5] * 20, list(range(40)), n=500)  # same seed, same answer
    assert ab.boot_mrr([], [], []) == (0.0, 0.0, 0.0)


def test_verdict_applies_every_part_of_the_keep_rule():
    n = 40
    base = {"answer": [0] * n, "rr": [0.0] * n, "secs": [0.1] * n}
    better = {"answer": [1] * 12 + [0] * 28, "rr": [1.0] * 12 + [0.0] * 28, "secs": [0.2] * n}
    v = ab.verdict(base, better, list(range(n)), insample_ok=True, n=500)
    assert v["rule_a"] and v["rule_b"] and v["keep"] and v["answer"] == [0, 12] and v["flips"] == [0, 12]
    assert not ab.verdict(base, {**better, "secs": [1.5] * n}, list(range(n)), insample_ok=True, n=500)["keep"]  # too slow
    unmeasured = ab.verdict(base, better, list(range(n)), n=500)  # in-sample not run: never a pass
    assert unmeasured["insample"] == "NOT MEASURED" and not unmeasured["keep"]
    assert not ab.verdict(base, better, list(range(n)), insample_ok=False, n=500)["keep"]  # in-sample regressed
    # MRR up with a clear interval and no answer drop: rule b alone keeps it
    rank_only = {"answer": [0] * n, "rr": [0.5] * n, "secs": [0.1] * n}
    v = ab.verdict(base, rank_only, list(range(n)), insample_ok=True, n=500)
    assert not v["rule_a"] and v["rule_b"] and v["keep"]
    # MRR up but answers down: not kept
    base2 = {"answer": [1] * 5 + [0] * 35, "rr": [0.0] * n, "secs": [0.1] * n}
    assert not ab.verdict(base2, rank_only, list(range(n)), n=500)["keep"]
    assert not ab.verdict(base, base, list(range(n)), n=500)["keep"]  # no change, nothing to keep
    assert ab.p95(list(range(1, 101))) == 95


def test_dev_runner_reports_numbers_only():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).parent.parent / "scripts" / "ab_dev.py"
    if not path.exists():
        pytest.skip("scripts/ab_dev.py is lab-only, not in the public tree")
    spec = importlib.util.spec_from_file_location("ab_dev", path)
    dev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dev)

    def rec(i, lang, gold_lang, hit, ans, **kw):
        return {"id": f"D{i}", "cluster": f"s{i // 2}", "lang": lang, "type": "vague", "src": "claude-ai", "rank": 1 if hit else 0,
                "rr": float(hit), "hit3": hit, "answer": ans, "secs": 0.1, "tokens": 500, "rank_kw": hit, "rank_vec": 0,
                "rank_old": hit, "kw_terms": 2, "latin_rewritten": 0, "gold_lang": gold_lang, "gold_hidden": 0.0, **kw}
    base = [rec(1, "en", "en", 1, 1), rec(2, "bg", "en", 0, 0), rec(3, "bglat", "bg", 1, 0), rec(4, "bg", "en", 0, 0, rank=12)]
    text = "\n".join(dev.lang_report(base) + dev.summary(base))
    assert "cross=cross: n=2 hit3=0" in text and "cross=same: n=2 hit3=2" in text
    assert '"in no list": 1' in text and '"ranked 11+": 1' in text
    assert 'answer not in the output: {"en": 0, "bg": 0, "bglat": 1}' in text
    new = [{**r, "answer": 1, "rr": 1.0, "hit3": 1} for r in base]
    out = dev.compare(base, new)
    assert '"insample": "NOT MEASURED"' in out[0] and '"keep": false' in out[0]  # an unrun check never passes
    assert '"insample": "REGRESSED"' in dev.compare(base, new, insample_ok=False)[0]
    assert out[0].startswith("all: ") and '"answer": [1, 4]' in out[0] and "lang=bg n=2: answer 0 to 2" in "\n".join(out)
