import hashlib
import json
import sqlite3

import pytest
import zstandard
from conftest import META_KEYS, PROJ, line, text_reply, tool_result, tool_use, user, write_jsonl
from mozuk.archive import archive_tree
from mozuk.delegation import link_delegations
from mozuk.forge import parse
from mozuk.forge.parse import (DEFAULT_CORRECTION_PHRASES, brain_path, is_ack, lang_of, parse_archive,
                               parse_with_config, unwrap)

SID = "aaaaaaaa-0000-0000-0000-000000000001"


def _build(tmp_path, objs, sid=SID, extra=None):
    root = tmp_path / "projects"
    pdir = root / PROJ
    write_jsonl(pdir / f"{sid}.jsonl", objs)
    for rel, o in (extra or {}).items():
        write_jsonl(pdir / sid / rel, o)
    data = tmp_path / "data"
    archive_tree(root, data)
    return root, data


def _rows(data, q):
    conn = sqlite3.connect(brain_path(data))
    try:
        return conn.execute(q).fetchall()
    finally:
        conn.close()


def _dump(data):
    conn = sqlite3.connect(brain_path(data))
    try:
        return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                for t in ("session", "request", "correction", "file_state")}
    finally:
        conn.close()


def _texts(data):
    return [r[0] for r in _rows(data, "SELECT text FROM request ORDER BY line")]


def _asst(sid, text="done"):
    return text_reply(sid, text)


# ---- F7: skipped kinds, one fixture each

def _skip_session():
    s = SID
    meta = user(s, "meta text that is real looking")
    meta["isMeta"] = True
    side = user(s, "sidechain text")
    side["isSidechain"] = True
    return [
        user(s, "build me a todo app"),                                              # kept
        _asst(s),
        user(s, "yes"), user(s, "ok"), user(s, "go on"),                              # EN acks
        user(s, "Yes, go on!"),
        user(s, "да"), user(s, "да, продължи"), user(s, "добре, давай"),              # BG acks (Cyrillic)
        user(s, "da, prodalzhi"),                                                     # BG acks (Latin)
        tool_use(s, "toolu_1", "p"), tool_result(s, "toolu_1", "tool output text"),   # tool_result
        user(s, "<system-reminder>Some reminder</system-reminder>"),
        user(s, [{"type": "text", "text": "<system-reminder>r</system-reminder>"}]),
        user(s, "<task-notification>task done</task-notification>"),
        user(s, "<command-name>/clear</command-name>"),
        user(s, "<command-message>x</command-message>"),
        user(s, "<local-command-stdout>out</local-command-stdout>"),
        user(s, "UserPromptSubmit hook additional context: remember stuff"),
        user(s, "<agent-message>relay</agent-message>"),
        user(s, "[Subagent hand-back] report"),
        user(s, "This session is being continued from a previous conversation that ran out of context."),
        meta, side,
        user(s, "agent task text", "a0000000000000001"),                              # subagent line
        user(s, [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "x"}}]),
        user(s, "<system-reminder>r</system-reminder>\nnow add dark mode"),            # reminder + real text, kept
        user(s, "направи страница за контакти"),                                      # BG real, kept
    ]


def test_request_extraction_skips_harness_and_acks(tmp_path):
    _, data = _build(tmp_path, _skip_session())
    parse_archive(data)
    assert _texts(data) == ["build me a todo app", "now add dark mode", "направи страница за контакти"]
    assert [r[0] for r in _rows(data, "SELECT lang FROM request ORDER BY line")] == ["en", "en", "bg"]


def test_subagent_transcripts_are_not_sources(tmp_path):
    a = "a0000000000000001"
    _, data = _build(tmp_path, [user(SID, "real request")],
                     extra={f"subagents/agent-{a}.jsonl": [user(SID, "subagent prompt text", a)]})
    rep = parse_archive(data)
    assert rep.sessions == 1 and _texts(data) == ["real request"]


