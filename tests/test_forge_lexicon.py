"""specs/frustration.md R1 to R3, R5, R6: lexicon, scorer, correction scores, blame, intensity weighting."""
import json
import sqlite3

import pytest
from conftest import PROJ, line, text_reply, tool_result, user, write_jsonl
from mozuk.archive import archive_tree
from mozuk.config import FORGE_WEIGHTS, INTENSITY_WEIGHTS, forge_weights
from mozuk.forge.lexicon import KINDS, load_lexicon, score
from mozuk.forge.parse import brain_path, parse_archive
from mozuk.forge.score import score_sessions, session_breakdown, weights_version

LEX = load_lexicon({})
SID = "aaaaaaaa-0000-0000-0000-000000000009"

TABLE = [  # message, hand-set score
    ("add a contact page", 0),
    ("no", 2),
    ("No, not that", 2),
    ("nothing is shown yet", 0),
    ("there is no footer", 0),
    ("again", 2),
    ("do it again", 3),
    ("bro", 4),
    ("still not working", 5),
    ("I told you to use tabs", 5),
    ("how many times", 6),
    ("wtf", 3),
    ("this is shit", 7),
    ("this is bullshit", 8),
    ("idiot", 9),
    ("fucking idiot", 9),
    ("you idiot", 10),
    ("you are a fucking idiot", 10),
    ("Claude, stupid again", 10),
    ("не", 2),
    ("Не, не това", 2),
    ("пак", 2),
    ("направи го пак", 3),
    ("брат", 4),
    ("брато", 4),
    ("пак не работи", 5),
    ("казах ти", 5),
    ("по дяволите", 3),
    ("мамка му", 3),
    ("това е боклук", 7),
    ("лайно", 8),
    ("идиот", 9),
    ("ти си идиот", 10),
    ("тъпак такъв, ти", 10),
    ("кретен", 9),
    ("небрежно написано", 0),
    ("bratle", 4),
    ("mamka mu", 3),
    ("pak ne raboti", 5),
    ("kazah ti", 5),
    ("ne raboti", 3),
]


@pytest.mark.parametrize("text,expect", TABLE)
def test_message_table(text, expect):
    assert score(text, (), LEX)[0] == expect


def test_every_kind_and_language_is_in_the_lexicon():
    assert {(e["kind"], e["lang"]) for e in LEX["entries"]} == {(k, lang) for k in KINDS for lang in ("en", "bg")}


def test_config_adds_and_overrides_entries():
    lex = load_lexicon({"forge": {"lexicon": [
        {"lang": "en", "kind": "annoy", "severity": 6, "pattern": "meh"},
        {"lang": "en", "kind": "annoy", "severity": 6, "pattern": "Bro"}]}})
    assert score("meh", (), lex)[0] == 6 and score("bro", (), lex)[0] == 6
    assert len(lex["entries"]) == len(LEX["entries"]) + 1


@pytest.mark.parametrize("entry", [{"kind": "rage", "severity": 3, "pattern": "x"},
                                   {"kind": "annoy", "severity": 11, "pattern": "x"},
                                   {"kind": "annoy", "severity": 3, "pattern": "^"}])
def test_bad_config_entry_is_refused(entry):
    with pytest.raises(ValueError):
        load_lexicon({"forge": {"lexicon": [entry]}})


@pytest.mark.parametrize("text", ["holy shit, that is amazing", "fucking great work",
                                  "мамка му, страхотно!!!", "SHIT THIS IS AWESOME!!!"])
def test_praise_with_a_swear_word_stays_at_3_or_less(text):
    value, reasons = score(text, ("shit", "shit"), LEX)
    assert value == 3 and "cap:praise" in reasons


def test_praise_word_does_not_hide_a_complaint():
    assert score("great, still not working, shit", (), LEX)[0] == 7
    assert score("this shit is not good", (), LEX)[0] == 7


@pytest.mark.parametrize("text", [
    "here is the log\n```\nraise ValueError('this shit failed')\n```",
    "> you idiot, the old comment said",
    "Traceback (most recent call last):\n  File \"x.py\", line 1\nValueError: shit happened",
    "2026-01-01 10:00:00 worker: fuck\nERROR shit",
    "output below\n" + "\n".join(f"row {i} shit" for i in range(10)),
    "run `echo wtf` for me",
])
def test_code_quotes_and_pasted_logs_are_not_scored(text):
    assert score(text, (), LEX)[0] == 0


def test_own_words_around_a_paste_are_still_scored():
    assert score("wtf\n\n```\nok\n```", (), LEX)[0] == 3


