"""Per-user model advisor (specs/model-routing.md, advisor A1 to A7). Local, no model, no network."""
import json

import pytest
from conftest import text_reply, user, write_jsonl
from mozuk import cli
from mozuk.archive import archive_tree
from mozuk.forge import advisor
from mozuk.forge.parse import parse_archive
from mozuk.forge.score import score_sessions


# ---------------------------------------------------------------- A1 task type

@pytest.mark.parametrize("text,task", [
    ("make the landing page hero nicer", "ui"), ("смени цвета на бутона", "ui"), ("smeni dizaina na stranicata", "ui"),
    ("fix the crash on login", "bugfix"), ("оправи грешката при вход", "bugfix"), ("opravi greshkata", "bugfix"),
    ("deploy it with docker", "infra"), ("качи го на сървъра", "infra"), ("kachi go na sarvara", "infra"),
    ("write a script to rename files", "script"), ("напиши скрипт за преименуване", "script"),
    ("napishi skript", "script"),
    ("update the readme", "docs"), ("напиши документация", "docs"), ("napishi dokumentaciq", "docs"),
    ("compare these two libraries", "research"), ("сравни двете библиотеки", "research"), ("sravni dvete", "research"),
    ("give me ideas for the game", "brainstorm"), ("дай ми идеи за играта", "brainstorm"), ("dai mi idei", "brainstorm"),
    ("hello, how are you today", "other"),
])
def test_classify_each_type_in_three_scripts(text, task):
    assert advisor.classify([text]) == task


def test_classify_reads_only_the_first_three_requests():
    assert advisor.classify(["hello", "thanks", "ok then", "fix the crash", "fix the bug"]) == "other"


# ---------------------------------------------------------------- A2 main model

def _asst(model, side=False):
    return json.dumps({"type": "assistant", "isSidechain": side, "message": {"model": model, "content": []}})


def test_main_model_is_the_most_frequent_main_thread_family():
    lines = [_asst("claude-opus-4-5")] * 3 + [_asst("claude-haiku-4-5")] + [_asst("claude-haiku-4-5", True)] * 5 \
        + [_asst("<synthetic>")] * 4 + ['{"type": "user"}', "not json"]
    assert advisor.main_model(lines) == ("opus", 4)
    assert advisor.main_model([]) == ("unknown", 0)


# ---------------------------------------------------------------- A3 outcome

def test_outcome_moves_with_praise_redo_and_is_clamped():
    assert advisor.outcome(0.5, 1, 0, 0, False) == pytest.approx(0.6)
    assert advisor.outcome(0.5, 0, 0, 1, False) == pytest.approx(0.4)
    assert advisor.outcome(None, 0, 0, 0, True) == pytest.approx(0.4)
    assert advisor.outcome(0.95, 5, 0, 0, False) == 1.0  # praise capped at +0.2, then clamped
    assert advisor.outcome(0.1, 0, 5, 5, True) == 0.0


# ---------------------------------------------------------------- fixture: a fake brain from fake sessions

def _sess(root, sid, model, turns, day):
    objs = []
    for who, text in turns:
        o = user(sid, text) if who == "u" else text_reply(sid, text)
        if who == "a":
            o["message"]["model"] = model
        o["timestamp"] = f"2026-11-{day:02d}T10:00:00.000Z"
        objs.append(o)
    write_jsonl(root / "demo" / f"{sid}.jsonl", objs)


GOOD = [("u", "make the landing page hero nicer"), ("a", "done"), ("u", "perfect")]
BAD = [("u", "make the landing page hero nicer"), ("a", "done"), ("u", "redo the header please"), ("a", "redone")]
SECRET = "make the landing page hero nicer"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "missing.toml"))
    root = tmp_path / "projects"
    for i in range(6):  # opus: 5 of 6 ui sessions went well
        _sess(root, f"o-{i}", "claude-opus-4-5", GOOD if i < 5 else BAD, i + 1)
    for i in range(5):  # sonnet: 1 of 5
        _sess(root, f"s-{i}", "claude-sonnet-4-5", GOOD if i == 0 else BAD, i + 10)
    _sess(root, "h-0", "claude-haiku-4-5", [("u", "fix the crash on login"), ("a", "fixed")], 20)
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    score_sessions(data)
    return tmp_path, data


