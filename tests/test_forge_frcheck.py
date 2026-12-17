"""R15 (monthly human frustration check) and the ranking rules inside the judge prompt."""
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from mozuk.forge import feedback, frcheck
from mozuk.forge import report as R
from mozuk.forge.judgecheck import FRUSTRATION_PROMPT, RANKING_RULES
from mozuk.forge.parse import SCHEMA, brain_path
from mozuk.forge.score import _TABLES

SPEC = Path(__file__).resolve().parent.parent / "specs" / "frustration.md"
HUMAN = "source: monthly check-in, human feedback, high weight\nfeeling: same\n\n"


@pytest.mark.skipif(not SPEC.exists(), reason="specs/ is lab-only, not in the public tree")
def test_the_judge_prompt_holds_the_ranking_rules_word_for_word():
    spec = SPEC.read_text("utf-8")
    assert len(RANKING_RULES) == 5
    assert all(r in spec and r in FRUSTRATION_PROMPT for r in RANKING_RULES)
    assert FRUSTRATION_PROMPT.endswith("Message: ")


@pytest.fixture
def data(tmp_path):
    """November 2026: 14 messages at 9, 14 at 5, 3 at 2, one scripted insult; line 1 belongs to the tuned set."""
    data = tmp_path / "data"
    (data / "eval").mkdir(parents=True)
    conn = sqlite3.connect(brain_path(data))
    conn.executescript(SCHEMA + _TABLES)
    for sid, auto in (("s1", 0), ("s2", 1)):
        conn.execute("INSERT INTO session(session_id, archive_path, started, automation) VALUES(?,?,?,?)",
                     (sid, f"p/{sid}.zst", "2026-11-03T10:00:00Z", auto))
    rows = [("s1", n, 9 if n <= 14 else 5 if n <= 28 else 2) for n in range(1, 32)] + [("s2", 1, 10)]
    for sid, line, score in rows:
        conn.execute("INSERT INTO request(session_id, archive_path, line, text, is_correction) VALUES(?,?,?,?,1)",
                     (sid, f"p/{sid}.zst", line, f"zebrawood message {sid} number {line}"))
        conn.execute("INSERT INTO correction_score VALUES(?,?,?,?,?,?,?)",
                     (f"p/{sid}.zst", line, sid, score, "[]", 0, None))
    conn.commit()
    conn.close()
    tuned = hashlib.sha256(b"p/s1.zst:1").hexdigest()[:16]
    (data / "eval" / "frustration-labels.json").write_text(json.dumps({tuned: {}}))
    return data


def test_sample_is_ten_and_ten_unseen_human_messages_drawn_once(data):
    items = frcheck.sample(data, "2026-11")
    assert [i["id"] for i in items] == [f"fc{n:02}" for n in range(1, 21)]
    assert sorted(i["score"] for i in items) == [5] * 10 + [9] * 10
    sheet = frcheck.sheet_path(data, "2026-11").read_text("utf-8")
    assert sheet.count("zebrawood message s1") == 20 and "s2 number" not in sheet and "s1 number 1\n" not in sheet
    assert frcheck.sample(data, "2026-11") == items
    assert frcheck.sample(data, "2026-10") == []


def test_report_section_has_ids_and_scores_but_no_text(data, tmp_path):
    cfg = {"data_dir": data, "lab_repo": tmp_path / "lab", "embedder": "x"}
    text, why = R.build_report(data, "2026-11", cfg)
    assert why == [] and "## Frustration check" in text and "zebrawood" not in text
    assert "items: fc01 score " in text and "no human labels yet; weighting stays off" in text
    assert "## Frustration check" not in R.build_report(data, "2026-11")[0]


def test_only_human_answers_measure_precision(data, tmp_path):
    items = frcheck.sample(data, "2026-11")
    high = [i["id"] for i in items if i["score"] >= 7]
    mid = [i["id"] for i in items if i["score"] < 7]
    answers = "".join(f"{i}: {'y' if n < 8 else 'n'}\n" for n, i in enumerate(high)) + f"{mid[0]}: yes\n{mid[1]}: n\n"
    lab = tmp_path / "lab" / "feedback"
    lab.mkdir(parents=True)
    f = lab / "2026-11.md"
    f.write_text("source: haiku\nfeeling: same\n\n" + answers, "utf-8")
    assert feedback.check_answers(lab.parent) == {}
    assert frcheck.precision(data, lab.parent) == {"high": [0, 0], "mid": [0, 0]}
    f.write_text(HUMAN + "some note\n" + answers, "utf-8")
    p = frcheck.precision(data, lab.parent)
    assert p == {"high": [8, 10], "mid": [1, 2]}
    assert frcheck.precision_line(p).startswith("human labelled precision, 7 or more: 8/10 = 0.8; really frustrated at")


@pytest.mark.parametrize("month,words", [("2027-01", "recheck F26 and F32"), ("2027-02", "if neither was used")])
def test_dated_follow_ups_show_in_that_months_report_only(data, month, words):
    text, why = R.build_report(data, month)
    assert why == [] and "## Follow-ups" in text and words in text
    assert "## Follow-ups" not in R.build_report(data, "2026-11")[0]
