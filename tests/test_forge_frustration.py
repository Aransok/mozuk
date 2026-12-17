"""specs/frustration.md R4 (Haiku for unclear cases), R7 (incidents), R8 (report section), R9 (calibration marks).
Fake runners only: no real Claude call."""
import json
import sqlite3
from datetime import datetime, timezone

import pytest

from mozuk import cli
from mozuk.forge import approve as ap
from mozuk.forge import calibrate, draft, lexicon
from mozuk.forge import report as R
from mozuk.forge.judgecheck import FRUSTRATION_PROMPT
from mozuk.forge.parse import SCHEMA, brain_path
from mozuk.forge.score import _TABLES as SCORE_TABLES
from mozuk.forge.score import review_unclear, score_sessions
from test_forge_approve import RULE, SKILL, world  # noqa: F401  (world: brain, patterns 1 and 2, temp playbook)
from test_forge_draft import fake_secret
from test_forge_report import make_brain

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
# (line, text, is_correction): what the lexicon makes of each is in the comment
MESSAGES = [(1, "build a page", 0),                  # 0, no row
            (3, "PLEASE USE TABS INSTEAD", 1),       # 1, unclear: phrase correction, caps, no lexicon hit
            (5, "damn", 1),                          # 3, unclear: swear with no target
            (7, "that idiot reviewer broke the build again", 0),  # 6, unclear, but not a flagged correction (R10)
            (9, "you idiot", 0),                     # 10, an incident
            (11, "no, use tabs", 1)]                 # 2


def _q(data, sql, *a):
    conn = sqlite3.connect(brain_path(data))
    try:
        return conn.execute(sql, a).fetchall()
    finally:
        conn.close()


@pytest.fixture
def brain(tmp_path):
    """Session s1 (human, 2026-11) with MESSAGES, scripted session s2 with one insult. No archive files."""
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(brain_path(data))
    conn.executescript(SCHEMA + SCORE_TABLES)
    for sid, auto in (("s1", 0), ("s2", 1)):
        conn.execute("INSERT INTO session(session_id, archive_path, started, automation) VALUES(?,?,?,?)",
                     (sid, f"p/{sid}.zst", "2026-11-03T10:00:00Z", auto))
    for line, text, cor in MESSAGES:
        conn.execute("INSERT INTO request(session_id, archive_path, line, text, is_correction) VALUES('s1','p/s1.zst',?,?,?)",
                     (line, text, cor))
    conn.execute("INSERT INTO request(session_id, archive_path, line, text, is_correction) "
                 "VALUES('s2','p/s2.zst',2,'you idiot',0)")
    conn.commit()
    conn.close()
    score_sessions(data)
    return data


def _scores(data, path="p/s1.zst"):
    return {ln: (s, u) for ln, s, u in _q(data, "SELECT line, score, unconfirmed FROM correction_score "
                                              "WHERE archive_path=?", path)}


# ---- R4

def test_haiku_only_for_unclear_flagged_corrections_within_the_budget(brain):
    assert _scores(brain) == {3: (1, 1), 5: (3, 1), 7: (6, 1), 9: (10, 0), 11: (2, 0)}
    asked, calls = [], {"haiku": 0}

    def runner(p):
        asked.append(p)
        return '{"frustrated": false}' if "TABS" in p else '{"frustrated": true}'
    assert review_unclear(brain, runner, calls, 10) == 2
    assert calls["haiku"] == 2 and all(p.startswith(FRUSTRATION_PROMPT) for p in asked)
    assert not any("reviewer" in p for p in asked)  # an unclear message that is not a flagged correction stays local
    got = _scores(brain)
    # requirement change 2026-12-04 (R4b): not frustrated gives min(lexicon score, 3), no longer 0
    assert got[3] == (1, 0) and got[5] == (3, 0) and got[7] == (6, 1)
    score_sessions(brain)  # answers survive the rebuild: nothing is asked again
    assert _scores(brain) == got
    assert review_unclear(brain, runner, calls, 10) == 0 and calls["haiku"] == 2


def test_haiku_respects_the_call_limit(brain):
    calls = {"haiku": 9}
    assert review_unclear(brain, lambda p: '{"frustrated": true}', calls, 10) == 1 and calls["haiku"] == 10
    assert sorted(u for s, u in _scores(brain).values()).count(1) == 2  # one answered, two still open


