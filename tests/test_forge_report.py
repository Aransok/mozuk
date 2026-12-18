import hashlib
import stat
import sqlite3
import subprocess
from datetime import date
from pathlib import Path

import pytest
from mozuk import cli
from mozuk.config import load_config
from mozuk.forge import report as R
from mozuk.forge.parse import SCHEMA, brain_path

# Canary strings, built at runtime so no fake secret literal is committed.
CANARY_KEY = "sk-" + "ABCDEFGHIJ" * 3
CANARY_PATH = "C:" + "\\Users\\victim\\notes.txt"
CANARY_MAIL = "bob" + "@canary.test"
CANARY_PROJECT = "C--work-zebraledger"
CANARY_SENTENCE = "please frobnicate the quokka spreadsheet"
CANARY_AGENT = "my-quirky-agent"
SID = {"n1": "11111111-aaaa-bbbb-cccc-000000000001", "n2": "11111111-aaaa-bbbb-cccc-000000000002",
       "n3": "11111111-aaaa-bbbb-cccc-000000000003", "o1": "11111111-aaaa-bbbb-cccc-000000000004"}
LAB = "example/lab"


def make_brain(data):
    data.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(brain_path(data))
    c.executescript(SCHEMA)
    c.execute("CREATE TABLE session_score(session_id TEXT PRIMARY KEY, score REAL, breakdown TEXT, weights_version TEXT)")
    c.execute("CREATE TABLE delegation_score(delegation_id INTEGER PRIMARY KEY, session_id TEXT, agent_type TEXT,"
              " score REAL, breakdown TEXT, weights_version TEXT)")
    c.execute("INSERT INTO meta VALUES('parser_version','2')")
    rows = [("n1", CANARY_PROJECT, "2026-11-03T10:00:00Z", 4, 2, 0.7), ("n2", CANARY_PROJECT, "2026-11-10T10:00:00Z", 2, 0, 0.5),
            ("n3", "C--work-other", "2026-11-20T10:00:00Z", 4, 1, 0.3), ("o1", CANARY_PROJECT, "2026-10-05T10:00:00Z", 5, 1, 0.4)]
    for k, proj, started, n_req, n_cor, score in rows:
        sid = SID[k]
        c.execute("INSERT INTO session(session_id, archive_path, project, started) VALUES(?,?,?,?)", (sid, sid, proj, started))
        c.execute("INSERT INTO session_score VALUES(?,?,?,?)", (sid, score, "{}", "x"))
        for i in range(n_req):
            text = f"{CANARY_SENTENCE} {CANARY_PATH} {CANARY_MAIL} {CANARY_KEY}" if (k, i) == ("n1", 0) else "ordinary words here"
            c.execute("INSERT INTO request(session_id, text) VALUES(?,?)", (sid, text))
        for _ in range(n_cor):
            c.execute("INSERT INTO correction(session_id, text) VALUES(?,?)", (sid, "no that is wrong"))
    for k, kind in (("n1", "commit"), ("n2", "commit"), ("n3", "rollback"), ("n1", "tests_passed")):
        c.execute("INSERT INTO outcome_signal(session_id, kind) VALUES(?,?)", (SID[k], kind))
    deleg = [(1, "n1", "general-purpose", "as_is", 0.8), (2, "n1", "general-purpose", None, None),
             (3, "n3", CANARY_AGENT, "redone", 0.3), (4, "o1", "general-purpose", "as_is", 0.5)]
    for did, k, agent, use, score in deleg:
        c.execute("INSERT INTO delegation(id, session_id, agent_type, report_use) VALUES(?,?,?,?)", (did, SID[k], agent, use))
        if score is not None:
            c.execute("INSERT INTO delegation_score VALUES(?,?,?,?,?,?)", (did, SID[k], agent, score, "{}", "x"))
    c.commit()
    c.close()
    return data