def test_caps_and_exclamation_modifiers():
    assert score("THIS IS NOT that", (), LEX)[0] == 3      # not that 2, caps +1
    assert score("not that!!!", (), LEX)[0] == 3
    assert score("NOT THAT ONE!!!", (), LEX)[0] == 4
    assert score("NOT that!!", (), LEX)[0] == 2
    value, reasons = score("PLEASE FIX NOW!!!", (), LEX)
    assert value == 2 and "unclear" in reasons


def test_repeat_modifier_same_phrase_at_most_2():
    assert score("again", ("again",), LEX)[0] == 3
    assert score("again", ("again", "do it again", "again"), LEX)[0] == 4
    assert score("again", ("bro", "wrong"), LEX)[0] == 2
    assert score("add a page", ("add a page",), LEX)[0] == 0


def test_modifiers_alone_stop_at_9_and_insult_not_aimed_is_capped():
    assert score("THIS IS BULLSHIT!!!", ("bullshit", "bullshit"), LEX)[0] == 9
    assert score("WRONG AGAIN, THIS IS BULLSHIT!!!", ("bullshit", "bullshit"), LEX)[0] == 9
    value, reasons = score("THAT OLD LIBRARY IS STUPID!!!", ("stupid",), LEX)
    # rule change 2026-12-04: insult not aimed at Claude, no swearing -> cap 6
    assert value == 6 and "cap:not-aimed" in reasons and "unclear" in reasons
    # rule change 2026-12-04: insult not aimed at Claude, no swearing -> cap 6
    assert score("you wrote it. The old vendor was an idiot", (), LEX)[0] == 6  # other sentence


def test_a_bare_idiot_stays_9():
    assert score("idiot", (), LEX)[0] == 9


def test_you_are_an_idiot_stays_10():
    assert score("you're an idiot", (), LEX)[0] == 10


@pytest.mark.parametrize("after_action", [False, True])
def test_this_is_shit_about_the_work_stays_7_to_8(after_action):
    assert 7 <= score("this is shit", (), LEX, after_action)[0] <= 8


def test_a_long_unaimed_insult_with_no_swearing_is_capped_at_6():
    value, reasons = score("the sample data has a dumb placeholder value in the second column of the table", (), LEX)
    assert value == 6 and "cap:unaimed" in reasons


def test_unclear_marks():
    assert "unclear" in score("wtf", (), LEX)[1]
    assert "unclear" not in score("this is shit", (), LEX)[1]
    assert "unclear" not in score("you idiot", (), LEX)[1]


# ---- correction scores and blame

def _asst(sid, blocks, model="demo-model"):
    return line(sid, "assistant", {"model": model, "id": "m" + str(blocks), "role": "assistant", "content": blocks})


def _use(name, **inp):
    return {"type": "tool_use", "id": "t_" + name + str(inp), "name": name, "input": inp}


def _brain(tmp_path):
    root = tmp_path / "projects"
    write_jsonl(root / PROJ / f"{SID}.jsonl", [
        user(SID, "build a page"),
        _asst(SID, [_use("Read", file_path="a")]),                      # an earlier turn: not blamed
        user(SID, "now style it"),
        _asst(SID, [_use("Skill", skill="demo-skill")], "model-a"),
        tool_result(SID, "x", "ok"),
        _asst(SID, [_use("Agent", subagent_type="scout", prompt="p"), _use("mcp__figma__get", id="1")], "model-b"),
        _asst(SID, [_use("Bash", command="ls")], "model-b"),
        text_reply(SID, "done"),
        user(SID, "no, you idiot"),
        text_reply(SID, "sorry"),
        user(SID, "wrong again"),
    ])
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    return data


def _q(data, sql):
    conn = sqlite3.connect(brain_path(data))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_blame_is_the_assistant_turn_before_the_correction(tmp_path):
    data = _brain(tmp_path)
    score_sessions(data, FORGE_WEIGHTS)
    first, second = (json.loads(r[0]) for r in _q(data, "SELECT blame FROM correction_score ORDER BY line"))
    assert first == {"tools": ["Agent", "Bash", "Skill", "mcp__figma__get"], "skills": ["demo-skill"],
                     "subagents": ["scout"], "mcp_servers": ["figma"], "model": "demo-model"}
    assert second == {"tools": [], "skills": [], "subagents": [], "mcp_servers": [], "model": "demo-model"}


def test_old_brain_gets_scored_without_losing_data(tmp_path):
    data = _brain(tmp_path)  # a parsed brain has no correction_score table, like one from before this change
    tables = ("session", "request", "correction", "file_state")
    assert not _q(data, "SELECT 1 FROM sqlite_master WHERE name='correction_score'")
    before = [_q(data, f"SELECT * FROM {t} ORDER BY 1") for t in tables]
    score_sessions(data, FORGE_WEIGHTS)
    assert [_q(data, f"SELECT * FROM {t} ORDER BY 1") for t in tables] == before
    rows = _q(data, "SELECT score, unconfirmed, reasons FROM correction_score ORDER BY line")
    assert [r[:2] for r in rows] == [(10, 0), (3, 0)] and "insult:idiot=10" in json.loads(rows[0][2])
    assert parse_archive(data).parsed == 0
    score_sessions(data, FORGE_WEIGHTS)
    assert len(_q(data, "SELECT * FROM correction_score")) == 2