@pytest.mark.parametrize("answer", ["yes", '{"frustrated": "maybe"}', RuntimeError("down")])
def test_no_answer_keeps_the_lexicon_score_and_marks_unconfirmed(brain, answer):
    def runner(p):
        if isinstance(answer, Exception):
            raise answer
        return answer
    before = _scores(brain)
    calls = {"haiku": 0}
    review_unclear(brain, runner, calls, 10)
    assert calls["haiku"] == 2 and _scores(brain) == before


def test_haiku_text_is_scrubbed(brain):
    secret = fake_secret()
    conn = sqlite3.connect(brain_path(brain))
    conn.execute("UPDATE request SET text=? WHERE line=3", (f"PLEASE USE TABS INSTEAD {secret}",))
    conn.commit()
    conn.close()
    score_sessions(brain)
    asked = []
    review_unclear(brain, lambda p: asked.append(p) or '{"frustrated": true}', {"haiku": 0}, 10)
    assert asked and not any(secret in p for p in asked)


def test_draft_run_counts_haiku_reviews_in_its_limit(brain):
    calls = []
    rep = draft.run_draft({"data_dir": brain, "forge": {"draft": {"max_haiku_calls": 1}}},
                          runner=lambda p: calls.append(p) or '{"frustrated": true}', needles=set(), now=T0,
                          leaks=lambda items: set())
    assert rep["haiku_calls"] == 1 and rep["haiku_limit"] and rep["reviewed"] == 1 and len(calls) == 1
    assert rep["incidents"] == []  # the limit was spent: the incident waits for the next run
    rep = draft.run_draft({"data_dir": brain, "forge": {"draft": {"offline_only": True}}}, runner=calls.append,
                          local=lambda p: "x", needles=set(), now=T0, leaks=lambda items: set())
    assert rep["reviewed"] == 0 and len(calls) == 1  # offline: nothing leaves the machine


# ---- R7

INCIDENT = "you idiot, the build broke again"
BLAME = {"tools": ["Bash", "Edit"], "skills": [], "subagents": [], "mcp_servers": [], "model": "claude-haiku-4-5"}


def _incident(world, line=7, score=10, sid="s1"):  # noqa: F811
    conn = sqlite3.connect(brain_path(world["data_dir"]))
    conn.execute("INSERT INTO request(session_id, archive_path, line, text, is_correction) VALUES(?,?,?,?,1)",
                 (sid, f"p/{sid}.zst", line, INCIDENT))
    conn.execute("INSERT INTO correction_score VALUES(?,?,?,?,?,0,?)", (f"p/{sid}.zst", line, sid, score,
                 json.dumps(["insult:idiot=10"]), json.dumps(BLAME)))
    conn.commit()
    conn.close()


def fixer(calls, fix="rule"):
    """Fake drafter: the incident prompt gets a fix of the given kind, patterns are classified as skills."""
    def run(p):
        calls.append(p)
        if p.startswith(draft.INCIDENT_PROMPT):
            n = sum(c.startswith(draft.INCIDENT_PROMPT) for c in calls)
            if fix == "skill":
                return SKILL.format(n=f"fix-{n}").replace("---\nWrite", "fix: skill\n---\nWrite", 1)
            return RULE.format(n=f"fix-{n}").replace("---\nAnswer", f"fix: {fix}\n---\nAnswer", 1)
        if p.startswith(draft.CLASSIFY_PROMPT):
            return "skill"
        return SKILL.format(n=f"demo-{len(calls)}")
    return run


def test_incident_is_drafted_before_patterns_and_approves_as_a_rule(world):  # noqa: F811
    _incident(world)
    _incident(world, line=8, score=8)  # below 9: not an incident
    calls = []
    rep = draft.run_draft(world, runner=fixer(calls, "avoid-line"), needles=set(), now=T0, leaks=lambda items: set())
    assert calls[0].startswith(draft.INCIDENT_PROMPT) and sum(p.startswith(draft.INCIDENT_PROMPT) for p in calls) == 1
    assert rep["incidents"] == [("p/s1.zst:7", "forge-fix-1")] and rep["drafted"]  # patterns still drafted after it
    packet = calls[0]
    assert "you idiot" in packet and "Bash, Edit" in packet and "claude-haiku-4-5" in packet
    row = next(r for r in draft.ledger(world["data_dir"]) if r.get("incident"))
    assert row["kind"] == "draft" and row["type"] == "rule" and row["name"] == "forge-fix-1"
    assert ("forge-fix-1", "rule") in [(n, k) for n, k, _, _ in ap.show(world["data_dir"])]
    calls.clear()
    again = draft.run_draft(world, runner=fixer(calls), needles=set(), now=T0, leaks=lambda items: set())
    assert again["incidents"] == [] and not any(p.startswith(draft.INCIDENT_PROMPT) for p in calls)
    assert ap.approve(world, "forge-fix-1")["kind"] == "rule"
    assert (world["pb"] / ".claude" / "rules" / "forge-fix-1.md").is_file()


