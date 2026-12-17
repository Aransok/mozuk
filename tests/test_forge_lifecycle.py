import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from conftest import PROJ, line, text_reply, user, write_jsonl
from mozuk import cli
from mozuk.archive import archive_tree
from mozuk.forge.lifecycle import skill_report, skill_status
from mozuk.forge.parse import brain_path, parse_archive
from mozuk.forge.score import score_sessions

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _ts(days_ago):
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _skill_call(sid, skill, ts, tid="t1"):
    msg = {"role": "assistant", "id": "m" + tid, "stop_reason": "tool_use",
           "content": [{"type": "tool_use", "id": tid, "name": "Skill", "input": {"skill": skill}}]}
    return line(sid, "assistant", msg, timestamp=ts)


def _session(sid, days_ago, skill=None, before=0, after=0):
    """user, [`before` corrections], [Skill load], [`after` corrections]; a correction follows an assistant turn."""
    ts = _ts(days_ago)
    objs = [user(sid, "please build the thing"), text_reply(sid, "ok")]
    for _ in range(before):
        objs += [user(sid, "no that is wrong"), text_reply(sid, "sorry")]
    if skill:
        objs.append(_skill_call(sid, skill, ts))
    for _ in range(after):
        objs += [user(sid, "no that is wrong"), text_reply(sid, "sorry")]
    for o in objs:
        o["timestamp"] = ts
    return objs


def _build(tmp_path, sessions):
    root, data = tmp_path / "projects", tmp_path / "data"
    for i, objs in enumerate(sessions):
        sid = f"aaaaaaaa-0000-0000-0000-{i:012d}"
        for o in objs:
            o["sessionId"] = sid
        write_jsonl(root / PROJ / f"{sid}.jsonl", objs)
    archive_tree(root, data)
    parse_archive(data)
    score_sessions(data)
    return data


def _one(data, name):
    return next(r for r in skill_status(data, now=NOW)["skills"] if r["skill"] == name)


@pytest.mark.parametrize("days_ago,flagged", [(59, False), (61, True)])
def test_retire_flag_uses_the_clock_and_60_days(tmp_path, days_ago, flagged):
    data = _build(tmp_path, [_session("x", days_ago, skill="forge-a")])
    assert ("retire?" in _one(data, "forge-a")["flags"]) is flagged


def test_retire_flag_follows_the_fake_clock(tmp_path):
    data = _build(tmp_path, [_session("x", 10, skill="forge-a")])
    later = skill_status(data, now=NOW + timedelta(days=100))["skills"][0]
    assert "retire?" not in _one(data, "forge-a")["flags"] and "retire?" in later["flags"]


@pytest.mark.parametrize("after,before,flagged", [(1, 0, False), (2, 0, True), (1, 3, False)])
def test_needs_update_counts_only_corrections_after_the_load(tmp_path, after, before, flagged):
    data = _build(tmp_path, [_session("x", 1, skill="forge-a", before=before, after=after)])
    r = _one(data, "forge-a")
    assert r["corrections_active"] == after
    assert ("needs update" in r["flags"]) is flagged


def test_corrections_add_up_across_sessions(tmp_path):
    data = _build(tmp_path, [_session("x", 1, skill="forge-a", after=1), _session("y", 2, skill="forge-a", after=1)])
    r = _one(data, "forge-a")
    assert r["uses"] == 2 and "needs update" in r["flags"]


def test_mean_outcome_used_vs_other_sessions(tmp_path):
    # used: 1 correction after the load -> 0.3; others: clean -> 0.5 and 0.5
    data = _build(tmp_path, [_session("x", 1, skill="forge-a", after=1), _session("y", 1), _session("z", 1)])
    st = skill_status(data, now=NOW)
    r = st["skills"][0]
    assert r["mean_used"] == pytest.approx(0.3) and r["mean_other"] == pytest.approx(0.5)
    assert st["baseline"] == pytest.approx(1.3 / 3, abs=1e-3)


def test_rescan_after_session_removed_and_no_duplicates(tmp_path):
    data = _build(tmp_path, [_session("x", 1, skill="forge-a")])
    skill_status(data, now=NOW)
    assert _one(data, "forge-a")["uses"] == 1  # a second call does not double count
    conn = sqlite3.connect(brain_path(data))
    conn.execute("DELETE FROM session")
    conn.commit()
    conn.close()
    assert skill_status(data, now=NOW)["skills"] == []