def _cfg_file(tmp_path, monkeypatch, body):
    p = tmp_path / "c.toml"
    p.write_text(body, "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(p))
    return p


def test_sessions_record_task_model_and_outcome(world):
    _, data = world
    rows = {r["session"]: r for r in advisor.sessions(data)}
    assert len(rows) == 12
    assert rows["o-0"]["task"] == "ui" and rows["o-0"]["model"] == "opus" and rows["o-0"]["outcome"] >= advisor.WENT_WELL
    assert rows["s-1"]["model"] == "sonnet" and rows["s-1"]["outcome"] < advisor.WENT_WELL
    assert rows["h-0"]["task"] == "bugfix" and rows["h-0"]["model"] == "haiku"


def test_unchanged_archive_files_are_read_once(world, monkeypatch):
    _, data = world
    advisor.sessions(data)
    monkeypatch.setattr(advisor, "_read", lambda p: (_ for _ in ()).throw(AssertionError("read again")))
    assert len(advisor.sessions(data)) == 12


# ---------------------------------------------------------------- A4 scoreboard

def _rows(task, model, outcomes, day0=1):
    return [{"session": f"{model}-{task}-{i}", "started": f"2026-11-{day0 + i:02d}", "task": task, "model": model,
             "outcome": o} for i, o in enumerate(outcomes)]


def test_scoreboard_shows_numbers_from_n_sessions_only():
    board = advisor.scoreboard(_rows("ui", "opus", [0.7] * 5) + _rows("ui", "sonnet", [0.7] * 4))
    text = "\n".join(advisor.render(board, 5))
    assert "Opus       sessions   5  went well   5  mean 0.70" in text
    assert "Sonnet     sessions   4  not enough data" in text
    assert "not enough data" not in "\n".join(advisor.render(board, 4))


# ---------------------------------------------------------------- A5, A7 advise

def test_advise_off_by_default_shows_no_suggestion(world, capsys):
    assert cli.main(["models", "advise", "--task", "redesign the pricing page layout"]) == 0
    out = capsys.readouterr().out
    assert "scoreboard" in out and "advisor is off" in out and "suggested:" not in out


def test_advise_suggests_with_evidence_and_no_chat_text(world, capsys, monkeypatch):
    tmp, _ = world
    p = _cfg_file(tmp, monkeypatch, '[models]\nadvisor = "suggest"\n')
    before = p.read_text("utf-8")
    assert cli.main(["models", "advise", "--task", "redesign the pricing page layout"]) == 0
    out = capsys.readouterr().out
    assert "task type: ui" in out and "suggested: Opus" in out
    assert "Opus: 5 of 6 ui sessions went well" in out
    assert "Sonnet     sessions   5  went well   1" in out
    assert "Haiku      sessions   1  not enough data" in out
    assert "no public prior" in out
    assert SECRET not in out and "redo the header" not in out and "pricing page" not in out
    assert p.read_text("utf-8") == before  # never writes the config


def test_no_data_and_no_prior_says_so(world, capsys, monkeypatch):
    tmp, _ = world
    _cfg_file(tmp, monkeypatch, '[models]\nadvisor = "suggest"\n')
    assert cli.main(["models", "advise", "--task", "update the readme"]) == 0
    out = capsys.readouterr().out
    assert "suggested: none" in out and "no public prior for this task type" in out


def test_n_comes_from_config(world, capsys, monkeypatch):
    tmp, _ = world
    _cfg_file(tmp, monkeypatch, '[models]\nadvisor = "suggest"\nadvisor_min_sessions = 7\n')
    assert cli.main(["models", "advise", "--task", "make the button bigger"]) == 0
    out = capsys.readouterr().out
    assert "suggested: none" in out and "not enough data (12 sessions" not in out and "need 7" in out


def test_bad_setting_is_a_clear_error(world, capsys, monkeypatch):
    tmp, _ = world
    _cfg_file(tmp, monkeypatch, '[models]\nadvisor = "bogus"\n')
    assert cli.main(["models", "advise"]) == 2
    assert "use off or suggest" in capsys.readouterr().out


def test_shipped_priors_are_empty_and_a_real_entry_is_used(tmp_path):
    assert advisor.load_priors() == {}
    shipped = json.loads(advisor.PRIORS_FILE.read_text("utf-8"))
    assert shipped["version"] == 1 and shipped["priors"] == {}
    p = tmp_path / "pri.json"
    p.write_text(json.dumps({"version": 1, "priors": {"docs": {"ranking": ["claude-sonnet-4-5"], "source": "src-x",
                                                              "date": "2026-11"}}}), "utf-8")
    a = advisor.advise({}, "docs", 5, advisor.load_priors(p))
    assert a["model"] == "sonnet" and a["basis"] == "prior" and "public data, 2026-11" in a["evidence"]
    p.write_text(json.dumps({"priors": {"docs": {"ranking": ["opus"]}}}), "utf-8")
    with pytest.raises(advisor.AdvisorError):
        advisor.load_priors(p)


def test_plain_models_command_still_lists_steps(world, capsys):
    assert cli.main(["models"]) == 0
    assert "preset:" in capsys.readouterr().out


# ---------------------------------------------------------------- A6 backtest

def _holds(task):
    return _rows(task, "opus", [0.8] * 6, 1) + _rows(task, "sonnet", [0.3] * 6, 7) \
        + _rows(task, "opus", [0.8] * 3, 20) + _rows(task, "sonnet", [0.3] * 3, 25)


def test_backtest_where_advice_holds_passes():
    # MIN_TYPES = 3 (Doan, 2026-12-16): the same holding advice, now over three task types
    rows = _holds("ui") + _holds("api") + _holds("docs")
    r = advisor.backtest(rows, 5)
    assert (r["task_types"], r["matches"], r["share"], r["passed"]) == (3, 3, 1.0, True)


def test_backtest_one_task_type_is_not_enough_even_at_full_share():
    r = advisor.backtest(_holds("ui"), 5)
    assert (r["task_types"], r["matches"], r["share"], r["passed"]) == (1, 1, 1.0, False)


def test_backtest_where_advice_flips_fails():
    rows = _rows("ui", "opus", [0.8] * 6, 1) + _rows("ui", "sonnet", [0.3] * 6, 7) \
        + _rows("ui", "opus", [0.2] * 3, 20) + _rows("ui", "sonnet", [0.9] * 3, 25)
    r = advisor.backtest(rows, 5)
    assert (r["task_types"], r["matches"], r["share"], r["passed"]) == (1, 0, 0.0, False)


def test_backtest_cli_prints_numbers_only(world, capsys):
    assert cli.main(["models", "backtest"]) == 0
    out = capsys.readouterr().out
    assert "share:" in out and "gate 0.70" in out and SECRET not in out


def test_backtest_needs_the_advised_model_and_a_rival_later():
    rows = _rows("ui", "opus", [0.8] * 6, 1) + _rows("ui", "sonnet", [0.3] * 6, 7) + _rows("ui", "sonnet", [0.9] * 6, 20)
    r = advisor.backtest(rows, 5)
    assert (r["task_types"], r["share"], r["passed"]) == (0, 0.0, False)