def test_incident_skill_fix_and_reject(world):  # noqa: F811
    _incident(world)
    rep = draft.run_draft({**world, "forge": {"draft": {"top": 0}}}, runner=fixer([], "skill"), needles=set(), now=T0,
                          leaks=lambda items: set())
    assert rep["incidents"] == [("p/s1.zst:7", "forge-fix-1")]
    meta = json.loads((world["data_dir"] / "forge" / "pending" / "forge-fix-1" / "forge.json").read_text("utf-8"))
    assert meta["incident"] == "p/s1.zst:7" and meta["example_session_ids"] == ["s1"]
    assert ap.reject(world, "forge-fix-1", "not useful") == "skill"
    assert not (world["data_dir"] / "forge" / "pending" / "forge-fix-1").exists()


def test_incident_privacy_gitleaks_and_weekly_cap(world):  # noqa: F811
    _incident(world)
    calls = []
    rep = draft.run_draft({**world, "forge": {"draft": {"top": 0}}}, runner=fixer(calls), needles={"wombat"},
                          now=T0, leaks=lambda items: {0})
    assert rep["incidents"] == [] and rep["incident_blocked"] == 1 and calls == []  # gitleaks flagged: nothing sent
    for i in range(3):
        draft.ledger_add(world["data_dir"], "draft", None, f"forge-x{i}", T0)
    rep = draft.run_draft(world, runner=fixer(calls), needles=set(), now=T0, leaks=lambda items: set())
    assert rep["incidents"] == [] and calls == []  # weekly draft cap reached


def test_incident_from_a_scripted_session_is_ignored(world):  # noqa: F811
    conn = sqlite3.connect(brain_path(world["data_dir"]))
    conn.execute("UPDATE session SET automation=1 WHERE session_id='s1'")
    conn.commit()
    conn.close()
    _incident(world)
    rep = draft.run_draft({**world, "forge": {"draft": {"top": 0}}}, runner=fixer([]), needles=set(), now=T0,
                          leaks=lambda items: set())
    assert rep["incidents"] == []


# ---- R8

def _annoyances(data, rows, ledger=()):
    conn = sqlite3.connect(brain_path(data))
    conn.executescript(SCORE_TABLES)
    if rows:  # a scripted session adds its own automation line to the report
        conn.execute("INSERT INTO session(session_id, archive_path, project, started, automation) "
                     "VALUES('robot-session','robot','C--work-robot','2026-11-12T00:00:00Z',1)")
    conn.executemany("INSERT INTO correction_score VALUES(?,?,?,?,?,0,?)", rows)
    conn.commit()
    conn.close()
    for kind, name, extra in ledger:
        draft.ledger_add(data, kind, None, name, T0, **extra)


def test_top_annoyances_section(tmp_path):
    from test_forge_report import SID
    data = make_brain(tmp_path / "data")
    n1, n3, o1 = SID["n1"], SID["n3"], SID["o1"]
    blame = lambda tools, model: json.dumps({**BLAME, "tools": tools, "model": model})  # noqa: E731
    rows = [(n1, 1, n1, 10, '["insult:idiot=10"]', blame(["Bash", "mcp__secretproj__x"], "claude-haiku-4-5")),
            (n1, 2, n1, 9, '["swear:shit=7", "judgment"]', blame(["Edit"], "my-private-model")),
            (n3, 1, n3, 8, '["swear:damn=7", "bare:after-action"]', blame([], None)),
            (n3, 2, n3, 7, '["reject:wrong=3", "repeat+2"]', None),
            (n3, 3, n3, 4, '["reject:wrong=3", "caps+1"]', None),
            (n3, 4, n3, 3, '["reject:wrong=3"]', None),  # sixth: left out
            (o1, 1, o1, 10, '["insult:idiot=10"]', None),  # October
            ("robot", 1, "robot-session", 10, '["insult:idiot=10"]', None)]  # scripted
    _annoyances(data, rows, [("draft", "forge-a", {"type": "rule", "incident": f"{n1}:1"}),
                             ("approve", "forge-a", {"type": "rule"}),
                             ("draft", "forge-b", {"type": "skill", "incident": f"{n1}:2"}),
                             ("reject", "forge-b", {"type": "skill", "reason": "no"})])
    text, why = R.build_report(data, "2026-11")
    assert why == []
    section = text.split("## Top 5 annoyances and what was done about each\n")[1].split("\n\n")[0].splitlines()
    assert section == [
        "annoyance 1: score 10, topic insult, blamed Bash+mcp, model claude-haiku-4-5, action rule",
        "annoyance 2: score 9, topic judgment, blamed Edit, model unknown, action rejected",
        "annoyance 3: score 8, topic reaction, blamed none, model unknown, action open",
        "annoyance 4: score 7, topic repeat, blamed none, model unknown, action open",
        "annoyance 5: score 4, topic complaint, blamed none, model unknown, action open"]
    for word in ("idiot", "shit", "secretproj", "private", "robot"):
        assert word not in text.lower()