def test_missing_archive_file_still_scores(tmp_path):
    data = _brain(tmp_path)
    for p in (data / "archive").rglob("*.zst"):
        p.unlink()
    score_sessions(data, FORGE_WEIGHTS)
    assert _q(data, "SELECT score, blame FROM correction_score ORDER BY line") == [(10, None), (3, None)]


# ---- R6

ON = forge_weights({"forge": {"intensity_weighting": True}})


@pytest.mark.parametrize("value,expect", [(0, 0.0), (1, -0.1), (3, -0.1), (4, -0.2), (6, -0.2), (7, -0.3),
                                          (8, -0.3), (9, -0.4), (10, -0.4)])
def test_intensity_band(value, expect):
    assert session_breakdown(set(), 1, ON, [value])["corrections"] == pytest.approx(expect)


def test_intensity_cap_and_opt_in():
    assert session_breakdown(set(), 3, ON, [10, 10, 10])["corrections"] == -0.6
    assert session_breakdown(set(), 3, FORGE_WEIGHTS, [10, 10, 10])["corrections"] == -0.4
    assert forge_weights({}) == FORGE_WEIGHTS and ON == {**FORGE_WEIGHTS, **INTENSITY_WEIGHTS}
    assert weights_version(ON) != weights_version(FORGE_WEIGHTS)
    assert forge_weights({"forge": {"intensity_weighting": True,
                                    "weights": {"intensity_cap": -0.5}}})["intensity_cap"] == -0.5


def test_score_sessions_uses_intensity_when_on(tmp_path):
    data = _brain(tmp_path)  # corrections score 10 and 3
    score_sessions(data, ON)
    value, ver = _q(data, "SELECT score, weights_version FROM session_score")[0]
    got = json.loads(_q(data, "SELECT breakdown FROM session_score")[0][0])
    assert got["corrections"] == pytest.approx(-0.5) and ver == weights_version(ON)
    assert value == pytest.approx(max(0.0, 0.5 + sum(got.values())))


# ---- R10: every user message is scored, not only flagged corrections

def test_bare_insult_without_a_correction_phrase_is_scored(tmp_path):
    root = tmp_path / "projects"
    write_jsonl(root / PROJ / f"{SID}.jsonl", [
        user(SID, "build a page"),
        _asst(SID, [_use("Bash", command="ls")], "model-a"),
        user(SID, "you idiot"),
        text_reply(SID, "sorry"),
        user(SID, "add a footer"),
    ])
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    assert not _q(data, "SELECT 1 FROM correction")  # no phrase list marks it
    score_sessions(data, FORGE_WEIGHTS)
    (value, blame), = _q(data, "SELECT score, blame FROM correction_score")  # neutral messages get no row
    assert value == 10
    assert json.loads(blame)["model"] == "model-a" and json.loads(blame)["tools"] == ["Bash"]
    assert json.loads(_q(data, "SELECT breakdown FROM session_score")[0][0])["corrections"] == 0.0  # flat default
    score_sessions(data, ON)
    assert json.loads(_q(data, "SELECT breakdown FROM session_score")[0][0])["corrections"] == pytest.approx(-0.4)


# ---- R11: swearing

@pytest.mark.parametrize("text", ["this shit is still broken", "wtf, it doesn't work", "fuck, wrong", "shit, again",
                                  "damn, it does not work", "пак не работи, мамка му"])
def test_swearing_with_a_complaint_scores_7_to_9(text):
    assert 7 <= score(text, (), LEX)[0] <= 9
    assert 7 <= score(text.upper() + "!!!", (text, text), LEX)[0] <= 9


@pytest.mark.parametrize("text", ["make it fucking dope", "damn that is a big file!!!", "wtf"])
def test_swearing_without_a_complaint_stays_at_3_or_less(text):
    value, reasons = score(text, (text, text), LEX)
    assert value == 3 and "cap:no-complaint" in reasons


@pytest.mark.parametrize("text", ["you useless thing", "you dumb bot, wrong", "thanks, you idiot", "you idiot!!!"])
def test_insult_aimed_at_claude_is_always_10(text):
    assert score(text, (), LEX)[0] == 10


def test_insult_aimed_at_claude_is_10_even_with_a_low_base_severity():
    lex = load_lexicon({"forge": {"lexicon": [{"lang": "en", "kind": "insult", "severity": 5, "pattern": "clown"}]}})
    assert score("you clown", (), lex)[0] == 10


