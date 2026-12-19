"""F4 coverage health (specs/f4-coverage-health.md): R1-R8."""
import json
import os
import statistics
import time
from pathlib import Path

import pytest

from mozuk import coverage, doctor
from mozuk.archive import ensure_schema
from mozuk.index_db import open_index

DAY = 86400
NOW = 1_800_000_000.0
MARK = "ZQXMARK-7731"  # must never show up in any F4 output (R7)


def make_cfg(tmp_path, on=True, user_days=None):
    claude = tmp_path / "claude"
    claude.mkdir(exist_ok=True)
    if user_days is not None:
        (claude / "settings.json").write_text(json.dumps({"cleanupPeriodDays": user_days}), encoding="utf-8")
    cfg = {"data_dir": tmp_path / "data", "projects_root": tmp_path / "projects", "claude_home": claude,
           "f4": {"enabled": on}}
    (tmp_path / "projects").mkdir(exist_ok=True)
    return cfg


def session(cfg, name, age_days, cwd=None, project=f"proj-{MARK}", size=100):
    folder = Path(cfg["projects_root"]) / project
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"{name}-{MARK}.jsonl"
    first = json.dumps({"cwd": str(cwd) if cwd else f"/work/{MARK}", "message": f"secret task {MARK}"})
    f.write_text(first + "\n" + "x" * max(0, size - len(first) - 1), encoding="utf-8")
    t = NOW - age_days * DAY
    os.utime(f, (t, t))
    return f


def archive(cfg, f, done=None):
    conn = open_index(cfg["data_dir"])
    ensure_schema(conn)
    with conn:
        conn.execute("INSERT OR REPLACE INTO file VALUES(?,?,?,?,?,?,0,'',?,1)",
                     (str(f), f.stem, "p", "a.zst", "main", f.stat().st_size if done is None else done, f.stat().st_mtime))
    conn.close()


# R1
def test_coverage_counts_only_fully_archived_recent_sessions(tmp_path):
    cfg = make_cfg(tmp_path)
    fs = [session(cfg, f"s{i}", 1) for i in range(5)]
    for f in fs[:3]:
        archive(cfg, f)
    archive(cfg, fs[3], done=10)  # half archived counts as not archived
    session(cfg, "old", 45)  # outside the 30 days: not in the number
    assert coverage.coverage(cfg, NOW) == {"recent": 5, "archived": 3, "pct": 60}


def test_coverage_with_no_sessions_is_100(tmp_path):
    assert coverage.coverage(make_cfg(tmp_path), NOW)["pct"] == 100


# R2
@pytest.mark.parametrize("user_days, ages, due", [
    (3650, [1, 25, 29], []),
    (30, [1, 25, 29], [1.0, 5.0]),
    (7, [1, 25, 29], [0.0, 0.0, 6.0]),
    (None, [1, 25, 29], [1.0, 5.0]),  # not set: Claude Code's default 30
])
def test_near_deletion_table(tmp_path, user_days, ages, due):
    cfg = make_cfg(tmp_path, user_days=user_days)
    for i, a in enumerate(ages):
        session(cfg, f"s{i}", a)
    assert [round(x, 3) for x in coverage.near_deletion(cfg, NOW)] == due


def test_near_deletion_skips_archived_and_uses_lower_project_value(tmp_path):
    cfg = make_cfg(tmp_path, user_days=3650)
    repo = tmp_path / "repo"
    (repo / ".claude").mkdir(parents=True)
    (repo / ".claude" / "settings.local.json").write_text(json.dumps({"cleanupPeriodDays": 10}), encoding="utf-8")
    a = session(cfg, "a", 5, cwd=repo)
    b = session(cfg, "b", 6, cwd=repo)
    archive(cfg, a)
    assert [round(x) for x in coverage.near_deletion(cfg, NOW)] == [4]
    assert b.exists()


# R3
def test_export_age_three_states(tmp_path):
    cfg = make_cfg(tmp_path)
    assert coverage.export_age(cfg, NOW) is None  # no index at all
    conn = open_index(cfg["data_dir"])
    ensure_schema(conn)
    conn.close()
    assert coverage.export_age(cfg, NOW) is None  # index, never imported
    conn = open_index(cfg["data_dir"])
    with conn:
        conn.execute("INSERT INTO file VALUES('claude-ai','claude-ai','claude-ai','claude-ai/records.jsonl.zst',"
                     "'claude-ai',500,100,'',?,1)", (NOW - 40 * DAY,))
    conn.close()
    assert round(coverage.export_age(cfg, NOW)) == 40


# R4
def test_doctor_rows_absent_when_off(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path, on=False)
    session(cfg, "s", 29)
    assert coverage.doctor_rows(cfg, NOW) == []
    names = [c.name for c in doctor.run_checks({**cfg, "backup_repo": tmp_path / "b", "backup_backend": "local"},
                                                now=NOW)]
    assert not {"coverage", "near deletion", "claude.ai export"} & set(names)


