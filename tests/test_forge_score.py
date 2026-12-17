import json
import sqlite3

import pytest
from mozuk.config import FORGE_WEIGHTS, forge_weights
from mozuk.forge.parse import SCHEMA, brain_path
from mozuk.forge.score import score_delegations, score_sessions


def _brain(tmp_path, sessions=(), signals=(), corrections=(), delegations=()):
    tmp_path.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(brain_path(tmp_path))
    conn.executescript(SCHEMA)
    for sid in sessions:
        conn.execute("INSERT INTO session(session_id, archive_path, project) VALUES(?,?,?)", (sid, sid, "p"))
    conn.executemany("INSERT INTO outcome_signal(session_id, kind) VALUES(?,?)", signals)
    conn.executemany("INSERT INTO correction(session_id) VALUES(?)", [(s,) for s in corrections])
    for d in delegations:  # (session, agent_type, report_use, tokens, duration)
        conn.execute("INSERT INTO delegation(session_id, agent_type, report_use, tokens_in, tokens_out, duration_s)"
                     " VALUES(?,?,?,?,0,?)", d)
    conn.commit()
    conn.close()
    return tmp_path


def _scores(data):
    conn = sqlite3.connect(brain_path(data))
    try:
        return {r[0]: (r[1], json.loads(r[2]), r[3]) for r in conn.execute("SELECT * FROM session_score")}
    finally:
        conn.close()


def _one(tmp_path, signals=(), n_corr=0, weights=None):
    data = _brain(tmp_path, ["s"], [("s", k) for k in signals], ["s"] * n_corr)
    score_sessions(data, weights)
    return _scores(data)["s"]


@pytest.mark.parametrize("signals,n_corr,expect", [
    ((), 0, 0.5),
    (("commit",), 0, 0.7),
    (("tests_passed",), 0, 0.7),
    (("commit", "tests_passed"), 0, 0.7),  # once, not both
    ((), 1, 0.3),
    ((), 2, 0.1),
    ((), 5, 0.1),  # capped at -0.4
    (("rollback",), 0, 0.2),
    (("abandoned",), 0, 0.3),
    (("error_loop",), 0, 0.4),
])
def test_each_weight_moves_the_score_as_written(tmp_path, signals, n_corr, expect):
    assert _one(tmp_path, signals, n_corr)[0] == pytest.approx(expect)


def test_clean_finish_is_recorded_but_never_moves_the_score(tmp_path):
    score, breakdown, _ = _one(tmp_path / "a", ("clean_finish",))
    assert score == 0.5 and breakdown["clean_finish"] == 0.0
    assert _one(tmp_path / "b", ("commit", "clean_finish"))[0] == pytest.approx(0.7)


def test_clamp_at_both_ends(tmp_path):
    assert _one(tmp_path / "lo", ("rollback", "abandoned", "error_loop"), 5)[0] == 0.0  # 0.5-.3-.2-.1-.4
    assert _one(tmp_path / "hi", ("commit",), weights={**FORGE_WEIGHTS, "commit_or_tests": 0.9})[0] == 1.0


def test_breakdown_sums_to_score_minus_start_before_clamping(tmp_path):
    score, b, _ = _one(tmp_path, ("commit", "rollback", "error_loop"), 1)
    assert sum(b.values()) == pytest.approx(0.2 - 0.3 - 0.1 - 0.2)
    assert score == pytest.approx(0.5 + sum(b.values()))


def test_weights_come_from_config_and_version_changes(tmp_path):
    w = {**FORGE_WEIGHTS, "rollback": -0.1}
    score, _, ver = _one(tmp_path / "a", ("rollback",), weights=w)
    assert score == pytest.approx(0.4)
    assert ver != _one(tmp_path / "b", ("rollback",))[2]


def test_forge_weights_merge_defaults_with_config_section():
    w = forge_weights({"forge": {"weights": {"rollback": -0.5}}})
    assert w["rollback"] == -0.5 and w["commit_or_tests"] == 0.2
    assert forge_weights({}) == FORGE_WEIGHTS


def test_score_sessions_is_idempotent_and_scores_every_session(tmp_path):
    data = _brain(tmp_path, ["a", "b"], [("a", "commit")])
    assert score_sessions(data) == {"sessions": 2}
    first = _scores(data)
    score_sessions(data)
    assert _scores(data) == first and first["a"][0] == pytest.approx(0.7) and first["b"][0] == 0.5


# ---- F13

def _dscores(data):
    conn = sqlite3.connect(brain_path(data))
    try:
        return [(r[0], r[1]) for r in conn.execute(
            "SELECT d.agent_type, d.score FROM delegation_score d ORDER BY delegation_id")]
    finally:
        conn.close()


def test_delegation_report_use_weights_and_unknown_excluded(tmp_path):
    data = _brain(tmp_path, delegations=[("s", "a", "as_is", 100, 10), ("s", "a", "redone", 100, 10),
                                         ("s", "a", "corrected", 100, 10), ("s", "a", "unknown", 100, 10)])
    assert score_delegations(data) == {"scored": 3, "excluded": 1}
    assert [s for _, s in _dscores(data)] == [pytest.approx(0.8), pytest.approx(0.2), pytest.approx(0.3)]


def test_delegation_tokens_and_duration_against_same_agent_type_median(tmp_path):
    # type x: tokens 10, 100, 100 (median 100) durations 1, 10, 10 (median 10): first is cheaper on both
    # type y: one row, equals its own median, no adjustment; a much costlier run in x: 300 > 2*100
    data = _brain(tmp_path, delegations=[("s", "x", "as_is", 10, 1), ("s", "x", "as_is", 100, 10),
                                         ("s", "x", "as_is", 300, 30), ("s", "y", "as_is", 5000, 500)])
    score_delegations(data)
    assert [s for _, s in _dscores(data)] == [pytest.approx(0.9), pytest.approx(0.8),
                                              pytest.approx(0.7), pytest.approx(0.8)]


def test_delegation_unknown_rows_do_not_shift_the_median_and_counts_are_stored(tmp_path):
    data = _brain(tmp_path, delegations=[("s", "x", "as_is", 100, 10), ("s", "x", "unknown", 1, 1),
                                         ("s", "x", "unknown", 1, 1)])
    assert score_delegations(data) == {"scored": 1, "excluded": 2}
    conn = sqlite3.connect(brain_path(data))
    meta = dict(conn.execute("SELECT key, value FROM meta WHERE key LIKE 'delegations_%'"))
    conn.close()
    assert meta == {"delegations_scored": "1", "delegations_excluded": "2"}
    assert _dscores(data) == [("x", pytest.approx(0.8))]


def test_delegation_clamp(tmp_path):
    data = _brain(tmp_path, delegations=[("s", "x", "as_is", 1, 1)])
    score_delegations(data, {**FORGE_WEIGHTS, "report_as_is": 0.9})
    assert _dscores(data) == [("x", 1.0)]