@pytest.mark.parametrize("text", ["wtf", "WTF?", "wtf is this", "what the fuck", "wtf!!!"])
def test_bare_short_wtf_right_after_an_assistant_action_scores_7_or_more(text):
    assert 7 <= score(text, (), LEX, after_action=True)[0] <= 9
    assert score(text, (), LEX)[0] <= 3


@pytest.mark.parametrize("text", ["wtf is a monad in this language", "damn", "shit", "wtf thanks"])
def test_other_swearing_after_an_action_stays_at_3_or_less(text):
    assert score(text, (), LEX, after_action=True)[0] <= 3


@pytest.mark.parametrize("blocks,expect", [([_use("Bash", command="ls")], 7), ([{"type": "text", "text": "hi"}], 3)])
def test_bare_wtf_counts_the_tools_of_the_turn_before(tmp_path, blocks, expect):
    root = tmp_path / "projects"
    write_jsonl(root / PROJ / f"{SID}.jsonl", [user(SID, "build a page"), _asst(SID, blocks), user(SID, "wtf")])
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    score_sessions(data, FORGE_WEIGHTS)
    assert _q(data, "SELECT score FROM correction_score") == [(expect,)]


# ---- R12: a negative judgment about the work is a complaint

@pytest.mark.parametrize("text", ["this is shit", "it is shit", "this is bullshit", "това е боклук", "лайно",
                                  "tova e bokluk", "the result is garbage", "this code is crap"])
def test_negative_judgment_about_the_work_scores_7_to_8(text):
    assert 7 <= score(text, (), LEX)[0] <= 8
    assert score(text, (text, text), LEX)[0] == 9


@pytest.mark.parametrize("text", ["THIS IS SHIT!!!", "IT IS TOTAL BULLSHIT", "ТОВА Е ПЪЛЕН БОКЛУК!!!", "ЛАЙНО!!!"])
def test_negative_judgment_with_caps_or_exclamation_scores_9(text):
    assert score(text, (), LEX)[0] == 9


@pytest.mark.parametrize("text", ["мамка му", "по дяволите", "wtf", "shit", "oh shit, I forgot the milk"])
def test_bare_swearing_without_context_stays_3(text):
    assert score(text, (), LEX)[0] == 3


# ---- R13: precision check

def test_frustration_check_asks_20_and_prints_no_text(tmp_path):
    from mozuk.forge.judgecheck import run_frustration_check
    root = tmp_path / "projects"
    msgs = [user(SID, "build a page"), _asst(SID, [_use("Bash", command="ls")])]
    for i in range(25):
        msgs += [user(SID, f"secretword{i} you idiot" if i % 5 else f"secretword{i} this is shit"), text_reply(SID, "ok")]
    write_jsonl(root / PROJ / f"{SID}.jsonl", msgs)
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    score_sessions(data, FORGE_WEIGHTS)
    seen, lines = [], []

    def runner(prompt):
        seen.append(prompt)
        if "secretword1 " in prompt:
            raise RuntimeError("claude exited 1")
        if "secretword0 " in prompt:
            return "yes"  # not strict JSON: unusable
        if "secretword5 " in prompt:
            return '```json\n{"frustrated": false}\n```'
        return '{"frustrated": true}' if "idiot" in prompt else '{"frustrated": false}'
    assert run_frustration_check({"data_dir": data}, out=lines.append, runner=runner) == 0
    res = json.loads((data / "eval" / "frustrationcheck.json").read_text("utf-8"))
    assert len(seen) == 20 and res["asked"] == 20 and res["pool"] == 25
    assert res["yes"] + res["no"] + res["unusable"] + res["errors"] == 20 and res["yes"] > 0 and res["no"] > 0
    assert res["precision"] == round(res["yes"] / (res["yes"] + res["no"]), 4)
    assert sum(b["asked"] for b in res["by_score"].values()) == 20
    stored = json.dumps(res) + " ".join(lines)
    assert "secretword" not in stored and "idiot" not in stored and "shit" not in stored


@pytest.mark.parametrize("text", [
    "this shit is still broken",                                              # swear and complaint, one sentence
    "damn. this is still broken",                                             # swear next to the work
    "you dumb thing",                                                         # aimed insult
])
def test_a_close_swear_or_aimed_insult_reaches_7(text):
    assert score(text, lex=LEX)[0] >= 7


@pytest.mark.parametrize("text", [
    "we took some damn long walk with the dog yesterday evening. anyway try the other option again",
])
def test_far_apart_swearing_or_an_unaimed_insult_stays_under_7(text):
    got, reasons = score(text, lex=LEX)
    assert got == 6 and "cap:far" in reasons