GOLDEN = """# Mozuk monthly report 2026-11

sessions: 3 (change +2)
requests: 10 (change +5)
corrections per 100 requests: 30.0 (change +10)
mean outcome score: 0.5 (change +0.1)
projects: 2
sessions by project: P1=2, P2=1

## Outcome signals (sessions with the signal)
signal commit: count 2, share 0.67 (change +2)
signal tests_passed: count 1, share 0.33 (change +1)
signal rollback: count 1, share 0.33 (change +1)
signal error_loop: count 0, share 0.0 (change +0)
signal clean_finish: count 0, share 0.0 (change +0)
signal abandoned: count 0, share 0.0 (change +0)

## Delegations by agent type
agent general-purpose: count 2, mean score 0.8, unknown 1 (change +1)
agent Explore: count 0, mean score -, unknown 0 (change +0)
agent Plan: count 0, mean score -, unknown 0 (change +0)
agent statusline-setup: count 0, mean score -, unknown 0 (change +0)
agent claude-code-guide: count 0, mean score -, unknown 0 (change +0)
agent custom: count 1, mean score 0.3, unknown 0 (change +1)

## Skills
patterns found: n/a
skills drafted: n/a
skills approved: n/a
skills rejected: n/a

## Versions
embedding model: bge-m3
parser version: 2
"""


@pytest.fixture
def data(tmp_path):
    return make_brain(tmp_path / "data")


def test_golden_report_on_fixture(data):
    text, why = R.build_report(data, "2026-11")
    assert why == []
    assert text == GOLDEN


def test_project_line_is_capped_at_ten_plus_others():
    cur = {**R.empty_stats(), "by_project": [5, 4, 3, 3, 2, 2, 2, 1, 1, 1, 1, 1, 1], "sessions": 27}
    line = [ln for ln in R.render("2026-11", cur, R.empty_stats(), {"embedder": "e", "parser": "2"}).splitlines()
            if ln.startswith("sessions by project")][0]
    assert line == "sessions by project: P1=5, P2=4, P3=3, P4=3, P5=2, P6=2, P7=2, P8=1, P9=1, P10=1, others=3"


def test_many_projects_and_a_request_saying_others_do_not_block(data):
    c = sqlite3.connect(brain_path(data))
    for i in range(12):
        c.execute("INSERT INTO session(session_id, archive_path, project, started) VALUES(?,?,?,?)",
                  (f"extra-session-{i}", f"x{i}", f"proj-{i}", "2026-11-15T00:00:00Z"))
        c.execute("INSERT INTO request(session_id, text) VALUES(?,?)", (f"extra-session-{i}", "others sessions commit"))
    c.commit()
    c.close()
    text, why = R.build_report(data, "2026-11")
    assert why == [] and "others=" in text


def test_canaries_never_reach_the_output(data):
    text, why = R.build_report(data, "2026-11")
    assert why == []
    low = text.lower()
    for c in (CANARY_KEY, CANARY_PATH, CANARY_MAIL, CANARY_PROJECT, CANARY_AGENT, "frobnicate", "quokka",
              "spreadsheet", "zebraledger", "notes.txt", "victim", *SID.values()):
        assert c.lower() not in low


def test_embedder_leak_is_caught_by_the_request_word_scan(data):
    text, why = R.build_report(data, "2026-11", {"embedder": "quokka"})
    assert "quokka" in text and why  # the deny-list notices a request word that got into the text
    with pytest.raises(R.ReportBlocked):
        R.write_report(data, "2026-11", text, why)
    assert not (data / "reports").exists()


@pytest.mark.parametrize("bad", ["see C:\\x", "see d:/x", "/Users/someone", "/home/someone", "a\\b", "me@host", "HTTPS://x",
                                 "a" * 20, "Ab1" * 7])
def test_scan_rules_each_block(bad):
    assert R.scan(bad)


@pytest.mark.parametrize("ok", ["sessions: 3 (change +2)", "P1=2, P2=1", "a" * 19, "general-purpose", "n/a"])
def test_scan_lets_template_text_pass(ok):
    assert R.scan(ok) == []


def test_scan_blocks_request_words_ids_and_projects():
    assert R.scan("hello quokka", words={"quokka"}) == ["request or project word"]
    assert R.scan("id 1234-abcd", ids={"1234-abcd"}) == ["project name or id"]


def test_scan_never_returns_the_matched_text():
    assert CANARY_MAIL not in " ".join(R.scan(CANARY_MAIL))