def test_never_used_installed_skills_are_listed(tmp_path):
    data = _build(tmp_path, [_session("x", 1, skill="plug:forge-a")])
    conn = sqlite3.connect(brain_path(data))
    conn.execute("CREATE TABLE rule_file (path TEXT PRIMARY KEY, kind TEXT NOT NULL, hash TEXT NOT NULL)")
    conn.executemany("INSERT INTO rule_file VALUES(?,?,'h')", [
        ("<plugin:plug>/skills/forge-a/SKILL.md", "skill"), ("~/.claude/skills/old/SKILL.md", "skill"),
        (".claude/rules/mind.md", "rule")])
    conn.commit()
    conn.close()
    assert skill_status(data, now=NOW)["never_used"] == ["old"]


def test_forge_status_command_prints_flags(tmp_path, monkeypatch, capsys):
    data = _build(tmp_path, [_session("x", 200, skill="forge-a", after=2)])
    cfg = {"data_dir": data, "projects_root": tmp_path / "projects", "claude_home": tmp_path / "ch"}
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    assert cli.main(["forge", "status"]) == 0
    out = capsys.readouterr().out
    assert "skills_used=1" in out and "forge-a: uses=1" in out and "[retire?] [needs update]" in out


def _steps(days_ago, *steps):
    """('user', text) a prompt, ('meta', text) a meta user message, ('skill', name) a Skill tool call."""
    ts, objs = _ts(days_ago), []
    for i, (kind, val) in enumerate(steps):
        if kind == "skill":
            objs.append(_skill_call("x", val, ts, tid=f"t{i}"))
        else:
            objs += [user("x", val), text_reply("x", "ok")] if kind == "user" else [user("x", val)]
            if kind == "meta":
                objs[-1]["isMeta"] = True
    for o in objs:
        o["timestamp"] = ts
    return objs


def _cmd(name):
    return f"<command-message>{name}</command-message>\n<command-name>/{name}</command-name>"


def _base(name):
    return f"Base directory for this skill: C:\\home\\.claude\\skills\\{name}\n\nbody"


def _uses(data, installed=("forge-a",)):
    return {r["skill"]: r["uses"] for r in skill_status(data, now=NOW, installed=installed)["skills"]}


def test_slash_command_counts_as_a_use(tmp_path):
    data = _build(tmp_path, [_steps(1, ("user", _cmd("forge-a")))])
    assert _uses(data) == {"forge-a": 1}


def test_slash_command_not_an_installed_skill_is_ignored(tmp_path):
    data = _build(tmp_path, [_steps(1, ("user", _cmd("model")), ("user", _cmd("forge-a")))])
    assert _uses(data) == {"forge-a": 1}


def test_plugin_namespaced_command_maps_to_the_skill(tmp_path):
    data = _build(tmp_path, [_steps(1, ("user", _cmd("plug:forge-a")))])
    assert _uses(data) == {"plug:forge-a": 1}


def test_command_and_its_base_directory_message_count_once(tmp_path):
    data = _build(tmp_path, [_steps(1, ("user", _cmd("forge-a")), ("meta", _base("forge-a")))])
    assert _uses(data) == {"forge-a": 1}


def test_command_plus_tool_call_in_one_turn_count_once_but_two_turns_count_twice(tmp_path):
    same = _steps(1, ("user", _cmd("forge-a")), ("skill", "forge-a"))
    two = _steps(1, ("user", _cmd("forge-a")), ("user", _cmd("forge-a")))
    data = _build(tmp_path, [same, two])
    assert skill_report(data, {"claude_home": _home(tmp_path)})["used"][0]["uses"] == 3  # status counts sessions


def test_base_directory_alone_counts_once(tmp_path):
    data = _build(tmp_path, [_steps(1, ("user", "go"), ("meta", _base("forge-a")), ("meta", _base("forge-a")))])
    assert _uses(data) == {"forge-a": 1}


def test_base_directory_after_a_skill_tool_call_is_not_counted_again(tmp_path):
    data = _build(tmp_path, [_steps(1, ("user", "go"), ("skill", "forge-a"), ("meta", _base("forge-a")))])
    assert _uses(data) == {"forge-a": 1}


def test_old_brain_without_via_is_migrated_not_dropped(tmp_path):
    data = _build(tmp_path, [_steps(1, ("user", _cmd("forge-a")))])
    _uses(data)  # creates skill_use
    conn = sqlite3.connect(brain_path(data))
    conn.executescript("ALTER TABLE skill_use RENAME TO old; CREATE TABLE skill_use("
                       "session_id TEXT, archive_path TEXT, line INTEGER, ts TEXT, skill TEXT);"
                       "INSERT INTO skill_use SELECT session_id, archive_path, line, ts, 'legacy' FROM old;"
                       "DROP TABLE old;")
    conn.commit()
    conn.close()
    assert _uses(data, installed=["forge-a"]) == {"forge-a": 1}  # rescanned, the legacy row is replaced
    conn = sqlite3.connect(brain_path(data))
    assert [r[1] for r in conn.execute("PRAGMA table_info(skill_use)")][-1] == "via"
    assert {r[0] for r in conn.execute("SELECT via FROM skill_use")} == {"command"}


