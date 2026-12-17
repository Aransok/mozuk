"""Scripted `claude -p` sessions (promptSource=sdk) stay in the archive but out of scoring and the monthly
report, which counts them on one automation line (Doan, 2026-12-04)."""
import sqlite3

from conftest import PROJ, line, text_reply, user, write_jsonl

from mozuk.archive import archive_tree
from mozuk.forge import report as R
from mozuk.forge import usage
from mozuk.forge.parse import brain_path, parse_archive
from mozuk.forge.score import score_sessions

HUMAN = "aaaaaaaa-0000-0000-0000-00000000a001"
BOT = "bbbbbbbb-0000-0000-0000-00000000b002"


def _brain(tmp_path):
    root, data = tmp_path / "projects", tmp_path / "data"
    write_jsonl(root / PROJ / f"{HUMAN}.jsonl", [user(HUMAN, "please draw the landing page diagram"),
                                                 text_reply(HUMAN, "done")])
    write_jsonl(root / PROJ / f"{BOT}.jsonl", [
        line(BOT, "user", {"role": "user", "content": "judge this session and reply with JSON"}, promptSource="sdk"),
        _bot_reply()])
    archive_tree(root, data)
    parse_archive(data)
    score_sessions(data)
    usage.extract(data)
    return data


def _bot_reply():
    reply = text_reply(BOT, "{}")
    reply["message"]["id"] = "msg_bot"
    return reply


def _q(data, sql):
    conn = sqlite3.connect(brain_path(data))
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_a_scripted_session_is_flagged_kept_and_not_scored(tmp_path):
    data = _brain(tmp_path)
    assert dict(_q(data, "SELECT session_id, automation FROM session")) == {HUMAN: 0, BOT: 1}
    assert [r[0] for r in _q(data, "SELECT session_id FROM session_score")] == [HUMAN]


def test_an_old_brain_gets_the_column_and_is_parsed_again(tmp_path):
    data = _brain(tmp_path)
    conn = sqlite3.connect(brain_path(data))
    with conn:
        conn.execute("ALTER TABLE session DROP COLUMN automation")
        conn.execute("UPDATE file_state SET parser_version=4")
    conn.close()
    parse_archive(data)
    assert dict(_q(data, "SELECT session_id, automation FROM session")) == {HUMAN: 0, BOT: 1}


def test_report_leaves_automation_out_of_the_numbers_and_counts_it_on_its_own_line(tmp_path):
    data = _brain(tmp_path)
    month = _q(data, "SELECT substr(started,1,7) FROM session LIMIT 1")[0][0]
    text, why = R.build_report(data, month)
    assert why == []
    lines = text.splitlines()
    assert any(ln.startswith("sessions: 1") for ln in lines)
    assert any(ln.startswith("automation (scripted runs, not in the numbers above): sessions 1, calls 1, ")
               for ln in lines)
    assert any(ln.startswith("messages: 1") for ln in lines)  # usage of the human session only


def test_no_automation_no_line(tmp_path):
    root, data = tmp_path / "projects", tmp_path / "data"
    write_jsonl(root / PROJ / f"{HUMAN}.jsonl", [user(HUMAN, "please draw the landing page diagram")])
    archive_tree(root, data)
    parse_archive(data)
    score_sessions(data)
    text, _ = R.build_report(data, "2026-10")
    assert "automation (" not in text


def test_the_automation_line_does_not_trip_the_private_word_guard(tmp_path):
    root, data = tmp_path / "projects", tmp_path / "data"
    write_jsonl(root / PROJ / f"{HUMAN}.jsonl",
                [user(HUMAN, "scripted automation runs: put the numbers and calls above"), text_reply(HUMAN, "done")])
    write_jsonl(root / PROJ / f"{BOT}.jsonl",
                [line(BOT, "user", {"role": "user", "content": "judge this"}, promptSource="sdk"), _bot_reply()])
    archive_tree(root, data)
    parse_archive(data)
    score_sessions(data)
    usage.extract(data)
    month = _q(data, "SELECT substr(started,1,7) FROM session LIMIT 1")[0][0]
    text, why = R.build_report(data, month)
    assert "automation (" in text and why == []