def test_read_only_brain_is_not_modified(data):
    p = brain_path(data)
    before = hashlib.sha256(p.read_bytes()).hexdigest()
    p.chmod(stat.S_IREAD)
    try:
        R.build_report(data, "2026-11")
    finally:
        p.chmod(stat.S_IWRITE | stat.S_IREAD)
    assert hashlib.sha256(p.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("rel", ["src/x.md", "reports/x.md", "../x.md", "reports/monthly/../../x.md", "feedbackx/a.md"])
def test_path_guard_refuses_outside_the_two_folders(tmp_path, rel):
    with pytest.raises(R.ReportBlocked):
        R.guard_path(tmp_path, tmp_path / rel)


@pytest.mark.parametrize("rel", ["reports/monthly/2026-11.md", "feedback/2026-11.md"])
def test_path_guard_allows_the_two_folders(tmp_path, rel):
    assert R.guard_path(tmp_path, tmp_path / rel) == (tmp_path / rel).resolve()


def test_write_report_writes_only_the_month_file(tmp_path):
    p = R.write_report(tmp_path, "2026-11", "x\n")
    assert p == (tmp_path / "reports" / "monthly" / "2026-11.md").resolve()
    assert [f.relative_to(tmp_path).as_posix() for f in tmp_path.rglob("*") if f.is_file()] == ["reports/monthly/2026-11.md"]
    with pytest.raises(ValueError):
        R.write_report(tmp_path, "../evil", "x")


def test_previous_month():
    assert R.previous_month("2026-01") == "2025-12"
    assert R.previous_month("2026-11") == "2026-10"
    assert R.previous_month(today=date(2026, 3, 1)) == "2026-02"
    with pytest.raises(ValueError):
        R.check_month("2026-13")


# ---- push (F35) ----

def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def lab(tmp_path, remote_name=LAB):
    """A repo with one commit and an origin that is a local bare repo named remote_name."""
    bare = tmp_path / "remotes" / (remote_name + ".git")
    bare.mkdir(parents=True)
    git(bare, "init", "-q", "--bare")
    repo = tmp_path / "work"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "core.autocrlf", "false")
    (repo / "README.md").write_text("x\n")
    git(repo, "add", "README.md")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    return repo, bare


def test_push_lands_a_one_file_commit_on_the_remote(tmp_path):
    repo, bare = lab(tmp_path)
    (repo / "other.txt").write_text("staged but unrelated\n")
    git(repo, "add", "other.txt")
    p = R.write_report(repo, "2026-11", GOLDEN)
    assert R.push_report(repo, p, "2026-11", LAB) == "pushed Monthly report 2026-11"
    assert git(bare, "log", "-1", "--format=%s", "main").strip() == "Monthly report 2026-11"
    assert git(bare, "show", "--name-only", "--format=", "main").split() == ["reports/monthly/2026-11.md"]
    assert git(bare, "rev-list", "--count", "main").strip() == "2"
    assert "other.txt" in git(repo, "status", "--short")  # left alone, still staged


def test_push_refuses_when_other_local_commits_are_unpushed(tmp_path):
    """The report is the only thing the scheduled task may push (forge-ship): other work waits for Doan."""
    repo, bare = lab(tmp_path)
    (repo / "work.txt").write_text("local work\n")
    git(repo, "add", "work.txt")
    git(repo, "commit", "-q", "-m", "local work")
    p = R.write_report(repo, "2026-11", GOLDEN)
    with pytest.raises(R.ReportBlocked, match="unpushed"):
        R.push_report(repo, p, "2026-11", LAB)
    assert git(repo, "rev-list", "--count", "HEAD").strip() == "2"  # the report was not committed
    assert git(repo, "status", "--short").startswith("??")
    assert git(bare, "rev-list", "--count", "main").strip() == "1"  # nothing reached the remote


def test_wrong_remote_refuses_and_commits_nothing(tmp_path):
    repo, bare = lab(tmp_path, "Aransok/mozuk")  # the public repo name
    p = R.write_report(repo, "2026-11", GOLDEN)
    with pytest.raises(R.ReportBlocked, match="remote"):
        R.push_report(repo, p, "2026-11", LAB)
    assert git(repo, "rev-list", "--count", "HEAD").strip() == "1"
    assert git(bare, "rev-list", "--count", "main").strip() == "1"
    assert p.exists()


