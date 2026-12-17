import csv
import json
import sqlite3
import sys

import pytest
from conftest import PROJ, text_reply, user, write_jsonl
from mozuk import cli
from mozuk.archive import archive_tree
from mozuk.config import FORGE_WEIGHTS
from mozuk.forge import judgecheck, label, tune
from mozuk.forge import report as R
from mozuk.forge.label import (FIELDS, judge_state, labelled_scores, labels_path, load_labels, run_auto,
                               run_label, sample_sessions, save_label)
from mozuk.forge.parse import SCHEMA, brain_path, parse_archive
from mozuk.forge.score import score_sessions
from test_forge_label import _fake_brain
from test_forge_report import make_brain


def _runner(*outs):
    calls = []

    def run(prompt):
        calls.append(prompt)
        o = outs[min(len(calls), len(outs)) - 1]
        if isinstance(o, Exception):
            raise o
        return o
    run.calls = calls
    return run


GOOD = '{"label": "good", "reason": "r"}'


def _row(sid, final="good", source="auto", human="0"):
    return {"session_id": sid, "haiku_label": final, "final_label": final, "reason": "r",
            "confirmed_by_human": human, "ts": "t", "source": source}


# ---- label --auto

def test_auto_labels_every_sampled_session_unattended(tmp_path, monkeypatch):
    data, path = _fake_brain(tmp_path / "b"), tmp_path / "eval" / "labels.csv"
    monkeypatch.setattr(sys, "stdin", None)  # any stdin read would raise
    rep = run_auto(data, path, _runner(GOOD), lambda s: None, n=6)
    assert rep == {"labelled": 6, "kept": 0, "skipped": 0, "total": 6}
    rows = load_labels(path)
    assert len(rows) == 6 and {r["source"] for r in rows.values()} == {"auto"}
    assert {r["confirmed_by_human"] for r in rows.values()} == {"0"}
    assert "source" in FIELDS and next(iter(csv.DictReader(open(path, encoding="utf-8")))).get("source") == "auto"


def test_auto_never_overwrites_and_only_fills_the_missing(tmp_path):
    data, path = _fake_brain(tmp_path / "b"), tmp_path / "labels.csv"
    ids, _ = sample_sessions(data, n=6)
    save_label(path, _row(ids[0], "bad", "human", "1"))
    save_label(path, _row(ids[1], "meh", "auto"))
    r = _runner(GOOD)
    rep = run_auto(data, path, r, lambda s: None, n=6)
    assert rep["labelled"] == 4 and rep["kept"] == 2 and len(r.calls) == 4
    rows = load_labels(path)
    assert rows[ids[0]]["final_label"] == "bad" and rows[ids[0]]["source"] == "human"
    assert rows[ids[1]]["final_label"] == "meh" and rows[ids[1]]["source"] == "auto"
    r2 = _runner(GOOD)
    assert run_auto(data, path, r2, lambda s: None, n=6)["labelled"] == 0 and r2.calls == []


def test_auto_haiku_failure_is_a_counted_skip_never_a_label(tmp_path):
    data, path = _fake_brain(tmp_path / "b"), tmp_path / "labels.csv"
    seen = []
    rep = run_auto(data, path, _runner(RuntimeError("boom")), seen.append, n=3)
    assert rep == {"labelled": 0, "kept": 0, "skipped": 3, "total": 3}
    assert load_labels(path) == {} and not any("boom" in s for s in seen)


def test_old_csv_without_source_loads_as_human(tmp_path):
    path = tmp_path / "labels.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        f.write("session_id,haiku_label,final_label,reason,confirmed_by_human,ts\r\ns00,good,bad,r,1,t\r\n")
    assert load_labels(path)["s00"]["source"] == "human"
    save_label(path, _row("s01"))  # rewriting keeps the old row and gives it the column
    assert {k: v["source"] for k, v in load_labels(path).items()} == {"s00": "human", "s01": "auto"}


def test_screen_rows_are_human_and_scores_carry_the_source(tmp_path):
    data, path = _fake_brain(tmp_path / "b"), tmp_path / "labels.csv"
    run_auto(data, path, _runner(GOOD), lambda s: None, n=4)
    score_sessions(data)
    keys = iter(["b", "q"])
    run_label(data, path, _runner(GOOD), lambda: next(keys), lambda s: None, n=4)
    got = labelled_scores(data, path, with_source=True)
    assert sorted(g[3] for g in got) == ["auto", "auto", "auto", "human"]
    assert all(len(g) == 3 for g in labelled_scores(data, path))
    assert [g[2] for g in got if g[3] == "human"] == [0.0]