def test_doctor_rows_warn_never_fail(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    session(cfg, "s", 29)
    checks = [c for c in doctor.run_checks({**cfg, "backup_repo": tmp_path / "b", "backup_backend": "local"}, now=NOW)
              if c.name in ("coverage", "near deletion", "claude.ai export")]
    assert [c.name for c in checks] == ["coverage", "near deletion", "claude.ai export"]
    assert all(c.warn for c in checks)
    cov, near, exp = checks
    assert cov.ok is False and "0% of your work: 1 of 1 session" in cov.detail and cov.fix == "mozuk archive"
    assert near.ok is False and "1 session not archived yet" in near.detail and "--fix-cleanup" in near.fix
    assert exp.ok is None


def test_doctor_rows_all_ok(tmp_path):
    cfg = make_cfg(tmp_path, user_days=3650)
    archive(cfg, session(cfg, "s", 1))
    cov, near, _ = coverage.doctor_rows(cfg, NOW)
    assert cov[1] is True and near[1] is True


# R5
def test_handoff_line_once_per_day_and_none_when_all_archived(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    f = session(cfg, "s", 28)
    line = coverage.handoff_line(cfg, NOW)
    assert line and "1 session not archived yet" in line and len(line) < 200
    coverage.mark_shown(cfg, NOW)
    assert coverage.handoff_line(cfg, NOW + 60) is None  # same day: once
    assert coverage.handoff_line(cfg, NOW + DAY) is not None  # next day: again
    archive(cfg, f)
    assert coverage.handoff_line(cfg, NOW + DAY) is None


def test_handoff_line_off(tmp_path):
    cfg = make_cfg(tmp_path, on=False, user_days=30)
    session(cfg, "s", 28)
    assert coverage.handoff_line(cfg, NOW) is None


# R6
def test_fix_cleanup_yes_writes_backup_then_change(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    path = cfg["claude_home"] / "settings.json"
    out = []
    assert coverage.fix_cleanup(cfg, ask=lambda q: "y", out=out.append) == 0
    assert json.loads(path.read_text())["cleanupPeriodDays"] == 3650
    assert json.loads((path.parent / "settings.json.bak").read_text())["cleanupPeriodDays"] == 30
    assert any("+  \"cleanupPeriodDays\": 3650" in line for line in "\n".join(out).splitlines())


def test_fix_cleanup_no_changes_nothing(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    path = cfg["claude_home"] / "settings.json"
    before = path.read_bytes()
    assert coverage.fix_cleanup(cfg, ask=lambda q: "n", out=lambda s: None) == 0
    assert path.read_bytes() == before
    assert not (path.parent / "settings.json.bak").exists()


def test_fix_cleanup_keeps_other_keys(tmp_path):
    cfg = make_cfg(tmp_path)
    path = cfg["claude_home"] / "settings.json"
    path.write_text(json.dumps({"model": "opus", "enabledPlugins": {"a@b": True}}), encoding="utf-8")
    coverage.fix_cleanup(cfg, ask=lambda q: "yes", out=lambda s: None)
    data = json.loads(path.read_text())
    assert data == {"model": "opus", "enabledPlugins": {"a@b": True}, "cleanupPeriodDays": 3650}


@pytest.mark.parametrize("text", ['{\n  // comment\n  "cleanupPeriodDays": 30\n}\n', "[1, 2]"])
def test_fix_cleanup_leaves_odd_files_alone(tmp_path, text):
    cfg = make_cfg(tmp_path)
    path = cfg["claude_home"] / "settings.json"
    path.write_text(text, encoding="utf-8")
    out = []
    assert coverage.fix_cleanup(cfg, ask=lambda q: pytest.fail("must not ask"), out=out.append) == 1
    assert path.read_text(encoding="utf-8") == text
    assert "left alone" in out[0]


def test_fix_cleanup_off(tmp_path):
    cfg = make_cfg(tmp_path, on=False, user_days=30)
    out = []
    assert coverage.fix_cleanup(cfg, ask=lambda q: pytest.fail("must not ask"), out=out.append) == 1
    assert "F4 is off" in out[0]


def test_fix_cleanup_already_high(tmp_path):
    cfg = make_cfg(tmp_path, user_days=3650)
    out = []
    assert coverage.fix_cleanup(cfg, ask=lambda q: pytest.fail("must not ask"), out=out.append) == 0
    assert "nothing to change" in out[0]


# R7
def test_no_session_text_path_or_title_in_any_output(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    for i in range(3):
        session(cfg, f"s{i}", 28)
    texts = [str(coverage.coverage(cfg, NOW)), str(coverage.near_deletion(cfg, NOW)),
             str(coverage.doctor_rows(cfg, NOW)), str(coverage.handoff_line(cfg, NOW))]
    assert all(MARK not in t for t in texts)


# R8 (local only: the timing is meant for the real machine, CI runners vary)
@pytest.mark.skipif(os.environ.get("CI") == "true", reason="timing check runs locally only")
def test_handoff_line_is_fast(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    for i in range(300):
        session(cfg, f"s{i}", i % 40, project=f"p{i % 20}")
    times = []
    for _ in range(5):
        t = time.perf_counter()
        coverage.handoff_line(cfg, NOW)
        times.append(time.perf_counter() - t)
    assert statistics.median(times) < 0.05


# R5 through the real session-start handoff
def test_session_start_handoff_shows_the_line_once(tmp_path, monkeypatch, capsys):
    from mozuk import hook
    from tests.test_handoff import seed
    conf = tmp_path / "config.toml"
    conf.write_text("[f4]\nenabled = true\n", encoding="utf-8")
    claude = tmp_path / "claude"
    claude.mkdir()
    (claude / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 30}), encoding="utf-8")
    proj = tmp_path / "projects" / "p"
    proj.mkdir(parents=True)
    f = proj / "s.jsonl"
    f.write_text(json.dumps({"cwd": "/x"}) + "\n", encoding="utf-8")
    t = time.time() - 28 * DAY
    os.utime(f, (t, t))
    for var, val in (("MOZUK_DATA", tmp_path / "data"), ("MOZUK_CONFIG", conf), ("MOZUK_PROJECTS", tmp_path / "projects"),
                     ("MOZUK_CLAUDE_HOME", claude)):
        monkeypatch.setenv(var, str(val))
    monkeypatch.setattr(hook, "_take_lock", lambda lock: False)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    seed(repo)
    assert hook.session_start() == 0
    first = capsys.readouterr().out
    assert "1 session not archived yet will be deleted" in first
    assert hook.session_start() == 0
    assert "will be deleted" not in capsys.readouterr().out


# R6 follow-up (Doan, 2026-12-19): the warning, and a number of days as the answer
def _settings(cfg):
    return json.loads((cfg["claude_home"] / "settings.json").read_text())


def test_fix_cleanup_warns_before_it_asks(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    out, seen = [], []
    coverage.fix_cleanup(cfg, ask=lambda q: seen.append(list(out)) or "n", out=out.append)
    assert coverage.CLEANUP_WARNING in seen[0]
    for part in ("stay unscrubbed", "plain text", "kept whatever the value is"):
        assert part in coverage.CLEANUP_WARNING


def test_fix_cleanup_number_answer_writes_that_many_days(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    out = []
    assert coverage.fix_cleanup(cfg, ask=lambda q: "90", out=out.append) == 0
    assert _settings(cfg)["cleanupPeriodDays"] == 90
    assert any('+  "cleanupPeriodDays": 90' in line for line in "\n".join(out).splitlines())
    assert not any("warning:" in line for line in out)
    assert json.loads((cfg["claude_home"] / "settings.json.bak").read_text())["cleanupPeriodDays"] == 30


def test_fix_cleanup_under_default_warns_and_still_writes(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    out = []
    coverage.fix_cleanup(cfg, ask=lambda q: "7", out=out.append)
    assert _settings(cfg)["cleanupPeriodDays"] == 7
    assert any("below Claude Code's own default of 30" in line for line in out)


@pytest.mark.parametrize("bad", ["0", "-5", "9.5", "abc", "1e3", "٣٠"])
def test_fix_cleanup_rejects_what_is_not_a_positive_whole_number(tmp_path, bad):
    cfg = make_cfg(tmp_path, user_days=30)
    before = (cfg["claude_home"] / "settings.json").read_bytes()
    out, asked = [], []
    assert coverage.fix_cleanup(cfg, ask=lambda q: asked.append(q) or bad, out=out.append) == 0
    assert len(asked) == 3 and out[-1] == "not changed"
    assert (cfg["claude_home"] / "settings.json").read_bytes() == before


def test_fix_cleanup_asks_again_after_a_bad_answer(tmp_path):
    cfg = make_cfg(tmp_path, user_days=30)
    answers = iter(["lots", "60"])
    coverage.fix_cleanup(cfg, ask=lambda q: next(answers), out=lambda s: None)
    assert _settings(cfg)["cleanupPeriodDays"] == 60


def test_fix_cleanup_same_number_changes_nothing(tmp_path):
    cfg = make_cfg(tmp_path, user_days=90)
    out = []
    coverage.fix_cleanup(cfg, ask=lambda q: "90", out=out.append)
    assert out[-1] == "nothing to change: cleanupPeriodDays is 90"
    assert not (cfg["claude_home"] / "settings.json.bak").exists()


@pytest.mark.parametrize("answer,expected", [("y", 3650), ("YES", 3650), ("n", None), ("", None), (" 90 ", 90), ("1", 1)])
def test_parse_days(answer, expected):
    assert coverage.parse_days(answer) == expected