def test_failing_pre_commit_hook_leaves_the_file_uncommitted(tmp_path):
    repo, bare = lab(tmp_path)
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho blocked by hook >&2\nexit 1\n", newline="\n")
    hook.chmod(0o755)
    p = R.write_report(repo, "2026-11", GOLDEN)
    with pytest.raises(R.ReportBlocked, match="commit failed"):
        R.push_report(repo, p, "2026-11", LAB)
    assert p.exists()
    assert git(repo, "rev-list", "--count", "HEAD").strip() == "1"
    assert git(repo, "status", "--short").startswith("??")  # untracked again, nothing staged
    assert git(bare, "rev-list", "--count", "main").strip() == "1"


def test_push_refuses_when_the_file_holds_a_canary(tmp_path):
    repo, bare = lab(tmp_path)
    for leak in (CANARY_MAIL, CANARY_PATH, CANARY_KEY, "see https://example.test"):
        p = R.write_report(repo, "2026-11", GOLDEN + leak + "\n")
        with pytest.raises(R.ReportBlocked, match="deny-list"):
            R.push_report(repo, p, "2026-11", LAB)
    assert git(repo, "rev-list", "--count", "HEAD").strip() == "1"
    assert git(bare, "rev-list", "--count", "main").strip() == "1"


def test_push_refuses_a_path_outside_the_allowed_folders(tmp_path):
    repo, _ = lab(tmp_path)
    (repo / "notes.md").write_text(GOLDEN)
    with pytest.raises(R.ReportBlocked, match="outside"):
        R.push_report(repo, repo / "notes.md", "2026-11", LAB)


def test_dry_run_changes_nothing(tmp_path):
    repo, bare = lab(tmp_path)
    p = R.write_report(repo, "2026-11", GOLDEN)
    assert R.push_report(repo, p, "2026-11", LAB, dry_run=True).startswith("dry run")
    assert git(repo, "rev-list", "--count", "HEAD").strip() == "1"
    assert git(repo, "status", "--short").startswith("??")


def test_git_is_the_only_subprocess_and_never_forced(tmp_path, monkeypatch):
    repo, _ = lab(tmp_path)
    p = R.write_report(repo, "2026-11", GOLDEN)
    calls, real = [], subprocess.run

    def spy(args, **kw):
        calls.append(list(args))
        return real(args, **kw)

    monkeypatch.setattr(R.subprocess, "run", spy)
    R.push_report(repo, p, "2026-11", LAB)
    assert calls and all(c[0] == "git" for c in calls)
    assert {c[3] for c in calls} <= {"remote", "add", "commit", "reset", "push"}
    flat = [a for c in calls for a in c]
    assert not {"--force", "-f", "--force-with-lease", "--no-verify", "-n"} & set(flat)


def test_source_has_no_force_or_no_verify():
    here = Path(R.__file__).parent
    for f in (here / "report.py", here.parent / "cli.py"):
        src = f.read_text(encoding="utf-8")
        assert "--force" not in src and "--no-verify" not in src and "os.system" not in src


# ---- CLI ----

@pytest.fixture
def env(data, tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(data))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setenv("MOZUK_PROJECTS", str(tmp_path / "p"))
    monkeypatch.setenv("MOZUK_CLAUDE_HOME", str(tmp_path / "c"))
    monkeypatch.setattr(cli, "parse_with_config", lambda cfg: None)  # keep the fixture brain, skip re-parsing
    return data


def test_cli_out_dir_writes_numbers_only_and_never_pushes(env, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "push_report", lambda *a, **k: pytest.fail("must not push with --out"))
    out = tmp_path / "out"
    assert cli.main(["forge", "report", "--month", "2026-11", "--out", str(out)]) == 0
    text = (out / "reports" / "monthly" / "2026-11.md").read_text()
    assert text.startswith("# Mozuk monthly report 2026-11") and CANARY_PROJECT not in text
    assert "wrote 2026-11.md" in capsys.readouterr().out