def test_cli_label_auto_wiring(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    seen = {}
    monkeypatch.setattr(cli, "parse_with_config", lambda cfg: None)
    monkeypatch.setattr(cli, "run_label", lambda *a, **k: pytest.fail("screen must not run with --auto"))
    monkeypatch.setattr(cli, "run_auto", lambda brain, path, **kw: seen.update(path=path, kw=kw) or
                        {"labelled": 5, "kept": 1, "skipped": 2, "total": 8})
    assert cli.main(["forge", "label", "--auto", "--seed", "4"]) == 0
    assert seen["path"] == tmp_path / "data" / "eval" / "labels.csv" and seen["kw"]["seed"] == 4
    assert "labelled=5 kept=1 skipped=2 of 8" in capsys.readouterr().out


# ---- judge state

def test_judge_state_uncalibrated_until_human_label_or_feedback(tmp_path):
    cfg = {"data_dir": tmp_path / "data", "lab_repo": tmp_path / "lab"}
    assert judge_state(cfg) == "uncalibrated"
    save_label(labels_path(cfg["data_dir"]), _row("s00", source="auto"))
    assert judge_state(cfg) == "uncalibrated"
    for i in range(1, 20):  # 19 human labels are still not a calibration
        save_label(labels_path(cfg["data_dir"]), _row(f"s{i:02}", source="human", human="1"))
        assert judge_state(cfg) == "uncalibrated"
    save_label(labels_path(cfg["data_dir"]), _row("s20", source="human", human="1"))
    assert judge_state(cfg) == "calibrated"
    cfg2 = {"data_dir": tmp_path / "data2", "lab_repo": tmp_path / "lab"}
    (tmp_path / "lab" / "feedback").mkdir(parents=True)
    assert judge_state(cfg2) == "uncalibrated"
    (tmp_path / "lab" / "feedback" / "2026-11.md").write_text("x", encoding="utf-8")
    assert judge_state(cfg2) == "uncalibrated"  # a file the strict reader rejects does not count
    (tmp_path / "lab" / "feedback" / "2026-11.md").write_text(
        "source: monthly check-in, human feedback, high weight\nfeeling: same\n\nok\n", encoding="utf-8")
    assert judge_state(cfg2) == "calibrated"


def _stub_status(monkeypatch):
    monkeypatch.setattr(cli, "parse_with_config", lambda cfg: None)
    monkeypatch.setattr(cli, "score_sessions", lambda d: None)
    monkeypatch.setattr(cli, "skill_report", lambda *a: {
        "never_used": [], "used": [], "unmatched_commands": 0,
        "tokens": {"total_unused": 0, "mean_per_session": 0, "sessions": 0}})
    monkeypatch.setattr(cli, "skill_status", lambda *a, **k: {"skills": [], "never_used": [], "baseline": None})


def test_status_shows_the_judge_line_in_text_and_json(tmp_path, monkeypatch, capsys):
    _stub_status(monkeypatch)
    cfg = {"data_dir": tmp_path / "data", "lab_repo": tmp_path / "lab"}
    cli.run_status(cfg)
    assert "judge: uncalibrated" in capsys.readouterr().out.splitlines()
    for i in range(20):
        save_label(labels_path(cfg["data_dir"]), _row(f"s{i}", source="human", human="1"))
    cli.run_status(cfg, as_json=True)
    assert json.loads(capsys.readouterr().out)["judge"] == "calibrated"


# ---- F34 report

def test_report_has_the_judge_line_and_the_deny_list_stays_quiet(tmp_path):
    data = make_brain(tmp_path / "data")
    c = sqlite3.connect(brain_path(data))  # requests that use the new template words must not block
    c.execute("INSERT INTO request(session_id, text) VALUES((SELECT session_id FROM session LIMIT 1), "
              "'the judge is uncalibrated and calibrated')")
    c.commit()
    c.close()
    cfg = {"data_dir": data, "lab_repo": tmp_path / "lab"}
    text, why = R.build_report(data, "2026-11", cfg)
    assert why == [] and "judge: uncalibrated" in text.splitlines()
    assert "judge" in R.template_words() and "calibrated" in R.template_words()
    for i in range(20):
        save_label(labels_path(data), _row(f"s{i}", source="human", human="1"))
    text, why = R.build_report(data, "2026-11", cfg)
    assert why == [] and "judge: calibrated" in text.splitlines()


def test_report_still_blocks_a_real_request_word_next_to_the_judge_line(tmp_path):
    data = make_brain(tmp_path / "data")
    text, why = R.build_report(data, "2026-11", {"data_dir": data, "lab_repo": tmp_path / "lab", "embedder": "quokka"})
    assert why == ["request or project word"] and "judge: uncalibrated" in text


# ---- tune

def test_spearman_with_ties_matches_a_hand_computed_case():
    # ranks a = [1, 2.5, 2.5, 4], b = [1, 3, 2, 4]; cov 4.5, var 4.5 and 5 -> 4.5 / sqrt(22.5)
    assert tune.spearman([1, 2, 2, 3], [1, 3, 2, 4]) == pytest.approx(0.948683, abs=1e-6)
    assert tune.spearman([1, 2, 3], [10, 20, 30]) == 1.0 and tune.spearman([1, 2, 3], [3, 2, 1]) == -1.0
    assert tune.spearman([1, 1, 1], [1, 2, 3]) is None and tune.spearman([1], [1]) is None
    assert tune._ranks([5, 1, 5, 5]) == [3.0, 1.0, 3.0, 3.0]


def _tune_brain(tmp_path, n=24):
    """Label follows corrections: 0 good, 1 meh, 2 or more bad."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(brain_path(tmp_path))
    conn.executescript(SCHEMA)
    path = labels_path(tmp_path)
    for i in range(n):
        sid = f"s{i:02d}"
        conn.execute("INSERT INTO session(session_id, archive_path, project, n_requests) VALUES(?,?,?,?)",
                     (sid, sid, f"p{i % 6}", 3))
        ncor = i % 4
        for _ in range(ncor):
            conn.execute("INSERT INTO correction(session_id, text) VALUES(?,?)", (sid, "no"))
        if ncor == 0:
            conn.execute("INSERT INTO outcome_signal(session_id, kind) VALUES(?,?)", (sid, "commit"))
        save_label(path, _row(sid, {0: "good", 1: "meh", 2: "bad", 3: "bad"}[ncor]))
    conn.commit()
    conn.close()
    return tmp_path


def test_tune_splits_14_6_is_deterministic_and_stays_in_the_band(tmp_path):
    data = _tune_brain(tmp_path / "d", n=20)
    score_sessions(data)
    cfg = {"data_dir": data, "lab_repo": tmp_path / "lab"}
    a, b = tune.tune(data, cfg, seed=1), tune.tune(data, cfg, seed=1)
    assert a == b and a["n"] == {"total": 20, "fit": 14, "heldout": 6} and a["label_sources"] == {"auto": 20}
    assert a["judge_state"] == "uncalibrated" and a["advisory"] and a["provisional"]
    for k, v in a["weights"].items():
        d = FORGE_WEIGHTS[k]
        assert min(d * 0.5, d * 1.5) - 1e-9 <= v <= max(d * 0.5, d * 1.5) + 1e-9
    assert set(a["weights"]) <= set(FORGE_WEIGHTS) and "delegation_start" not in a["weights"]
    assert a["spearman"]["fit"]["fitted"] >= a["spearman"]["fit"]["defaults"]
    assert tune.tune(data, cfg, seed=2)["n"] == a["n"]


def test_tune_with_fewer_than_20_labels_writes_nothing(tmp_path, capsys):
    data = _tune_brain(tmp_path / "d", n=19)
    score_sessions(data)
    cfg = {"data_dir": data, "lab_repo": tmp_path / "lab"}
    assert tune.tune(data, cfg)["status"] == "too_few_labels"
    assert tune.run_tune(cfg) == 1
    assert not (data / "eval" / "weights_recommendation.json").exists()
    assert "only 19 labelled sessions" in capsys.readouterr().out


def test_tune_writes_advice_only_and_never_touches_live_weights(tmp_path, capsys):
    data = _tune_brain(tmp_path / "d", n=22)
    cfg = {"data_dir": data, "lab_repo": tmp_path / "lab"}
    before = dict(FORGE_WEIGHTS)
    assert tune.run_tune(cfg) == 0
    rec = json.loads((data / "eval" / "weights_recommendation.json").read_text(encoding="utf-8"))
    assert {"weights", "defaults", "spearman", "n", "label_sources", "judge_state"} <= set(rec)
    assert FORGE_WEIGHTS == before
    out = capsys.readouterr().out
    assert "advisory" in out and "held-out" in out and "live weights unchanged" in out


def test_tune_source_never_writes_config_or_defaults():
    src = open(tune.__file__, encoding="utf-8").read()
    assert "config.toml" not in src and "FORGE_WEIGHTS.update" not in src and "forge_weights(" not in src


def test_cli_tune_and_judge_check_wiring(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    seen = []
    monkeypatch.setattr(cli, "parse_with_config", lambda cfg: None)
    monkeypatch.setattr(cli, "run_tune", lambda cfg, seed: seen.append(("tune", seed)) or 0)
    monkeypatch.setattr(cli, "run_judge_check", lambda cfg, seed: seen.append(("jc", seed)) or 0)
    assert cli.main(["forge", "tune", "--seed", "2"]) == 0 and cli.main(["forge", "judge-check"]) == 0
    assert seen == [("tune", 2), ("jc", 0)]


# ---- judge-check

SID = "cccccccc-0000-0000-0000-000000000001"
HOOK = "<local-command-caveat>hookword fragment</local-command-caveat>"


def _jc_brain(tmp_path, corrections=True):
    root = tmp_path / "projects"
    objs = [user(SID, "please fix the parser module today"), text_reply(SID, "done it")]
    objs += [user(SID, "ok"), user(SID, HOOK), user(SID, "go on"), text_reply(SID, "more done")]
    if corrections:
        objs += [user(SID, "no that is wrong, redo the parser"), text_reply(SID, "redone")]
    objs += [user(SID, "now add the tests for the parser"), text_reply(SID, "added")]
    write_jsonl(root / PROJ / f"{SID}.jsonl", objs)
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    return data


def _yn(prompt):
    msg = prompt.split("Message: ", 1)[1]
    if prompt.startswith(judgecheck.F7_PROMPT[:30]):
        return "Yes." if "parser" in msg else "no"
    return "yes" if "wrong" in msg else "No"


def test_judge_check_computes_precision_and_recall_from_the_answers(tmp_path):
    data = _jc_brain(tmp_path)
    res = judgecheck.judge_check(data, data / "archive", _yn)
    f7, f8 = res["f7"], res["f8"]
    assert res["provisional"] and res["source"] == "auto"
    assert f7["accepted"]["asked"] == 3 and f7["precision"] == 1.0   # three kept, all mention the parser
    assert f7["rejected"]["asked"] >= 2 and f7["recall"] == 1.0      # ok / hook / go on are not real requests
    assert f8["accepted"]["asked"] == 1 and f8["precision"] == 1.0
    assert f8["rejected"]["asked"] == 2 and f8["recall"] == 1.0
    assert f7["meets_threshold"] and f8["meets_threshold"]


def test_judge_check_rates_reflect_wrong_answers(tmp_path):
    data = _jc_brain(tmp_path)
    res = judgecheck.judge_check(data, data / "archive", _runner("yes"))  # says yes to everything
    assert res["f7"]["precision"] == 1.0 and res["f7"]["recall"] == 0.0 and not res["f7"]["meets_threshold"]
    assert res["f8"]["precision"] == 1.0 and res["f8"]["recall"] == 0.0
    bad = judgecheck.judge_check(data, data / "archive", _runner("maybe", RuntimeError("x")))
    assert bad["f7"]["precision"] is None and bad["f7"]["accepted"]["unusable"] == 3 and not bad["f7"]["meets_threshold"]


def test_judge_check_is_seeded_and_capped(tmp_path):
    data = _jc_brain(tmp_path)
    p = judgecheck.pools(data, sample_sessions(data)[0], data / "archive")
    assert all(len(t) <= judgecheck.CAP for v in p.values() for t in v)
    seen, again = [], []
    judgecheck.judge_check(data, data / "archive", lambda pr: seen.append(pr) or "yes", seed=3)
    judgecheck.judge_check(data, data / "archive", lambda pr: again.append(pr) or "yes", seed=3)
    assert seen == again and seen


def test_judge_check_without_corrections_fails_clearly(tmp_path, capsys):
    data = _jc_brain(tmp_path, corrections=False)
    with pytest.raises(judgecheck.JudgeCheckError, match="no flagged messages"):
        judgecheck.judge_check(data, data / "archive", _yn)
    assert judgecheck.run_judge_check({"data_dir": data}, runner=_yn) == 1
    assert "no flagged messages" in capsys.readouterr().out
    assert not (data / "eval" / "judgecheck.json").exists()


def test_judge_check_output_has_numbers_only(tmp_path, capsys):
    data = _jc_brain(tmp_path)
    assert judgecheck.run_judge_check({"data_dir": data}, runner=_yn) == 0
    out = capsys.readouterr().out
    saved = (data / "eval" / "judgecheck.json").read_text(encoding="utf-8")
    for t in ("parser", "wrong", "hookword", "tests", "please"):
        assert t not in out and t not in saved
    assert json.loads(saved)["provisional"] is True and "precision=" in out and "recall=" in out


def test_judge_check_uses_the_same_safe_claude_call_as_labels():
    assert judgecheck.claude_runner is label.claude_runner


def test_tune_grid_never_leaves_the_50_percent_band():
    assert max(abs(s) for s in tune.STEPS) <= 0.5 and 0.0 in tune.STEPS


def test_judge_check_pools_are_scrubbed_and_cut(tmp_path):
    secret = "gh" + "p_" + ("aB3dE5gH7j" * 4)[:36]  # built at runtime, no token literal in the file
    root = tmp_path / "projects"
    write_jsonl(root / PROJ / f"{SID}.jsonl", [user(SID, f"please fix {secret} " + "word " * 400), text_reply(SID, "ok")])
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    kept = judgecheck.pools(data, [SID], data / "archive")["kept"]
    assert len(kept) == 1 and len(kept[0]) <= judgecheck.CAP and secret not in kept[0] and "[SECRET:" in kept[0]
