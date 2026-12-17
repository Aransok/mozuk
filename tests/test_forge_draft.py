"""T11: drafting packet, privacy pass, Haiku drafter with qwen3 fallback, cap and rejection ledger, draft
validator, agent-definition proposals (F21 to F26). No real claude, Ollama or network; tmp data dirs only."""
import json
import os
import random
import re
import sqlite3
import string
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from mozuk import cli
from mozuk.forge import draft
from mozuk.forge.label import CLAUDE_CMD
from mozuk.forge.mine import _TABLES as MINE_TABLES
from mozuk.forge.parse import SCHEMA, brain_path
from mozuk.forge.score import _TABLES as SCORE_TABLES
from mozuk.scrub import _MARKER

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
# session -> outcome score; s6 and s7 are bad-outcome sessions (below high_score 0.5)
SCORES = {"s1": 0.9, "s2": 0.8, "s3": 0.7, "s4": 0.6, "s5": 0.55, "s6": 0.2, "s7": 0.1}
GOOD = ("---\nname: forge-{n}\ndescription: \"write a spec\", \"napishi spec\", \"\u043d\u0430\u043f\u0438\u0448\u0438 \u0441\u043f\u0435\u0446\"\n---\n"
        "Write the spec first.\n\n## Avoid\n- Skipping the acceptance checks\n\nContext: new builds.\n")


