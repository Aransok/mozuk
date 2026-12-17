"""T12: pending notice in the SessionStart hook (F27), approval of skills, agents and rules into a temp playbook
(F28, rules), reject, verdict store and classification. Temp git repos and a fake `claude` only: never the real
playbook, ~/.claude or ~/.mozuk."""
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

from mozuk import cli, hook
from mozuk.forge import approve as ap
from mozuk.forge import draft
from mozuk.forge.mine import _TABLES as MINE_TABLES
from mozuk.forge.parse import SCHEMA, brain_path
from mozuk.forge.score import _TABLES as SCORE_TABLES

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
SKILL = ("---\nname: forge-{n}\ndescription: \"write a spec\"\n---\nWrite the spec first.\n\n## Avoid\n- Skipping checks\n\n"
         "Context: new builds.\n")
RULE = "---\nname: forge-{n}\ndescription: \"keep replies short\"\n---\nAnswer first. Keep replies short.\n\nContext: every reply.\n"
AGENT = "---\nname: forge-{n}\ndescription: explores code\nmodel: haiku\ntools: Read, Grep\n---\nFind the code.\n"
MAP = "# Rule map\r\n\r\n| Rule | Read it when |\r\n|---|---|\r\n| mind.md | always |\r\n\r\nTail line.\r\n"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Brain with patterns 1 and 2 (own requests), a temp git playbook with a rule map, an empty claude home."""
    monkeypatch.setattr(draft, "search", lambda cfg, task: [])
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(brain_path(data))
    conn.executescript(SCHEMA + MINE_TABLES + SCORE_TABLES)
    for sid in ("s1", "s2", "s3"):
        conn.execute("INSERT INTO session(session_id, archive_path, n_requests) VALUES(?,?,2)", (sid, f"p/{sid}.zst"))
        conn.execute("INSERT INTO session_score(session_id, score) VALUES(?,0.7)", (sid,))
        for cid in (1, 2):
            rid = conn.execute("INSERT INTO request(session_id, archive_path, line, text) VALUES(?,?,?,?)",
                               (sid, f"p/{sid}.zst", cid, f"wombat request {cid} {sid}")).lastrowid
            conn.execute("INSERT INTO pattern_request VALUES(?,?)", (cid, rid))
    for cid, value in ((1, 40), (2, 30)):
        conn.execute("INSERT INTO pattern VALUES(?,14,7,10.0,0.55,100.0,?,NULL,0.3)", (cid, value))
    conn.commit()
    conn.close()
    pb = tmp_path / "playbook"
    (pb / ".claude" / "rules").mkdir(parents=True)
    (pb / ".claude" / "rules" / "00-map.md").write_bytes(MAP.encode())
    (pb / "README.md").write_text("x\n")
    (tmp_path / "nohooks").mkdir()
    git(pb, "init", "-q", "-b", "main")
    for k, v in (("user.email", "t@example.com"), ("user.name", "t"), ("core.autocrlf", "false"),
                 ("commit.gpgsign", "false"), ("core.hooksPath", str(tmp_path / "nohooks"))):
        git(pb, "config", k, v)
    git(pb, "add", "-A")
    git(pb, "commit", "-q", "-m", "init")
    home = tmp_path / "claude_home"
    home.mkdir()
    return {"data_dir": data, "playbook_path": str(pb), "claude_home": home, "pb": pb, "tmp": tmp_path}


def fake_claude(tmp_path, monkeypatch, exit_code=0):
    """A `claude` on PATH that logs its argv per call and exits with exit_code."""
    bindir, log = tmp_path / "bin", tmp_path / "claude-calls.jsonl"
    bindir.mkdir()
    script = bindir / "fake_claude.py"
    script.write_text(f"import json, sys\nopen({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                      f"sys.exit({exit_code})\n", encoding="utf-8")
    if sys.platform == "win32":
        (bindir / "claude.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="ascii")
    else:
        (bindir / "claude").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        (bindir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ["PATH"])
    return log


def installed(world):
    (world["claude_home"] / "plugins").mkdir()
    (world["claude_home"] / "plugins" / "installed_plugins.json").write_text(json.dumps(
        {"plugins": {"forge@claude-playbook": [{"installedAt": "2026-12-01T00:00:00Z"}]}}))


def pending_skill(world, n="demo", cid=1):
    name, errs = draft.write_skill(world["data_dir"], SKILL.format(n=n), {
        "version": 1, "cluster_id": cid, "example_session_ids": ["s1"], "date": "2026-12-01", "outcome_baseline": 0.5})
    assert errs == []
    draft.ledger_add(world["data_dir"], "draft", cid, name, T0)
    return name


def pending_rule(world, n="short", cid=2):
    name, errs = draft.write_rule(world["data_dir"], RULE.format(n=n))
    assert errs == []
    draft.ledger_add(world["data_dir"], "draft", cid, name, T0, type="rule")
    return name


def head(pb):
    return git(pb, "rev-parse", "HEAD").strip()


# ---- F27 hook notice

@pytest.fixture
def hook_env(world, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(world["data_dir"]))
    monkeypatch.setenv("MOZUK_CONFIG", str(world["tmp"] / "none.toml"))
    monkeypatch.setattr(hook.subprocess, "Popen", lambda *a, **k: type("P", (), {"pid": os.getpid()})())
    return world


def test_hook_silent_without_pending(hook_env, capsys):
    assert hook.session_start() == 0
    assert capsys.readouterr().out == ""


def test_hook_one_line_with_pending(hook_env, capsys):
    pending_skill(hook_env, "a")
    pending_rule(hook_env, "b")
    assert hook.session_start() == 0
    out = capsys.readouterr().out
    assert out == ('mozuk: 2 new skills ready (forge-a, forge-b). '
                   'Say "approve forge skills" or "show forge skills".\n')


def test_hook_under_one_second_with_50_pending(hook_env, capsys):
    pend = hook_env["data_dir"] / "forge" / "pending"
    for i in range(50):
        (pend / f"forge-s{i}").mkdir(parents=True)
    t = time.time()
    assert hook.session_start() == 0
    assert time.time() - t < 1
    out = capsys.readouterr().out
    assert out.startswith("mozuk: 50 new skills ready (") and ", ...)" in out and out.count("\n") == 1


def test_hook_notice_failure_never_fails_the_session(hook_env, monkeypatch, capsys):
    monkeypatch.setattr(hook, "pending_notice", lambda d: 1 / 0)
    assert hook.session_start() == 0
    assert "warning" in capsys.readouterr().err


# ---- F28 approve

def test_approve_skill_happy_path_commits_only_its_paths(world, monkeypatch):
    log = fake_claude(world["tmp"], monkeypatch)
    pb = world["pb"]
    (pb / "other.txt").write_text("unrelated\n")
    git(pb, "add", "other.txt")  # staged work of Doan's must stay out of the forge commit
    pending_skill(world)
    r = ap.approve(world, "demo")  # short name works too
    assert r["name"] == "forge-demo" and r["version"] == "0.0.1" and not r["refreshed"]
    dest = pb / "plugins" / "forge" / "skills" / "forge-demo"
    assert (dest / "SKILL.md").read_text() == SKILL.format(n="demo") and (dest / "forge.json").is_file()
    assert git(pb, "log", "-1", "--format=%s").strip() == "forge: add forge-demo v1"
    assert sorted(git(pb, "show", "--name-only", "--format=", "HEAD").split()) == [
        "plugins/forge/.claude-plugin/plugin.json", "plugins/forge/skills/forge-demo/SKILL.md",
        "plugins/forge/skills/forge-demo/forge.json"]
    assert "A  other.txt" in git(pb, "status", "--porcelain")
    assert json.loads((pb / "plugins/forge/.claude-plugin/plugin.json").read_text())["name"] == "forge"
    assert not (world["data_dir"] / "forge" / "pending" / "forge-demo").exists()
    assert not log.exists()  # not installed yet: no claude command runs
    assert git(pb, "remote") == ""  # nothing to push to, and approve never pushes


def test_approve_bumps_version_keeps_crlf_and_refreshes_when_installed(world, monkeypatch):
    log = fake_claude(world["tmp"], monkeypatch)
    installed(world)
    pb = world["pb"]
    man = pb / "plugins" / "forge" / ".claude-plugin" / "plugin.json"
    man.parent.mkdir(parents=True)
    man.write_bytes(b'{\r\n  "name": "forge",\r\n  "version": "0.1.4"\r\n}\r\n')
    git(pb, "add", "-A")
    git(pb, "commit", "-q", "-m", "skeleton")
    pending_skill(world)
    r = ap.approve(world, "forge-demo")
    assert r["version"] == "0.1.5" and r["refreshed"]
    raw = man.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"") and json.loads(raw)["version"] == "0.1.5"
    assert [json.loads(ln) for ln in log.read_text().splitlines()] == [
        ["plugin", "marketplace", "update", "claude-playbook"], ["plugin", "update", "forge@claude-playbook"]]


def test_approve_agent(world, monkeypatch):
    fake_claude(world["tmp"], monkeypatch)
    p = world["data_dir"] / "forge" / "pending" / "forge-explore.md"
    p.parent.mkdir(parents=True)
    p.write_text(AGENT.format(n="explore"))
    r = ap.approve(world, "forge-explore")
    assert r["kind"] == "agent" and (world["pb"] / "plugins/forge/agents/forge-explore.md").is_file()
    assert not p.exists()


def test_name_collision_refused(world):
    pending_skill(world)
    (world["pb"] / "plugins/forge/skills/forge-demo").mkdir(parents=True)
    before = head(world["pb"])
    with pytest.raises(ap.Refused, match="already exists"):
        ap.approve(world, "forge-demo")
    assert head(world["pb"]) == before
    assert (world["data_dir"] / "forge" / "pending" / "forge-demo").is_dir()


def test_invalid_draft_refused(world):
    d = world["data_dir"] / "forge" / "pending" / "forge-bad"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("no frontmatter\n")
    with pytest.raises(ap.Refused, match="not valid"):
        ap.approve(world, "forge-bad")
    assert not (world["pb"] / "plugins").exists()


def test_path_like_name_refused(world):
    with pytest.raises(ap.Refused, match="not a forge name"):
        ap.approve(world, "forge-../../x")


def failing_commit_hook(world):
    hooks = world["tmp"] / "failhooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("#!/bin/sh\nexit 1\n", newline="\n")
    (hooks / "pre-commit").chmod(0o755)
    git(world["pb"], "config", "core.hooksPath", str(hooks))


def test_failed_commit_rolls_back_the_copy_and_the_version(world):
    pb = world["pb"]
    man = pb / "plugins" / "forge" / ".claude-plugin" / "plugin.json"
    man.parent.mkdir(parents=True)
    man.write_text('{"name": "forge", "version": "0.0.3"}\n')
    git(pb, "add", "-A")
    git(pb, "commit", "-q", "-m", "skeleton")
    pending_skill(world)
    failing_commit_hook(world)
    before = head(pb)
    with pytest.raises(ap.Refused, match="git commit failed"):
        ap.approve(world, "forge-demo")
    assert head(pb) == before
    assert not (pb / "plugins/forge/skills").exists()
    assert json.loads(man.read_text())["version"] == "0.0.3"
    assert git(pb, "status", "--porcelain") == ""
    assert (world["data_dir"] / "forge" / "pending" / "forge-demo").is_dir()


def test_failed_first_commit_removes_the_new_plugin_folder(world):
    pending_skill(world)
    failing_commit_hook(world)
    with pytest.raises(ap.Refused):
        ap.approve(world, "forge-demo")
    assert not (world["pb"] / "plugins").exists() and git(world["pb"], "status", "--porcelain") == ""


def test_failed_refresh_undoes_the_commit(world, monkeypatch):
    fake_claude(world["tmp"], monkeypatch, exit_code=3)
    installed(world)
    pending_skill(world)
    before = head(world["pb"])
    with pytest.raises(ap.Refused, match="claude plugin marketplace update"):
        ap.approve(world, "forge-demo")
    assert head(world["pb"]) == before
    assert not (world["pb"] / "plugins").exists() and git(world["pb"], "status", "--porcelain") == ""
    assert (world["data_dir"] / "forge" / "pending" / "forge-demo").is_dir()


# ---- rules

def test_approve_rule_adds_file_and_one_map_row(world, monkeypatch):
    log = fake_claude(world["tmp"], monkeypatch)
    installed(world)
    pb = world["pb"]
    pending_rule(world)
    r = ap.approve(world, "short")
    rule = pb / ".claude" / "rules" / "forge-short.md"
    assert r["kind"] == "rule" and r["version"] is None and rule.read_text() == RULE.format(n="short")
    assert (pb / ".claude/rules/00-map.md").read_bytes().decode() == MAP.replace(
        "| mind.md | always |\r\n", "| mind.md | always |\r\n| forge-short.md | every reply. |\r\n")
    assert git(pb, "log", "-1", "--format=%s").strip() == "forge: add rule forge-short v1"
    assert sorted(git(pb, "show", "--name-only", "--format=", "HEAD").split()) == [
        ".claude/rules/00-map.md", ".claude/rules/forge-short.md"]
    assert not (pb / "plugins").exists() and not log.exists()  # no plugin bump, no claude command
    assert not (world["data_dir"] / "forge" / "pending" / "rule-forge-short.md").exists()


def test_rule_collision_refused(world):
    pending_rule(world)
    m = world["pb"] / ".claude/rules/00-map.md"
    m.write_bytes(m.read_bytes() + b"| forge-short.md | x |\r\n")
    with pytest.raises(ap.Refused, match="already exists"):
        ap.approve(world, "forge-short")


def test_rule_failed_commit_restores_map_and_removes_file(world):
    pending_rule(world)
    failing_commit_hook(world)
    m = world["pb"] / ".claude/rules/00-map.md"
    with pytest.raises(ap.Refused):
        ap.approve(world, "forge-short")
    assert m.read_bytes() == MAP.encode() and not (world["pb"] / ".claude/rules/forge-short.md").exists()
    assert git(world["pb"], "status", "--porcelain") == ""


# ---- reject

def test_reject_stores_reason_with_pattern_key_and_removes_draft(world):
    pending_skill(world, cid=1)
    assert ap.reject(world, "demo", "too vague") == "skill"
    row = draft.ledger(world["data_dir"])[-1]
    assert row["kind"] == "reject" and row["name"] == "forge-demo" and row["reason"] == "too vague"
    assert row["cluster_id"] == 1 and row["key"] == draft.pattern_key(world["data_dir"], 1)
    assert not (world["data_dir"] / "forge" / "pending" / "forge-demo").exists()
    assert draft.blocked(world["data_dir"], 1, draft.draft_config(world), now=datetime.now(timezone.utc))


def test_reject_rule_and_reason_required(world):
    pending_rule(world)
    with pytest.raises(ap.Refused, match="reason"):
        ap.reject(world, "forge-short", "  ")
    assert ap.reject(world, "forge-short", "not a rule") == "rule"
    assert not (world["data_dir"] / "forge" / "pending" / "rule-forge-short.md").exists()


# ---- verdicts and classification

def test_verdicts_by_content_latest_wins_human_beats_auto(world):
    d = world["data_dir"]
    assert draft.verdict(d, 1) is None
    draft.verdict_add(d, 1, "rule", "auto", now=T0)
    draft.verdict_add(d, 1, "skill", "auto", now=T0)
    assert draft.verdict(d, 1)["type"] == "skill"
    draft.verdict_add(d, 1, "noise", "human", note="one-off", now=T0)
    draft.verdict_add(d, 1, "rule", "auto", now=T0)
    v = draft.verdict(d, 1)
    assert v["type"] == "noise" and v["real"] is False and v["source"] == "human" and v["note"] == "one-off"
    assert draft.verdict(d, 2) is None
    conn = sqlite3.connect(brain_path(d))  # mine renumbers: pattern 1 becomes 7
    conn.execute("UPDATE pattern_request SET cluster_id=7 WHERE cluster_id=1")
    conn.commit()
    conn.close()
    assert draft.verdict(d, 7)["type"] == "noise"
    assert draft.verdict_add(d, 99, "skill", "human") is None  # no such pattern


def test_classify_stores_auto_types_and_never_invents(world):
    replies = iter(["Rule.", "I think it is a skill maybe"])
    rep = draft.run_classify(world, runner=lambda p: next(replies), local=lambda p: pytest.fail("fallback"),
                             needles=set(), now=T0)
    assert rep["classified"] == [(1, "rule")] and rep["unclassified"] == [2] and rep["haiku_calls"] == 2
    assert draft.verdict(world["data_dir"], 1)["source"] == "auto" and draft.verdict(world["data_dir"], 2) is None


def test_classify_respects_limit_human_verdicts_and_fallback(world):
    draft.verdict_add(world["data_dir"], 1, "skill", "human", now=T0)
    calls = []
    cfg = {**world, "forge": {"draft": {"max_haiku_calls": 1}}}

    def boom(p):
        calls.append(p)
        raise RuntimeError("down")
    rep = draft.run_classify(cfg, runner=boom, local=lambda p: "settings", needles=set(), now=T0)
    assert rep["classified"] == [(2, "settings")] and len(calls) == 1 and "exactly one word" in calls[0]
    assert draft.verdict(world["data_dir"], 1)["type"] == "skill"  # human verdict untouched
    draft.verdict_add(world["data_dir"], 1, "rule", "auto", now=T0)
    assert draft.verdict(world["data_dir"], 1)["type"] == "skill"


def test_classify_limit_stops_the_run(world):
    cfg = {**world, "forge": {"draft": {"max_haiku_calls": 1}}}
    rep = draft.run_classify(cfg, runner=lambda p: "noise", needles=set(), now=T0)
    assert rep["classified"] == [(1, "noise")] and rep["haiku_limit"]


def test_draft_follows_verdicts(world):
    d = world["data_dir"]
    draft.verdict_add(d, 1, "rule", "human", now=T0)
    draft.verdict_add(d, 2, "settings", "human", now=T0)
    prompts = []
    rep = draft.run_draft(world, runner=lambda p: prompts.append(p) or RULE.format(n="short"), needles=set(), now=T0)
    assert rep["drafted"] == [(1, "forge-short")] and rep["skipped"] == [2] and len(prompts) == 1
    assert prompts[0].startswith(draft.RULE_PROMPT)
    assert (d / "forge" / "pending" / "rule-forge-short.md").read_text() == RULE.format(n="short")
    row = draft.ledger(d)[-1]
    assert row["kind"] == "draft" and row["type"] == "rule" and row["cluster_id"] == 1


def test_draft_skips_noise_and_covered_verdicts(world):
    d = world["data_dir"]
    draft.verdict_add(d, 1, "noise", "human", now=T0)
    draft.verdict_add(d, 2, "skill", "human", covered_by="spec", now=T0)
    rep = draft.run_draft(world, runner=lambda p: pytest.fail("drafted"), needles=set(), now=T0)
    assert rep["drafted"] == [] and rep["skipped"] == [1, 2]


def test_rules_share_the_weekly_cap(world):
    d = world["data_dir"]
    for i in range(3):
        draft.ledger_add(d, "draft", None, f"forge-old-{i}", T0 - timedelta(days=1))
    draft.verdict_add(d, 1, "rule", "human", now=T0)
    rep = draft.run_draft(world, runner=lambda p: pytest.fail("drafted"), needles=set(), now=T0)
    assert rep["blocked"] == [1]


def test_check_rule():
    assert draft.check_rule(RULE.format(n="x")) == []
    assert "missing context line" in draft.check_rule(RULE.format(n="x").replace("Context:", "When:"))
    assert draft.check_rule(RULE.format(n="x").replace("short.", "short \u2014 always.")) == ["non-ASCII punctuation"]


# ---- CLI

def test_cli_flow_prints_names_counts_paths(world, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: world)
    fake_claude(world["tmp"], monkeypatch)
    pending_skill(world)
    pending_rule(world)
    assert cli.main(["forge", "show"]) == 0
    out = capsys.readouterr().out
    assert "pending=2" in out and "forge-demo skill problems=0" in out and "forge-short rule problems=0" in out
    assert cli.main(["forge", "approve", "demo"]) == 0
    out = capsys.readouterr().out
    assert "added forge-demo (skill)" in out and "plugin_version=0.0.1" in out and "mozuk forge setup" in out
    assert all(ord(c) < 128 for c in out)
    assert cli.main(["forge", "reject", "forge-short", "too", "vague"]) == 0
    assert draft.ledger(world["data_dir"])[-1]["reason"] == "too vague"
    assert cli.main(["forge", "approve", "forge-demo"]) == 1
    assert "refused: no pending draft forge-demo" in capsys.readouterr().err


def test_cli_setup_prints_and_runs_nothing(world, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: world)
    log = fake_claude(world["tmp"], monkeypatch)
    assert cli.main(["forge", "setup"]) == 0
    out = capsys.readouterr().out
    assert "claude plugin install forge@claude-playbook" in out
    assert "claude plugin marketplace update claude-playbook" in out and '"source": "./plugins/forge"' in out
    assert not log.exists() and git(world["pb"], "status", "--porcelain") == ""
    assert all(ord(c) < 128 for c in out)


def test_cli_mark_and_patterns_show_the_verdict(world, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: world)
    assert cli.main(["forge", "mark", "1", "rule"]) == 0
    assert cli.main(["forge", "mark", "2", "skill", "--covered-by", "spec"]) == 0
    assert draft.verdict(world["data_dir"], 2)["covered_by"] == "spec"
    assert cli.main(["forge", "mark", "99", "noise"]) == 1
    capsys.readouterr()
    assert cli.run_patterns_cli(world) == 0
    out = capsys.readouterr().out
    assert "pattern 1:" in out and "verdict=rule(human)" in out and "verdict=skill(human)" in out
