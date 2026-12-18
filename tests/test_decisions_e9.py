"""E9 (specs/e9-decisions.md): language-agnostic decision detection behind [decisions] detector, off by default."""
import hashlib

import numpy as np
import pytest

from mozuk import decisions as d
from mozuk.forge.embed import EmbedError
from test_decisions_miner import ROWS

A, U = "assistant", "user"
YES, NO = np.array([1.0, 0.0]), np.array([0.0, 1.0])
DECIDE = "Vamos a usar SQLite para todo."  # Spanish: no regex knows it
STATUS = "Los tests pasan ahora."


class FakeEmb:
    """Examples from E9_YES and DECIDE point one way, everything else the other; counts calls."""

    def __init__(self):
        self.calls = 0

    def embed_docs(self, texts):
        self.calls += 1
        return np.stack([YES if t in d.E9_YES or t == DECIDE else NO for t in texts])


class DownEmb:
    def embed_docs(self, texts):
        raise EmbedError("Ollama not reachable")


def _msgs(turns):
    return [{"line": i, "role": r, "text": t} for i, (r, t) in enumerate(turns, 1)]


def _all():
    return repr([d.mine_doc(src, _msgs(turns)) for _, src, _, turns in ROWS])


def test_r1_default_is_byte_identical_and_never_embeds():
    # sha256 of the rules output on the miner fixtures, taken from the code before E9 (branch next, 2026-12-15)
    assert hashlib.sha256(_all().encode()).hexdigest() == \
        "de786e85ef7381093780bff8758b9f581cfb0ff9e2db462b61b253bf7a7cedb3"
    assert d.detector({}) is None
    assert d.detector({"decisions": {"detector": "rules"}}) is None


def test_r2_flag_builds_e9(monkeypatch, tmp_path):
    monkeypatch.setattr("mozuk.forge.embed.cached", lambda cfg: FakeEmb())
    det = d.detector({"data_dir": tmp_path, "decisions": {"detector": "e9", "e9_threshold": 0.5}})
    assert isinstance(det, d.E9) and det.threshold == 0.5


def test_r3_classifier_any_language():
    det = d.E9(FakeEmb(), threshold=0.5)
    got = d.mine_doc("code", _msgs([(U, f"{DECIDE} {STATUS}"), (A, "Vamos a usar SQLite?")]), det)
    assert [(g[1], g[2], g[3]) for g in got] == [(U, "e9", DECIDE)]  # status and the question never fire
    assert d.mine_doc("code", _msgs([(U, DECIDE)])) == []  # the rules miss it


def test_r4_approvals_same_in_both_modes():
    turns = [(A, "Questions: 1. Turn the router hook off? (y/n) 2. Exclude scripted sessions? (y/n)"), (U, "1. y")]
    rules = [g for g in d.mine_doc("code", _msgs(turns)) if g[3].startswith("Approved")]
    e9 = [g for g in d.mine_doc("code", _msgs(turns), d.E9(FakeEmb(), 0.5)) if g[3].startswith("Approved")]
    assert rules == e9 and len(rules) == 1


@pytest.mark.parametrize("row", ROWS, ids=[str(r[0]) for r in ROWS])
def test_r5_embedder_down_falls_back_to_rules(row):
    _, src, _, turns = row
    assert d.mine_doc(src, _msgs(turns), d.E9(DownEmb())) == d.mine_doc(src, _msgs(turns))