def _home(tmp_path, with_snapshot=None):
    home = tmp_path / "ch"
    for base, name, desc in [(home / "skills", "mine", "x" * 40), (home / "plugins" / "p" / "skills", "forge-a", "d"),
                             (home / "plugins" / "p" / "skills", "idle", '"' + "y" * 80 + '"'),
                             (home / "plugins" / "p" / "skills", "block", None)]:
        (base / name).mkdir(parents=True)
        body = f"---\nname: {name}\ndescription: {desc}\n---\nbody\n" if desc else \
            f"---\nname: {name}\ndescription: >\n  {'z' * 20}\n  {'z' * 20}\nmodel: x\n---\n"
        (base / name / "SKILL.md").write_text(body, "utf-8")
    (home / "plugins" / "installed_plugins.json").write_text(json.dumps({"plugins": {"p": [
        {"installPath": str(home / "plugins" / "p"), "installedAt": "2026-06-01T00:00:00.000Z"}]}}), "utf-8")
    return home


def test_report_used_never_used_since_and_tokens(tmp_path):
    data = _build(tmp_path, [_steps(2, ("user", _cmd("forge-a")), ("skill", "forge-a")), _steps(3, ("user", _cmd("model")))])
    conn = sqlite3.connect(data / "archive" / "index.sqlite")
    conn.executescript("CREATE TABLE definition_snapshot(id INTEGER PRIMARY KEY, ts REAL, items_hash TEXT);"
                       "CREATE TABLE definition_snapshot_item(snapshot_id INTEGER, path TEXT, hash TEXT);")
    t1, t2 = datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp(), datetime(2026, 8, 1, tzinfo=timezone.utc).timestamp()
    conn.executemany("INSERT INTO definition_snapshot VALUES(?,?,'h')", [(1, t2), (2, t1)])
    conn.executemany("INSERT INTO definition_snapshot_item VALUES(?,?,'h')", [
        (1, "C:\\u\\.claude\\skills\\mine\\SKILL.md", ), (2, "C:\\u\\.claude\\skills\\mine\\SKILL.md", ),
        (1, "/u/.claude/plugins/p/skills/idle/SKILL.md", )])
    conn.commit()
    conn.close()
    rep = skill_report(data, {"claude_home": _home(tmp_path)})
    assert rep["used"] == [{"skill": "forge-a", "uses": 1, "tool": 1, "command": 0, "sessions": 1, "last_used": _ts(2)}]
    assert rep["unmatched_commands"] == 1
    nu = {r["skill"]: r for r in rep["never_used"]}
    assert set(nu) == {"mine", "idle", "block"}
    assert (nu["mine"]["since"], nu["mine"]["since_source"]) == ("2026-03-01", "snapshot")  # first snapshot, not the later one
    assert (nu["idle"]["since"], nu["idle"]["since_source"]) == ("2026-06-01", "installedAt")  # earlier than snapshot (Aug)
    assert nu["block"]["since_source"] == "installedAt"
    assert (nu["mine"]["desc_tokens"], nu["idle"]["desc_tokens"], nu["block"]["desc_tokens"]) == (10, 20, 11)
    assert rep["tokens"]["total_unused"] == 41 and rep["tokens"]["sessions"] == 2
    conn = sqlite3.connect(brain_path(data))
    assert conn.execute("SELECT value FROM meta WHERE key='skill_unmatched_commands'").fetchone()[0] == "1"


def test_report_since_falls_back_to_labelled_mtime(tmp_path):
    data = _build(tmp_path, [_steps(1, ("user", "hi"))])
    home = tmp_path / "ch"
    (home / "skills" / "solo").mkdir(parents=True)
    (home / "skills" / "solo" / "SKILL.md").write_text("---\ndescription: abcd\n---\n", "utf-8")
    nu = skill_report(data, {"claude_home": home})["never_used"]
    assert [(r["skill"], r["since_source"], r["desc_tokens"]) for r in nu] == [("solo", "mtime", 1)]


def test_forge_status_command_prints_usage_sections_and_json(tmp_path, monkeypatch, capsys):
    data = _build(tmp_path, [_steps(1, ("user", _cmd("forge-a")))])
    cfg = {"data_dir": data, "projects_root": tmp_path / "projects", "claude_home": _home(tmp_path)}
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    assert cli.main(["forge", "status"]) == 0
    out = capsys.readouterr().out
    assert "forge-a: uses=1 (tool=0 command=1)" in out and "never used installed skills: 3" in out
    assert "idle since=2026-06-01 (installedAt) tokens=20" in out and "ESTIMATE" in out
    assert cli.main(["forge", "status", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["usage"]["used"][0]["skill"] == "forge-a" and len(got["usage"]["never_used"]) == 3