def test_ack_and_lang_helpers():
    assert is_ack("OK") and is_ack("да, продължи") and is_ack("Da, prodalzhi.") and not is_ack("add a button")
    assert not is_ack("yes but also rename the file to something else please")
    assert lang_of("направи го") == "bg" and lang_of("do it") == "en"


def test_request_pointer_and_scrubbed_text(tmp_path):
    objs = [user(SID, "first"), _asst(SID), user(SID, "contact me at nobody@example.com about it")]
    _, data = _build(tmp_path, objs)
    parse_archive(data)
    ap, ln, text = _rows(data, "SELECT archive_path, line, text FROM request ORDER BY line")[1]
    assert ln == 3 and ap.endswith(f"{SID}.jsonl.zst")
    raw = zstandard.ZstdDecompressor().stream_reader(
        open(data / "archive" / ap, "rb"), read_across_frames=True).read().decode().split("\n")
    assert json.loads(raw[ln - 1])["message"]["content"] == text


# ---- F8: corrections

CASES_EN = ["No, use the other file", "that's wrong, the button is blue", "I said dark mode",
            "it doesn't work", "Wait, stop", "undo that please", "you broke the build"]
CASES_BG = ["не, използвай другия файл", "това е грешно", "казах тъмна тема", "не работи",
            "чакай, спри", "върни го", "ne e tova", "pak ne raboti"]


@pytest.mark.parametrize("msg", CASES_EN + CASES_BG)
def test_correction_phrases(tmp_path, msg):
    _, data = _build(tmp_path, [user(SID, "make a page"), _asst(SID, "here"), user(SID, msg)])
    parse_archive(data)
    cor = _rows(data, "SELECT text, prev_assistant_line, line FROM correction")
    assert cor == [(msg, 2, 3)]
    assert _rows(data, "SELECT is_correction FROM request WHERE line=3") == [(1,)]


def test_non_corrections_and_no_previous_assistant(tmp_path):
    objs = [user(SID, "add a footer"), _asst(SID), user(SID, "now add a header please"),
            user(SID, "добави още една страница")]
    _, data = _build(tmp_path, objs)
    parse_archive(data)
    assert _rows(data, "SELECT COUNT(*) FROM correction") == [(0,)]
    _, d2 = _build(tmp_path / "x", [user(SID, "no that is not what I want")])
    parse_archive(d2)
    assert _rows(d2, "SELECT COUNT(*) FROM correction") == [(0,)]  # nothing to link to


def test_corrections_link_to_latest_assistant_turn(tmp_path):
    objs = [user(SID, "go build"), _asst(SID, "one"), tool_use(SID, "t1", "p"), tool_result(SID, "t1", "r"),
            user(SID, "wrong")]
    _, data = _build(tmp_path, objs)
    parse_archive(data)
    assert _rows(data, "SELECT prev_assistant_line FROM correction") == [(3,)]


def test_phrases_come_from_config_not_code(tmp_path):
    _, data = _build(tmp_path, [user(SID, "x thing"), _asst(SID), user(SID, "zorp the thing")])
    parse_archive(data)
    assert _rows(data, "SELECT COUNT(*) FROM correction") == [(0,)]
    rep = parse_archive(data, phrases={"en": ["zorp"]})  # changed phrase list rebuilds
    assert rep.parsed == 1 and _rows(data, "SELECT COUNT(*) FROM correction") == [(1,)]
    assert set(DEFAULT_CORRECTION_PHRASES) == {"en", "bg"}


# ---- F5: incremental, idempotent, versioned, archive-only

def test_idempotent_and_version_bump_and_sources_deleted(tmp_path):
    root, data = _build(tmp_path, [user(SID, "make a page"), _asst(SID), user(SID, "no, wrong")])
    r1 = parse_archive(data)
    assert (r1.parsed, r1.sessions, r1.requests, r1.corrections) == (1, 1, 2, 1)
    first = _dump(data)
    for p in root.rglob("*"):  # sources deleted: parser must not care
        if p.is_file():
            p.unlink()
    r2 = parse_archive(data)
    assert r2.parsed == 0 and r2.unchanged == 1 and _dump(data) == first
    r3 = parse_archive(data, parser_version=parse.PARSER_VERSION + 1)
    assert r3.parsed == 1 and _rows(data, "SELECT parser_version FROM session") == [(parse.PARSER_VERSION + 1,)]
    assert _rows(data, "SELECT COUNT(*) FROM request") == [(2,)]  # rebuilt, not duplicated