def fake_secret():
    r = random.SystemRandom()
    return "ghp" + "_" + "".join(r.choice(string.ascii_letters + string.digits) for _ in range(36))


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Brain with uncovered patterns 1 to 4 and covered pattern 9, each with its own requests; no rules index."""
    monkeypatch.setattr(draft, "search", lambda cfg, task: [])
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(brain_path(data))
    conn.executescript(SCHEMA + MINE_TABLES + SCORE_TABLES)
    for sid, score in SCORES.items():
        conn.execute("INSERT INTO session(session_id, archive_path, n_requests) VALUES(?,?,2)", (sid, f"p/{sid}.zst"))
        conn.execute("INSERT INTO session_score(session_id, score) VALUES(?,?)", (sid, score))
        for i in range(2):
            for cid in (1, 2, 3, 4, 9):
                rid = conn.execute("INSERT INTO request(session_id, archive_path, line, text) VALUES(?,?,?,?)",
                                   (sid, f"p/{sid}.zst", i, f"quokka request {cid} {sid} {i}")).lastrowid
                conn.execute("INSERT INTO pattern_request VALUES(?,?)", (cid, rid))
    conn.execute("INSERT INTO correction(session_id, line, text) VALUES('s6', 5, 'no, use the other file')")
    conn.execute("INSERT INTO correction(session_id, line, text) VALUES('s1', 5, 'good session correction')")
    conn.execute("INSERT INTO outcome_signal(session_id, kind) VALUES('s1', 'commit')")
    for cid, value, covered in ((1, 40, None), (2, 30, None), (3, 20, None), (4, 10, None), (9, 99, "spec")):
        conn.execute("INSERT INTO pattern VALUES(?,14,7,10.0,0.55,100.0,?,?,?)", (cid, value, covered,
                                                                                    0.9 if covered else 0.3))
    conn.commit()
    conn.close()
    return {"data_dir": data}


def classifying(answer, seen=None):
    """A fake drafter that also answers the classify prompt (run_draft classifies unmarked patterns first)."""
    def run(prompt):
        if seen is not None:
            seen.append(prompt)
        return "skill" if prompt.startswith(draft.CLASSIFY_PROMPT) else answer(prompt)
    return run


def counter_runner(calls):
    def run(prompt):
        calls.append(prompt)
        if prompt.startswith(draft.CLASSIFY_PROMPT):
            return "skill"
        n = sum(not p.startswith(draft.CLASSIFY_PROMPT) for p in calls)  # draft names count drafts only
        return "```markdown\n" + GOOD.format(n=f"demo-{n}") + "```"
    return run


# ---- F21 packet

def test_packet_best_five_examples_and_bad_corrections(world):
    pattern, examples, corrections, rules = draft.packet_parts(world, 1)
    assert [e["session_id"] for e in examples] == ["s1", "s2", "s3", "s4", "s5"]
    assert corrections == ["no, use the other file"]  # only from bad-outcome sessions
    assert examples[0]["steps"].startswith("signals: commit")
    text, ids, _ = draft.build_packet(world, 1, needles=set())
    assert ids == ["s1", "s2", "s3", "s4", "s5"] and "## Corrections" in text and "s6" not in ids


def test_packet_includes_playbook_rules(world, monkeypatch):
    seen = []
    monkeypatch.setattr(draft, "search", lambda cfg, task: seen.append(task) or [
        {"path": "rules/spec-driven.md", "heading": "Spec first", "text": "Write the spec before code."}])
    text, _, _ = draft.build_packet(world, 1, needles=set())
    assert "rules/spec-driven.md | Spec first" in text and "Write the spec before code." in text
    assert seen and "quokka" in seen[0]


def test_size_cap_trims_lowest_score_examples_first(world):
    parts = draft.packet_parts(world, 1)
    pattern, examples, corrections, rules = parts
    cap = len(draft.render_packet(pattern, examples[:3], corrections, rules).encode())
    cfg = {**world, "forge": {"draft": {"packet_bytes": cap}}}
    text, ids, _ = draft.build_packet(cfg, 1, needles=set(), parts=parts)
    assert len(text.encode()) <= cap
    assert ids == ["s1", "s2", "s3"]  # s4 and s5 (lowest scores) went first
    assert "no, use the other file" in text  # corrections untouched while examples could be trimmed


def test_size_cap_holds_when_everything_is_trimmed(world):
    cfg = {**world, "forge": {"draft": {"packet_bytes": 50}}}
    text, ids, _ = draft.build_packet(cfg, 1, needles=set())
    assert len(text.encode()) <= 50 and ids == []


def test_default_cap_is_20_kb(world):
    assert draft.draft_config(world)["packet_bytes"] == 20 * 1024


def test_packet_secret_markers_only(world):
    secret, kept = fake_secret(), "[SECRET:github:0123abcd]"
    conn = sqlite3.connect(brain_path(world["data_dir"]))
    conn.execute("UPDATE request SET text=? WHERE session_id='s1' AND line=0", (f"token {secret} and {kept}",))
    conn.execute("UPDATE correction SET text=? WHERE session_id='s6'", (f"wrong key {secret}",))
    conn.commit()
    conn.close()
    text, _, _ = draft.build_packet(world, 1, needles=set())
    assert secret not in text and kept in text
    starts = [m.start() for m in re.finditer(r"\[SECRET:", text)]
    assert len(starts) >= 3 and all(_MARKER.match(text, i) for i in starts)


# ---- F22 privacy

def test_packet_has_no_home_path_user_name_or_git_email(world):
    home = os.path.expanduser("~")
    user = os.path.basename(home)
    email = subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True).stdout.strip()
    planted = f"see {home}\\x.py and {home.replace(chr(92), '/')}/y.py by {user.upper()} {email} {fake_secret()}"
    conn = sqlite3.connect(brain_path(world["data_dir"]))
    conn.execute("UPDATE request SET text=? WHERE session_id='s2' AND line=0", (planted,))
    conn.commit()
    conn.close()
    needles = draft.personal_needles()  # the same values scripts/check_private.py derives
    assert home.lower() in needles
    text, _, _ = draft.build_packet(world, 1)
    low = text.lower()
    assert all(n not in low for n in needles)
    assert home.lower() not in low and home.replace("\\", "/").lower() not in low
    if len(user) >= 4:
        assert user.lower() not in low
    assert "ghp_" not in text and "[PRIVATE]" in text


def fake_claude(tmp_path, monkeypatch, exit_code=0):
    """A `claude` on PATH that logs argv and cwd per call and answers with a valid skill (or fails)."""
    bindir, log = tmp_path / "bin", tmp_path / "claude-calls.jsonl"
    bindir.mkdir()
    script = bindir / "fake_claude.py"
    script.write_text(
        "import json, os, sys\n"
        "sys.stdin.reconfigure(encoding='utf-8')\nsys.stdout.reconfigure(encoding='utf-8')\n"
        f"log = {str(log)!r}\n"
        "prompt = sys.stdin.read()\n"
        "cls = prompt.startswith('Classify the repeated')\n"
        "n = sum(not json.loads(ln)['classify'] for ln in open(log)) + 1 if os.path.exists(log) else 1\n"
        "open(log, 'a').write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(), 'pattern': 'Pattern' in prompt, "
        "'classify': cls}) + '\\n')\n"
        f"if {exit_code}:\n    sys.exit({exit_code})\n"
        "if cls:\n    print('skill')\n    sys.exit(0)\n"
        f"print({GOOD!r}.format(n='fake-' + str(n)))\n", encoding="utf-8")
    if sys.platform == "win32":
        (bindir / "claude.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="ascii")
    else:
        (bindir / "claude").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        (bindir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ["PATH"])
    return log


def test_offline_only_never_starts_claude(world, tmp_path, monkeypatch):
    log = fake_claude(tmp_path, monkeypatch)
    local = []
    cfg = {**world, "forge": {"draft": {"offline_only": True, "top": 1}}}
    rep = draft.run_draft(cfg, local=classifying(lambda p: GOOD.format(n="local"), local), needles=set(), now=T0)
    assert not log.exists()  # no claude process was started
    assert len(local) == 2 and rep["drafted"] == [(1, "forge-local")] and rep["haiku_calls"] == 0
    meta = json.loads((world["data_dir"] / "forge" / "pending" / "forge-local" / "forge.json").read_text())
    assert meta["model"] == "qwen3:8b"


# ---- F23 drafter

def test_fake_claude_fresh_run_each_call(world, tmp_path, monkeypatch):
    log = fake_claude(tmp_path, monkeypatch)
    cfg = {**world, "forge": {"draft": {"top": 2}}}
    rep = draft.run_draft(cfg, local=lambda p: pytest.fail("fallback used"), needles=set(), now=T0)
    calls = [json.loads(ln) for ln in log.read_text().splitlines()]
    assert len(calls) == 4 and rep["haiku_calls"] == 4
    assert rep["drafted"] == [(1, "forge-fake-1"), (2, "forge-fake-2")]
    assert calls[0]["cwd"] != calls[1]["cwd"]  # a fresh temp dir per call: no project memory
    for c in calls:
        assert c["argv"] == CLAUDE_CMD[1:] + list(draft.DRAFT_FLAGS) and c["pattern"]
        assert not {"--resume", "-r", "--continue", "-c"} & set(c["argv"])
        assert "--no-session-persistence" in c["argv"] and c["argv"][c["argv"].index("--tools") + 1] == ""
    assert len(list((world["data_dir"] / "forge" / "packets").glob("*-pattern-*.md"))) == 2


def test_fallback_when_claude_binary_fails(world, tmp_path, monkeypatch):
    log = fake_claude(tmp_path, monkeypatch, exit_code=3)
    cfg = {**world, "forge": {"draft": {"top": 1}}}
    rep = draft.run_draft(cfg, local=classifying(lambda p: "<think>x</think>" + GOOD.format(n="qwen")), needles=set(),
                          now=T0)
    assert len(log.read_text().splitlines()) == 2
    assert rep["drafted"] == [(1, "forge-qwen")]
    assert json.loads((world["data_dir"] / "forge" / "pending" / "forge-qwen" / "forge.json").read_text())["model"] \
        == "qwen3:8b"


def test_both_drafters_fail_counts_failed(world):
    def boom(p):
        raise RuntimeError("down")
    rep = draft.run_draft({**world, "forge": {"draft": {"top": 1, "max_haiku_calls": 8}}}, runner=classifying(boom),
                          local=boom, needles=set(), now=T0)
    assert rep["drafted"] == [] and rep["failed"] == [1, 2, 3, 4]


def test_invalid_draft_is_not_written(world):
    rep = draft.run_draft({**world, "forge": {"draft": {"top": 1, "max_haiku_calls": 2}}},
                          runner=classifying(lambda p: GOOD.format(n="x").replace("forge-x", "Bad_Name")), needles=set(),
                          now=T0)
    assert rep["invalid"] == [1] and not (world["data_dir"] / "forge" / "pending").exists()


# ---- F24 cap and memory

def test_fourth_draft_in_a_week_is_refused(world):
    calls = []
    cfg = {**world, "forge": {"draft": {"top": 10, "max_haiku_calls": 6}}}
    rep = draft.run_draft(cfg, runner=counter_runner(calls), needles=set(), now=T0)
    assert [c for c, _ in rep["drafted"]] == [1, 2, 3] and rep["blocked"] == [4] and len(calls) == 6
    rep = draft.run_draft(cfg, runner=counter_runner(calls), needles=set(), now=T0 + timedelta(days=6))
    assert rep["drafted"] == [] and len(calls) == 6
    dc = draft.draft_config(cfg)
    assert draft.blocked(world["data_dir"], 4, dc, T0 + timedelta(days=6, hours=23)) == "weekly draft cap reached"
    assert draft.blocked(world["data_dir"], 4, dc, T0 + timedelta(days=7, seconds=1)) is None


def test_rejection_blocks_30_days_not_31(world):
    dc = draft.draft_config(world)
    draft.ledger_add(world["data_dir"], "reject", 1, "forge-x", T0, reason="not useful")
    assert draft.blocked(world["data_dir"], 1, dc, T0 + timedelta(days=29, hours=23)) is not None
    assert draft.blocked(world["data_dir"], 1, dc, T0 + timedelta(days=31)) is None
    assert draft.blocked(world["data_dir"], 3, dc, T0 + timedelta(days=1)) is None  # other patterns unaffected
    rep = draft.run_draft({**world, "forge": {"draft": {"top": 1}}}, runner=counter_runner([]), needles=set(),
                          now=T0 + timedelta(days=10))
    assert rep["blocked"] == [1] and [c for c, _ in rep["drafted"]] == [2]  # the top pattern was skipped


def test_hard_per_run_haiku_limit(world):
    calls = []
    cfg = {**world, "forge": {"draft": {"top": 10, "max_drafts_week": 10, "max_haiku_calls": 4}}}
    rep = draft.run_draft(cfg, runner=counter_runner(calls), needles=set(), now=T0)
    assert len(calls) == 4 and rep["haiku_calls"] == 4 and rep["haiku_limit"] and len(rep["drafted"]) == 2
    assert rep["packets"] == 2  # no packet built past the limit


# ---- F25 validator

META = {"version": 1, "cluster_id": 1, "example_session_ids": ["s1"], "date": "2026-12-01", "outcome_baseline": 0.5}


def test_validator_accepts_good_draft_with_cyrillic_triggers():
    assert draft.check_skill(GOOD.format(n="spec-first"), META) == []


@pytest.mark.parametrize("change, problem", [
    (lambda md: md.replace("forge-spec-first", "spec-first"), "name"),
    (lambda md: md.replace("forge-spec-first", "forge-Spec_First"), "name"),
    (lambda md: md.replace("\"write a spec\"", "x" * 1025), "1024"),
    (lambda md: md.replace("Write the spec first.", "Write the spec \u2014 first."), "non-ASCII"),
    (lambda md: md.replace("new builds.", "\u201cnew\u201d builds."), "non-ASCII"),
    (lambda md: md.replace("## Avoid\n", ""), "avoid"),
    (lambda md: md.replace("Context: new builds.\n", ""), "context"),
    (lambda md: re.sub(r"description:.*\n", "", md), "description"),
    (lambda md: md.replace("---\n", "", 1), "frontmatter"),
])
def test_validator_rejects(change, problem):
    errs = draft.check_skill(change(GOOD.format(n="spec-first")), META)
    assert errs and any(problem in e for e in errs)


def test_validator_rejects_missing_forge_json_field():
    errs = draft.check_skill(GOOD.format(n="spec-first"), {k: v for k, v in META.items() if k != "cluster_id"})
    assert errs == ["forge.json missing cluster_id"]


def test_written_draft_validates_on_disk(world):
    draft.run_draft({**world, "forge": {"draft": {"top": 1}}}, runner=counter_runner([]), needles=set(), now=T0)
    d = world["data_dir"] / "forge" / "pending" / "forge-demo-1"
    assert draft.validate_skill(d) == []
    meta = json.loads((d / "forge.json").read_text())
    assert meta["cluster_id"] == 1 and meta["example_session_ids"][0] == "s1" and meta["outcome_baseline"] == 0.55
    assert meta["date"] == "2026-12-01"
    assert d.parent.parent.name == "forge" and d.parent.name == "pending"
    (d / "SKILL.md").write_text(GOOD.format(n="other"), encoding="utf-8")
    assert "folder name differs from the skill name" in draft.validate_skill(d)


# ---- F26 agent proposals

ITEMS = [
    (1, "Find where emails are sent in src/orders/emails.py. Only that folder. Return a table of file:line.", "haiku", 0.9),
    (2, "Map tests/ only, report a list with paths. Never edit.", "haiku", 0.8),
    (3, "look around", "sonnet", 0.2),
    (4, "Review the diff and report.", "opus", 0.9),
]


@pytest.fixture
def agent_world(world):
    conn = sqlite3.connect(brain_path(world["data_dir"]))
    for did, atype, tools in ((1, "Explore", {"Grep": 3, "Read": 2}), (2, "Explore", {"Glob": 1}),
                              (3, "Explore", {"Bash": 1}), (4, "reviewer", {"Read": 1})):
        conn.execute("INSERT INTO delegation(id, session_id, agent_type, tools) VALUES(?,?,?,?)",
                     (did, "s1", atype, json.dumps(tools)))
    conn.commit()
    conn.close()
    return world


def test_agent_definition_from_good_prompts(agent_world):
    name, why = draft.propose_agent(agent_world, items=ITEMS, now=T0)
    assert (name, why) == ("forge-explore", None)
    text = (agent_world["data_dir"] / "forge" / "pending" / "forge-explore.md").read_text(encoding="utf-8")
    assert draft.check_agent(text) == []
    fm = draft.frontmatter(text)
    assert fm["model"] == "haiku" and fm["tools"] == "Glob, Grep, Read"  # Bash came from the low-score run only
    for line in draft.FEATURE_LINES.values():
        assert line in text
    assert all(ord(c) < 128 for c in text)


def test_one_agent_proposal_per_week(agent_world):
    assert draft.propose_agent(agent_world, items=ITEMS, now=T0)[0] == "forge-explore"
    assert draft.propose_agent(agent_world, items=ITEMS[3:], now=T0 + timedelta(days=6)) == \
        (None, "weekly agent cap reached")
    assert draft.propose_agent(agent_world, items=ITEMS[3:], now=T0 + timedelta(days=8))[0] == "forge-reviewer"


def test_no_agent_without_high_score_runs(agent_world):
    assert draft.propose_agent(agent_world, items=[ITEMS[2]], now=T0) == (None, "no high-score delegations")


def test_check_agent_rejects_missing_keys():
    assert draft.check_agent("---\nname: forge-x\ndescription: d\nmodel: haiku\n---\n") == ["missing tools"]


# ---- CLI

def test_cli_draft_prints_counts_and_ids_only(world, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: world)
    monkeypatch.setattr(cli, "run_draft", lambda cfg: draft.run_draft({**cfg, "forge": {"draft": {"max_haiku_calls": 6}}},
                                                                       runner=counter_runner([]), needles=set(), now=T0))
    assert cli.main(["forge", "draft"]) == 0
    out = capsys.readouterr().out
    assert "drafted=3" in out and "pattern 1: pending forge-demo-1" in out and "agent=-" in out
    assert "quokka" not in out and "Write the spec" not in out


def test_privacy_needles_come_from_the_package_not_scripts():
    """An installed mozuk has no scripts/ folder; the pre-commit check and Forge share one function."""
    import mozuk.private
    from test_check_private import cp
    assert draft.personal_needles is mozuk.private.personal_needles is cp.personal_needles


def test_rejection_follows_pattern_content_when_mine_renumbers(world):
    """Doan 2026-12-04: rejections and the 30-day block are keyed by request content, not cluster number."""
    dc = draft.draft_config({})
    draft.ledger_add(world["data_dir"], "reject", 1, "forge-x", T0, reason="not useful")
    conn = sqlite3.connect(brain_path(world["data_dir"]))
    conn.execute("UPDATE pattern SET cluster_id = 99 WHERE cluster_id = 1")  # the same pattern, renumbered
    conn.execute("UPDATE pattern_request SET cluster_id = 99 WHERE cluster_id = 1")
    conn.execute("UPDATE pattern SET cluster_id = 1 WHERE cluster_id = 2")  # another pattern takes number 1
    conn.execute("UPDATE pattern_request SET cluster_id = 1 WHERE cluster_id = 2")
    conn.commit()
    conn.close()
    assert draft.blocked(world["data_dir"], 99, dc, T0 + timedelta(days=1)) is not None
    assert draft.blocked(world["data_dir"], 1, dc, T0 + timedelta(days=1)) is None


def test_packet_carries_the_style_rules(world):
    text, _, _ = draft.build_packet({"data_dir": world["data_dir"]}, 1, needles=set())
    assert "## Style rules" in text and all(s in text for s in draft.STYLE)


def test_draft_classifies_unmarked_patterns_within_one_haiku_limit(world):
    """Doan 2026-12-04: run_draft classifies a pattern without a verdict before drafting it; human verdicts win;
    classify and draft calls share max_haiku_calls; a bad reply skips the pattern and stores nothing."""
    d = world["data_dir"]
    draft.verdict_add(d, 2, "rule", "human", now=T0)
    calls = []

    def run(p):
        calls.append(p)
        if p.startswith(draft.CLASSIFY_PROMPT):
            return {1: "skill", 3: "not sure", 4: "Rule."}[int(re.search(r"# Pattern (\d+)", p).group(1))]
        return GOOD.format(n=f"demo-{sum(not c.startswith(draft.CLASSIFY_PROMPT) for c in calls)}")
    cfg = {**world, "forge": {"draft": {"top": 10, "max_drafts_week": 10, "max_haiku_calls": 5}}}
    rep = draft.run_draft(cfg, runner=run, needles=set(), now=T0)
    kinds = ["classify" if p.startswith(draft.CLASSIFY_PROMPT) else "rule" if p.startswith(draft.RULE_PROMPT)
             else "skill" for p in calls]
    assert kinds == ["classify", "skill", "rule", "classify", "classify"]
    assert rep["drafted"] == [(1, "forge-demo-1"), (2, "forge-demo-2")]
    assert rep["classified"] == [(1, "skill"), (4, "rule")] and rep["skipped"] == [3]
    assert rep["haiku_calls"] == 5 and rep["haiku_limit"] and rep["packets"] == 4
    assert draft.verdict(d, 1)["source"] == "auto" and draft.verdict(d, 3) is None
    assert draft.verdict(d, 2)["source"] == "human" and draft.verdict(d, 4)["type"] == "rule"
    assert (d / "forge" / "pending" / "rule-forge-demo-2.md").is_file()