def test_month_without_annoyances_prints_nothing_new(tmp_path):
    data = make_brain(tmp_path / "data")
    _annoyances(data, [])
    from test_forge_report import GOLDEN
    assert R.build_report(data, "2026-11") == (GOLDEN, [])


# ---- R9

def test_calibration_lists_the_ten_highest_and_marks_move_the_entry(brain):
    top = calibrate.top(brain)
    assert [t["score"] for t in top] == [10, 6, 3, 2, 1]  # scripted session left out, highest first
    assert top[0]["entry"] == "idiot" and top[3]["entry"] == "^no" and top[4]["entry"] is None
    assert calibrate.mark(brain, 4, "too-low", T0) == "^no"
    assert calibrate.marks(brain) == [{"date": "2026-12-01", "entry": "^no", "mark": "too-low"}]
    score_sessions(brain)  # old scores are recomputed with the moved entry
    assert _scores(brain)[11][0] == 3
    assert lexicon.score("no, use tabs", (), lexicon.load_lexicon({}, data_dir=brain))[0] == 3  # later scores too
    with pytest.raises(ValueError):
        calibrate.mark(brain, 5, "too-high", T0)  # no lexicon entry behind that score
    with pytest.raises(ValueError):
        calibrate.mark(brain, 1, "much-too-high", T0)


def test_insult_never_moves_below_7_and_right_changes_nothing(brain):
    for _ in range(5):
        calibrate.mark(brain, 1, "too-high", T0)
    calibrate.mark(brain, 1, "right", T0)
    sev = {e["pattern"]: e["severity"] for e in lexicon.load_lexicon({}, data_dir=brain)["entries"]}
    assert sev["idiot"] == 7 and lexicon.load_lexicon({})["entries"] != lexicon.load_lexicon({}, data_dir=brain)["entries"]


def test_cli_calibrate_lists_and_marks(brain, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: {"data_dir": brain})
    assert cli.main(["forge", "calibrate"]) == 0
    out = capsys.readouterr().out
    assert " 1. score 10, entry idiot:" in out and "reviewer" in out  # local only, so the text is shown
    assert cli.main(["forge", "calibrate", "4", "too-low"]) == 0
    assert "marked ^no too-low" in capsys.readouterr().out and _scores(brain)[11][0] == 3


# ---- R4b

def test_not_frustrated_caps_at_3_and_logs_the_disagreement(brain):
    conn = sqlite3.connect(brain_path(brain))
    conn.execute("UPDATE request SET is_correction=1 WHERE line=7")  # the 6 point insult with no clear target
    conn.commit()
    conn.close()
    score_sessions(brain)
    review_unclear(brain, lambda p: '{"frustrated": false}', {"haiku": 0}, 10)
    for _ in range(2):  # as stored, and again after a rebuild
        got = _scores(brain)
        assert got[7] == (3, 0) and got[3] == (1, 0) and got[5] == (3, 0)
        why = dict(_q(brain, "SELECT line, reasons FROM correction_score WHERE archive_path='p/s1.zst'"))
        assert [ln for ln, r in sorted(why.items()) if "haiku_disagree=true" in json.loads(r)] == [3, 5, 7]
        score_sessions(brain)


def test_frustrated_answer_logs_no_disagreement(brain):
    before = _scores(brain)
    review_unclear(brain, lambda p: '{"frustrated": true}', {"haiku": 0}, 10)
    assert {ln: s for ln, (s, _) in _scores(brain).items()} == {ln: s for ln, (s, _) in before.items()}
    assert not any("haiku_disagree" in r for r, in _q(brain, "SELECT reasons FROM correction_score"))