def test_changed_archive_file_reparses_only_that_file(tmp_path):
    root, data = _build(tmp_path, [user(SID, "first request here")])
    parse_archive(data)
    with open(root / PROJ / f"{SID}.jsonl", "a", encoding="utf-8", newline="") as f:
        f.write(json.dumps(user(SID, "second request here")) + "\n")
    archive_tree(root, data)
    rep = parse_archive(data)
    assert rep.parsed == 1 and _texts(data) == ["first request here", "second request here"]


def test_empty_archive_and_tables_exist(tmp_path):
    rep = parse_archive(tmp_path / "data")
    assert rep.sessions == 0
    names = {r[0] for r in _rows(tmp_path / "data", "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"session", "request", "correction", "outcome_signal", "decision", "delegation"} <= names
    assert _rows(tmp_path / "data", "SELECT COUNT(*) FROM delegation") == [(0,)]


# ---- F6: broken formats never crash

def test_garbage_line_truncated_file_and_unknown_type(tmp_path):
    root = tmp_path / "projects"
    pdir = root / PROJ
    good = json.dumps(user(SID, "a real request")) + "\n"
    (pdir).mkdir(parents=True)
    (pdir / f"{SID}.jsonl").write_text(
        good + "this is not json\n" + json.dumps(line(SID, "brand-new-type", {"x": 1})) + "\n" + "[1,2]\n",
        encoding="utf-8", newline="")
    sid2 = "aaaaaaaa-0000-0000-0000-000000000002"
    (pdir / f"{sid2}.jsonl").write_text("garbage only\nmore garbage\n", encoding="utf-8")
    sid3 = "aaaaaaaa-0000-0000-0000-000000000003"
    (pdir / f"{sid3}.jsonl").write_text(json.dumps({"no_type": 1}) + "\n", encoding="utf-8")
    data = tmp_path / "data"
    archive_tree(root, data)
    # truncated zstd file: cut a real archive file in half
    sid4 = "aaaaaaaa-0000-0000-0000-000000000004"
    write_jsonl(pdir / f"{sid4}.jsonl", [user(sid4, "x" * 5000 + str(i)) for i in range(50)])
    archive_tree(root, data)
    t = next((data / "archive").glob(f"*/*/{sid4}/{sid4}.jsonl.zst"))
    t.write_bytes(t.read_bytes()[:40])
    rep = parse_archive(data)
    assert rep.sessions == 1 and _texts(data) == ["a real request"]
    assert rep.bad_lines == 4 and rep.unknown_types == {"brand-new-type": 1}
    assert rep.unsupported == {"no_json_lines": 1, "no_typed_lines": 1, "zstd_error:ZstdError": 1}
    assert parse_archive(data).unsupported == rep.unsupported  # persisted in the run summary


# ---- T4 follow-ups: language, wrapper tags, config phrases

def test_lang_pure_mixed_short_and_code():
    assert lang_of("направи страница за контакти") == "bg"
    assert lang_of("build a contact page for the site") == "en"
    assert lang_of("направи a landing page with hero section and footer please") == "mixed"
    assert lang_of("ок") == "bg" and lang_of("123 !!") == "en"
    code = "```js\nfunction foo() { return require('x') }\nconst barBaz = foo()\n```"
    assert lang_of("направи го\n" + code) == "bg"       # code does not dilute the language
    assert lang_of("make it\n" + code) == "en"
    assert lang_of(code) == "en"                         # nothing but code: judge the code itself


def test_request_lang_split_is_stored(tmp_path):
    objs = [user(SID, "направи страница за контакти"), _asst(SID),
            user(SID, "add a footer to the page now"), _asst(SID),
            user(SID, "направи a landing page with hero section and footer please")]
    _, data = _build(tmp_path, objs)
    parse_archive(data)
    assert [r[0] for r in _rows(data, "SELECT lang FROM request ORDER BY line")] == ["bg", "en", "mixed"]


def test_unwrap_helper():
    assert unwrap("plain text") == ("plain text", None)
    assert unwrap("<pasted_content>a b</pasted_content>") == ("a b", "pasted_content")
    assert unwrap('<browser_instruction mode="x">click go</browser_instruction>\nthen wait') == \
        ("click go\nthen wait", "browser_instruction")
    assert unwrap("<pasted_content>cut off") == ("cut off", "pasted_content")  # unclosed wrapper


def test_wrapped_requests_keep_inner_text_and_record_the_wrapper(tmp_path):
    objs = [user(SID, "<pasted_content>make the header sticky</pasted_content>"), _asst(SID),
            user(SID, '<browser_instruction mode="x">click the login button</browser_instruction>'), _asst(SID),
            user(SID, "<pasted_content>ok</pasted_content>"),             # inner is an ack: skipped
            user(SID, "a normal request")]
    _, data = _build(tmp_path, objs)
    parse_archive(data)
    assert _rows(data, "SELECT text, wrapped FROM request ORDER BY line") == [
        ("make the header sticky", "pasted_content"), ("click the login button", "browser_instruction"),
        ("a normal request", None)]


def test_correction_phrases_come_from_the_config_file(tmp_path, monkeypatch):
    _, data = _build(tmp_path, [user(SID, "x thing"), _asst(SID), user(SID, "zorp the thing")])
    cfg = tmp_path / "config.toml"
    cfg.write_text('[correction_phrases]\nen = ["zorp"]\n', encoding="utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg))
    monkeypatch.setenv("MOZUK_DATA", str(data))
    rep = parse_with_config()
    assert rep.corrections == 1 and _rows(data, "SELECT phrase FROM correction") == [("zorp",)]


# ---- F9: outcome signals

def _tu(sid, tid, name, inp, agent=None):
    msg = {"model": "demo-model", "id": "msg_" + tid, "type": "message", "role": "assistant",
           "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}], "stop_reason": "tool_use",
           "usage": {"input_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                     "output_tokens": 1}}
    return line(sid, "assistant", msg, agent)


def _res(sid, tid, text, err=False):
    return user(sid, [{"tool_use_id": tid, "type": "tool_result", "content": text, "is_error": err}])


def _bash(cmd, out="", err=False, tid="t1"):
    return [_tu(SID, tid, "Bash", {"command": cmd}), _res(SID, tid, out, err)]


def _signals(data):
    return {r[0]: (r[1], r[2]) for r in _rows(data, "SELECT kind, line, detail FROM outcome_signal")}


def _run(tmp_path, objs):
    _, data = _build(tmp_path, objs)
    parse_archive(data)
    return data


def test_signal_commit_needs_a_successful_result(tmp_path):
    ok = _run(tmp_path / "a", [user(SID, "ship it")] + _bash('git commit -m "x"', "[main 1a2b] x"))
    assert _signals(ok)["commit"] == (2, "")
    bad = _run(tmp_path / "b", [user(SID, "ship it")] + _bash('git commit -m "x"', "nothing to commit", True))
    assert "commit" not in _signals(bad)


@pytest.mark.parametrize("cmd,out,err,passed", [
    ("pytest -q", "3 passed in 0.2s", False, True),
    ("python -m pytest", "1 failed, 2 passed in 0.2s", True, False),
    ("pytest | tail -3", "1 failed, 2 passed in 0.2s", False, False),     # exit 0 hidden by the pipe
    ("npm test", "Tests:  4 passed, 4 total", False, True),
    ("npx vitest run", "ok", False, True),
    ("cargo test", "test result: ok. 5 passed; 0 failed", False, True),
    ("go test ./...", "ok  \texample.com/x\t0.01s", False, True),
    ("npm run test", "FAIL src/a.test.js", True, False),
    ("ls -la", "total 0", False, False),
])
def test_signal_tests_passed(tmp_path, cmd, out, err, passed):
    data = _run(tmp_path, [user(SID, "run the tests")] + _bash(cmd, out, err))
    assert ("tests_passed" in _signals(data)) is passed


@pytest.mark.parametrize("cmd", ["git revert HEAD", "git reset --hard HEAD~1", "git checkout -- src/a.py"])
def test_signal_rollback(tmp_path, cmd):
    data = _run(tmp_path, [user(SID, "undo it")] + _bash(cmd, "ok"))
    assert _signals(data)["rollback"][0] == 2
    assert "rollback" not in _signals(_run(tmp_path / "n", [user(SID, "x")] + _bash("git checkout main", "ok")))


def test_signal_clean_finish_and_abandoned_after_correction(tmp_path):
    clean = _run(tmp_path / "a", [user(SID, "make a page"), _asst(SID, "done")])
    assert _signals(clean) == {"clean_finish": (2, "")}
    cor = _run(tmp_path / "b", [user(SID, "make a page"), _asst(SID, "done"), user(SID, "that's wrong")])
    assert _signals(cor) == {"abandoned": (3, "after_correction")}
    again = _run(tmp_path / "c", [user(SID, "make a page"), _asst(SID, "v1"), user(SID, "that's wrong"),
                                  _asst(SID, "v2")])
    assert _signals(again) == {"clean_finish": (4, "")}                  # the user was answered


def test_signal_abandoned_on_tool_call_without_result(tmp_path):
    data = _run(tmp_path, [user(SID, "run it"), _tu(SID, "t9", "Bash", {"command": "sleep 99"})])
    assert _signals(data) == {"abandoned": (2, "tool_call_without_result")}


def test_signal_error_loop_needs_three_same_errors(tmp_path):
    def errs(n):
        out = [user(SID, "fix the build")]
        for i in range(n):
            out += _bash("make", f"error: cannot find module 'x' at line {i + 10}", True, f"e{i}")
        return out
    assert _signals(_run(tmp_path / "a", errs(3)))["error_loop"] == (7, "3x")     # line of the third error result
    assert "error_loop" not in _signals(_run(tmp_path / "b", errs(2)))


def test_signals_are_one_row_per_session_and_kind(tmp_path):
    objs = [user(SID, "go")] + _bash("git commit -m a", "ok", tid="a") + _bash("git commit -m b", "ok", tid="b")
    data = _run(tmp_path, objs)
    assert _rows(data, "SELECT COUNT(*) FROM outcome_signal WHERE kind='commit'") == [(1,)]
    assert _signals(data)["commit"][0] == 2                                        # first evidence line


# ---- F10: decisions

DECISION_CASES = [
    ("We will use SQLite for storage.", "high"), ("We decided to keep it simple.", "high"),
    ("Going with option B.", "medium"), ("I'll go with the second one.", "medium"),
    ("Let's use Redis for this.", "low"), ("Let’s use Redis for this.", "low"),
    ("Решихме да ползваме Postgres.", "high"), ("Ще използваме SQLite.", "high"),
    ("Избирам втория вариант.", "high"), ("Отиваме с Vite.", "medium"), ("Да ползваме Redis.", "medium"),
    ("Maybe we will use Redis?", "medium"),                                        # hedged: one tier down
]


@pytest.mark.parametrize("msg,conf", DECISION_CASES)
def test_decisions_from_assistant_and_user(tmp_path, msg, conf):
    data = _run(tmp_path, [user(SID, msg), _asst(SID, "Some intro. " + msg)])
    flat = msg.replace("’", "'")
    assert _rows(data, "SELECT line, speaker, confidence, text FROM decision ORDER BY line") == [
        (1, "user", conf, flat), (2, "assistant", conf, flat)]


def test_no_decision_in_plain_text(tmp_path):
    data = _run(tmp_path, [user(SID, "I used the tool yesterday"), _asst(SID, "It uses a cache.")])
    assert _rows(data, "SELECT COUNT(*) FROM decision") == [(0,)]


NOT_SAID = {
    "fenced": "Example:\n```\nWe will use SQLite.\n```",
    "unclosed_fence": "Example:\n~~~\nWe will use SQLite.",
    "inline_code": "The phrase `we will use X` is one trigger.",
    "double_quotes": 'The miner looks for "we will use X" phrases.',
    "curly_quotes": "The miner looks for \u201cgoing with Y\u201d phrases.",
    "bg_quotes": "\u041f\u0438\u0448\u0435 \u201e\u0449\u0435 \u0438\u0437\u043f\u043e\u043b\u0437\u0432\u0430\u043c\u0435 X\u201c \u0442\u0443\u043a.",
    "blockquote": "> We will use SQLite.",
    "table_row": "| choice | we will use SQLite |",
    "heading": "## Going with option B",
}


@pytest.mark.parametrize("msg", NOT_SAID.values(), ids=NOT_SAID.keys())
def test_quoted_code_and_markdown_are_not_decisions(tmp_path, msg):
    data = _run(tmp_path, [user(SID, msg), _asst(SID, msg)])
    assert _rows(data, "SELECT text FROM decision") == []


@pytest.mark.parametrize("msg", [
    "here is the spec:\n\n# Mozuk\n\n- the store: we will use SQLite",
    'here is the spec:\n\n<pasted_content id="a1">\n# Mozuk\n\nWe will use SQLite.\n</pasted_content id="a1">',
])
def test_a_pasted_markdown_spec_is_skipped(tmp_path, msg):
    data = _run(tmp_path, [user(SID, msg), _asst(SID)])
    assert _rows(data, "SELECT text FROM decision") == []


def test_the_users_own_words_around_a_pasted_spec_still_count(tmp_path):
    msg = ('Going with Vite.\n\n<pasted_content id="a1">\n# Spec\nWe will use SQLite.\n</pasted_content id="a1">\n'
           "We decided to ship it.")
    data = _run(tmp_path, [user(SID, msg), _asst(SID)])
    assert _rows(data, "SELECT text FROM decision ORDER BY id") == [("Going with Vite.",), ("We decided to ship it.",)]


def test_a_decision_beside_quotes_and_under_a_reply_heading_is_kept_whole(tmp_path):
    said = 'We will use the "admin share" and `robocopy` instead.'
    data = _run(tmp_path, [user(SID, "what now"), _asst(SID, "## Plan\n\n" + said)])
    assert _rows(data, "SELECT text FROM decision") == [(said,)]


def test_identical_decision_lines_are_stored_once_per_session(tmp_path):
    data = _run(tmp_path, [user(SID, "We will use SQLite."), _asst(SID, "We will use SQLite."),
                           user(SID, "we will use  SQLite."), _asst(SID, "We will use SQLite."),
                           user(SID, "We will use Redis.")])
    assert _rows(data, "SELECT line, speaker, text FROM decision ORDER BY line") == [
        (1, "user", "We will use SQLite."), (2, "assistant", "We will use SQLite."), (5, "user", "We will use Redis.")]


# ---- F11: delegations

PROMPT = "search the repo for config loader usage"
AID = "agent0000000000001"


def _deleg(tmp_path, tail, result=True, prompt=PROMPT):
    root = tmp_path / "projects"
    pdir = root / PROJ
    parent = [user(SID, "start the work"), tool_use(SID, "toolu_d1", prompt)]
    if result:
        parent.append(tool_result(SID, "toolu_d1", "found it in config.py"))
    write_jsonl(pdir / f"{SID}.jsonl", parent + tail)
    sub = pdir / SID / "subagents"
    write_jsonl(sub / f"agent-{AID}.jsonl", [user(SID, "task", AID), _tu(SID, "c1", "Read", {"file_path": "a"}, AID),
                                              text_reply(SID, "the report", AID)])
    (sub / f"agent-{AID}.meta.json").write_text(json.dumps(dict(META_KEYS, toolUseId="toolu_d1")), encoding="utf-8")
    data = tmp_path / "data"
    archive_tree(root, data)
    link_delegations(data)
    parse_archive(data)
    return data


def _use(data):
    return _rows(data, "SELECT report_use, result_kind FROM delegation")


def test_delegation_row_fields(tmp_path):
    data = _deleg(tmp_path, [_asst(SID, "all good"), user(SID, "now add a footer")])
    assert _use(data) == [("as_is", "result")]
    sid, line_, atype, model, sha, ppath, tools, tin, tout, dur = _rows(
        data, "SELECT session_id, line, agent_type, model, prompt_sha256, prompt_path, tools, tokens_in, tokens_out,"
              " duration_s FROM delegation")[0]
    assert (sid, line_, atype, model) == (SID, 2, "general-purpose", "demo-model")
    assert sha == hashlib.sha256(PROMPT.encode()).hexdigest() and ppath.endswith(f"{SID}.jsonl.zst")
    assert json.loads(tools) == {"Read": 1} and (tin, tout, dur) == (2, 2, 0.0)
    assert "prompt" not in {r[1] for r in _rows(data, "PRAGMA table_info(delegation)")}   # pointer, not text


def test_delegation_redone_by_same_agent_retry(tmp_path):
    data = _deleg(tmp_path, [_asst(SID, "hmm"), tool_use(SID, "toolu_d2", PROMPT + " again")])
    assert _use(data) == [("redone", "result")]


def test_delegation_redone_by_similar_search(tmp_path):
    data = _deleg(tmp_path, [_tu(SID, "g1", "Grep", {"pattern": "config loader usage"})])
    assert _use(data) == [("redone", "result")]


def test_delegation_search_after_five_turns_is_not_a_redo(tmp_path):
    tail = [_asst(SID, f"step {i}") for i in range(5)] + [_tu(SID, "g1", "Grep", {"pattern": "config loader usage"})]
    assert _use(_deleg(tmp_path, tail)) == [("as_is", "result")]


def test_delegation_corrected_within_three_user_messages(tmp_path):
    data = _deleg(tmp_path, [_asst(SID, "here you go"), user(SID, "that's wrong, check again")])
    assert _use(data) == [("corrected", "result")]


def test_delegation_unknown_result_kind_never_guessed(tmp_path):
    data = _deleg(tmp_path, [_asst(SID, "waiting"), user(SID, "that's wrong")], result=False)
    assert _use(data) == [("unknown", "unknown")]


def test_delegation_rows_follow_the_link_index(tmp_path):
    root, data = _build(tmp_path, [user(SID, "go"), tool_use(SID, "toolu_d1", PROMPT),
                                   tool_result(SID, "toolu_d1", "r"), _asst(SID)])
    sub = root / PROJ / SID / "subagents"
    write_jsonl(sub / f"agent-{AID}.jsonl", [user(SID, "task", AID), text_reply(SID, "rep", AID)])
    (sub / f"agent-{AID}.meta.json").write_text(json.dumps(dict(META_KEYS, toolUseId="toolu_d1")), encoding="utf-8")
    archive_tree(root, data)
    parse_archive(data)                                                  # no link index yet
    assert _rows(data, "SELECT COUNT(*) FROM delegation") == [(0,)]
    link_delegations(data)
    rep = parse_archive(data)                                            # same sessions, new links: re-parsed
    assert rep.parsed == 1 and _use(data) == [("as_is", "result")]
    assert parse_archive(data).unchanged == 1


def test_old_brain_layout_is_rebuilt(tmp_path):
    _, data = _build(tmp_path, [user(SID, "hello there")])
    parse_archive(data)
    conn = sqlite3.connect(brain_path(data))
    conn.executescript("DROP TABLE decision; CREATE TABLE decision(id INTEGER PRIMARY KEY, text TEXT);"
                       "DELETE FROM meta WHERE key='schema_version';")
    conn.commit()
    conn.close()
    assert parse_archive(data).parsed == 1
    assert _rows(data, "SELECT COUNT(*) FROM decision") == [(0,)] and _texts(data) == ["hello there"]