def test_cli_dry_run_prints_the_report_and_checks_the_remote(env, tmp_path, capsys, monkeypatch):
    repo, bare = lab(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda: {**load_config(), "lab_repo": str(repo), "lab_remote": LAB})
    assert cli.main(["forge", "report", "--push", "--month", "2026-11", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "sessions: 3" in out and "dry run: remote ok" in out
    assert not (repo / "reports").exists()
    assert git(bare, "rev-list", "--count", "main").strip() == "1"


def test_cli_full_run_writes_commits_and_pushes(env, tmp_path, capsys, monkeypatch):
    repo, bare = lab(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda: {**load_config(), "lab_repo": str(repo), "lab_remote": LAB})
    assert cli.main(["forge", "report", "--push", "--month", "2026-11"]) == 0
    assert "pushed Monthly report 2026-11" in capsys.readouterr().out
    assert git(bare, "show", "--name-only", "--format=", "main").split() == ["reports/monthly/2026-11.md"]


def test_cli_wrong_remote_exits_1_and_keeps_the_file(env, tmp_path, capsys, monkeypatch):
    repo, bare = lab(tmp_path, "Aransok/mozuk")
    monkeypatch.setattr(cli, "load_config", lambda: {**load_config(), "lab_repo": str(repo), "lab_remote": LAB})
    assert cli.main(["forge", "report", "--push", "--month", "2026-11"]) == 1
    assert "refused" in capsys.readouterr().err
    assert (repo / "reports" / "monthly" / "2026-11.md").exists()
    assert git(bare, "rev-list", "--count", "main").strip() == "1"


def test_cli_deny_list_hit_writes_nothing(env, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: {**load_config(), "embedder": "quokka"})
    out = tmp_path / "out"
    assert cli.main(["forge", "report", "--month", "2026-11", "--out", str(out)]) == 1
    assert not out.exists()
    assert "deny-list" in capsys.readouterr().err


def test_cli_rejects_a_bad_month(env, capsys):
    with pytest.raises(SystemExit):
        cli.main(["forge", "report", "--month", "2026-13"])


# ---- push is explicit: --push AND a configured remote that matches origin ----

def test_cli_without_push_never_pushes_and_says_how(env, tmp_path, capsys, monkeypatch):
    repo, bare = lab(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda: {**load_config(), "lab_repo": str(repo), "lab_remote": LAB})
    monkeypatch.setattr(cli, "push_report", lambda *a, **k: pytest.fail("must not push without --push"))
    assert cli.main(["forge", "report", "--month", "2026-11"]) == 0
    assert "not pushed" in capsys.readouterr().out
    assert (repo / "reports" / "monthly" / "2026-11.md").exists()
    assert git(bare, "rev-list", "--count", "main").strip() == "1"


def test_cli_no_remote_writes_locally_and_prints_how_to_configure(env, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "push_report", lambda *a, **k: pytest.fail("no remote: must not push"))
    assert cli.main(["forge", "report", "--month", "2026-11"]) == 0
    out = capsys.readouterr().out
    assert "wrote 2026-11.md" in out and "lab_remote" in out
    assert (env / "reports" / "monthly" / "2026-11.md").exists()


def test_cli_push_without_remote_is_refused_with_a_message(env, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "push_report", lambda *a, **k: pytest.fail("no remote: must not push"))
    assert cli.main(["forge", "report", "--push", "--month", "2026-11"]) == 1
    err = capsys.readouterr().err
    assert "refused" in err and "lab_remote" in err


def test_cli_push_with_mismatched_origin_is_refused(env, tmp_path, capsys, monkeypatch):
    repo, bare = lab(tmp_path, "someone/else")
    monkeypatch.setattr(cli, "load_config", lambda: {**load_config(), "lab_repo": str(repo), "lab_remote": LAB})
    assert cli.main(["forge", "report", "--push", "--month", "2026-11"]) == 1
    assert "refused" in capsys.readouterr().err
    assert git(bare, "rev-list", "--count", "main").strip() == "1"


def test_cli_push_with_configured_remote_reaches_the_push_path(env, tmp_path, capsys, monkeypatch):
    repo, _ = lab(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda: {**load_config(), "lab_repo": str(repo), "lab_remote": LAB})
    calls = []
    monkeypatch.setattr(cli, "push_report", lambda r, p, m, remote: calls.append((m, remote)) or "pushed (mock)")
    assert cli.main(["forge", "report", "--push", "--month", "2026-11"]) == 0
    assert calls == [("2026-11", LAB)]


def test_public_default_has_no_remote():
    assert R.DEFAULT_LAB_REMOTE == "" and R.remote_ok(".", "") is False
