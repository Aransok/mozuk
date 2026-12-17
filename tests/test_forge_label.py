import json
import sqlite3
from pathlib import Path

import pytest
from conftest import PROJ, text_reply, tool_result, tool_use, user, write_jsonl
from mozuk.archive import archive_tree
from mozuk.config import load_config
from mozuk.forge import label
from mozuk.forge.label import (LABEL_VALUE, SUMMARY_CHARS, build_summary, labelled_scores, labels_path,
                               load_labels, prelabel, run_label, sample_sessions)
from mozuk.forge.parse import SCHEMA, brain_path, parse_archive
from mozuk.forge.score import score_sessions


def _fake_brain(tmp_path, n=40):
    """n sessions over 8 projects; sessions 0-9 have delegations, 5-14 are Bulgarian or mixed; sizes grow."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(brain_path(tmp_path))
    conn.executescript(SCHEMA)
    for i in range(n):
        sid = f"s{i:02d}"
        conn.execute("INSERT INTO session(session_id, archive_path, project, n_requests) VALUES(?,?,?,?)",
                     (sid, sid, f"proj{i % 8}", i + 1))
        conn.execute("INSERT INTO request(session_id, line, text, lang) VALUES(?,?,?,?)",
                     (sid, 1, "x", "bg" if 5 <= i < 10 else "mixed" if 10 <= i < 15 else "en"))
        if i < 10:
            conn.execute("INSERT INTO delegation(session_id, agent_type, report_use) VALUES(?,?,?)",
                         (sid, "a", "as_is"))
    conn.commit()
    conn.close()
    return tmp_path


def test_sampler_quotas_and_determinism(tmp_path):
    data = _fake_brain(tmp_path)
    ids, notes = sample_sessions(data, seed=7)
    assert ids == sample_sessions(data, seed=7)[0] and len(ids) == len(set(ids)) == 20 and notes == []
    nums = [int(s[1:]) for s in ids]
    assert len({n % 8 for n in nums}) >= 5
    assert sum(n < 10 for n in nums) >= 5
    assert sum(5 <= n < 15 for n in nums) >= 5
    assert max(nums) - min(nums) > 20  # mixed sizes
    assert sample_sessions(data, seed=8)[0] != ids


def test_sampler_says_so_when_the_data_is_short(tmp_path):
    data = _fake_brain(tmp_path, n=12)  # only 5 Bulgarian (5-9) + 2 mixed; 10 with delegations
    ids, notes = sample_sessions(data, n=20)
    assert len(ids) == 12 and any("only 12 sessions available" in n for n in notes)
    conn = sqlite3.connect(brain_path(data))
    conn.execute("UPDATE request SET lang='en'")
    conn.commit()
    conn.close()
    assert any("bulgarian" in n for n in sample_sessions(data, n=20)[1])


# ---- summary

SID = "bbbbbbbb-0000-0000-0000-000000000001"


def _real_brain(tmp_path, objs):
    root = tmp_path / "projects"
    write_jsonl(root / PROJ / f"{SID}.jsonl", objs)
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    return data


def test_summary_is_short_scrubbed_and_stripped(tmp_path):
    secret = "ghp_" + ("aB3dE5gH7j" * 4)[:36]
    long_tail = "words " * 600
    data = _real_brain(tmp_path, [
        user(SID, f"please fix the parser {secret} ```python\nSECRETCODE = 1\n```"),
        tool_use(SID, "t1", "do it"),
        tool_result(SID, "t1", "TOOLOUTPUT should never show"),
        text_reply(SID, long_tail + "final words ```\nBLOCKCODE\n``` all done"),
    ])
    s = build_summary(data, SID)
    assert len(s) <= SUMMARY_CHARS
    assert secret not in s and "[SECRET:github:" in s
    assert "SECRETCODE" not in s and "BLOCKCODE" not in s and "TOOLOUTPUT" not in s
    assert "First request: please fix the parser" in s and "all done" in s
    assert "Counts: requests=1 corrections=0 delegations=0" in s


def test_summary_lists_signals(tmp_path):
    data = _real_brain(tmp_path, [user(SID, "hello there world"), text_reply(SID, "done")])
    assert "Signals: clean_finish" in build_summary(data, SID)


# ---- Haiku pre-label with a fake runner

def _runner(outputs):
    calls = []

    def run(prompt):
        calls.append(prompt)
        o = outputs[min(len(calls), len(outputs)) - 1]
        if isinstance(o, Exception):
            raise o
        return o
    run.calls = calls
    return run


def test_prelabel_parses_json_even_with_chatter():
    r = _runner(['Sure!\n```json\n{"label": "good", "reason": "tests passed\\nand shipped"}\n```'])
    assert prelabel("sum", r) == ("good", "tests passed and shipped") and len(r.calls) == 1
    assert "sum" in r.calls[0]


def test_prelabel_retries_once_then_unlabelled_never_invented():
    r = _runner(["garbage", '{"label": "maybe", "reason": "x"}'])
    assert prelabel("s", r) == ("unlabelled", "unparsable output") and len(r.calls) == 2
    r = _runner([RuntimeError("boom"), '{"label": "bad", "reason": "ok"}'])
    assert prelabel("s", r) == ("bad", "ok") and len(r.calls) == 2
    r = _runner([RuntimeError("boom")])
    lab, why = prelabel("s", r)
    assert lab == "unlabelled" and "boom" in why


def test_claude_command_flags_are_pinned():
    c = label.CLAUDE_CMD
    assert c[:2] == ["claude", "-p"] and c[c.index("--model") + 1] == "haiku"
    assert "--no-session-persistence" in c and c[c.index("--tools") + 1] == ""


# ---- screen

def _keys(seq):
    it = iter(seq)
    return lambda: next(it)


GOOD = _runner(['{"label": "good", "reason": "r"}'])


def test_screen_confirm_flip_skip_quit_and_resume(tmp_path):
    data, path = _fake_brain(tmp_path / "b"), tmp_path / "eval" / "labels.csv"
    ids, _ = sample_sessions(data, n=6)
    shown = []
    rep = run_label(data, path, GOOD, _keys(["\r", "b", "x", "m", "s", "y", "q"]), shown.append, n=6)
    assert rep == {"confirmed": 4, "skipped": 1, "total": 6}  # Enter, b, (x ignored) m, skip, y, then q
    rows = load_labels(path)
    keep = [ids[0], ids[1], ids[2], ids[4]]
    assert {k: rows[k]["final_label"] for k in keep} == dict(zip(keep, ["good", "bad", "meh", "good"]))
    assert set(rows) == set(keep)
    assert rows[ids[0]]["haiku_label"] == "good" and rows[ids[0]]["confirmed_by_human"] == "1"
    assert any("Haiku: good - r" in s for s in shown)
    # resume: confirmed sessions are not asked again; the skipped and unseen ones are
    asked = _runner(['{"label": "meh", "reason": "r2"}'])
    rep = run_label(data, path, asked, _keys(["\r"] * 10), shown.append, n=6)
    assert len(asked.calls) == 2 and rep["confirmed"] == 2
    assert len(load_labels(path)) == 6


def test_screen_unlabelled_needs_an_explicit_key(tmp_path):
    data, path = _fake_brain(tmp_path / "b"), tmp_path / "labels.csv"
    bad = _runner(["nope"])
    rep = run_label(data, path, bad, _keys(["\r", "y", "g", "q"]), lambda s: None, n=3)
    assert rep["confirmed"] == 1
    row = next(iter(load_labels(path).values()))
    assert row["haiku_label"] == "unlabelled" and row["final_label"] == "good"


# ---- storage and T8 hand-off

def test_mapping_is_one_place():
    assert LABEL_VALUE == {"good": 1.0, "meh": 0.5, "bad": 0.0}


def test_labels_path_is_under_data_dir_outside_the_repo(tmp_path):
    assert labels_path(tmp_path) == tmp_path / "eval" / "labels.csv"
    repo = Path(label.__file__).resolve().parents[3]
    if not (repo / ".git").exists():
        pytest.skip("needs a git checkout (installed package or exported tree)")
    assert repo not in load_config()["data_dir"].resolve().parents
    with pytest.raises(ValueError):
        labels_path(repo / "data")


def test_labelled_scores_rows_for_tuning(tmp_path):
    data, path = _fake_brain(tmp_path / "b"), tmp_path / "labels.csv"
    score_sessions(data)
    run_label(data, path, GOOD, _keys(["g", "b", "m", "s", "q"]), lambda s: None, n=4)
    rows = labelled_scores(data, path)
    assert sorted(v for _, _, v in rows) == [0.0, 0.5, 1.0] and all(c == 0.5 for _, c, _ in rows)
    assert json.dumps(rows)


def test_cli_forge_label_wiring(tmp_path, monkeypatch, capsys):
    from mozuk import cli
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    seen = {}
    monkeypatch.setattr(cli, "parse_with_config", lambda cfg: seen.setdefault("parsed", True))
    monkeypatch.setattr(cli, "run_label", lambda brain, path, **kw: seen.update(path=path, kw=kw) or
                        {"confirmed": 1, "skipped": 0, "total": 2})
    assert cli.main(["forge", "label", "--seed", "3"]) == 0
    assert seen["parsed"] and seen["path"] == tmp_path / "data" / "eval" / "labels.csv" and seen["kw"]["seed"] == 3
    assert "confirmed=1 skipped=0 of 2" in capsys.readouterr().out
