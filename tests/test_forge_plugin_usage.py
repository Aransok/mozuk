import json

from conftest import PROJ, line, user, write_jsonl
from mozuk import cli
from mozuk.archive import archive_tree
from mozuk.forge.plugin_usage import plugin_report, report_lines

SID = "aaaaaaaa-0000-0000-0000-000000000001"
SHARED = 'node "${CLAUDE_PLUGIN_ROOT}/hooks/same.js"'


def _cmd(name):
    return f'node "${{CLAUDE_PLUGIN_ROOT}}/hooks/{name}.js" start'


def _put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def _home(tmp_path):
    home = tmp_path / "home" / ".claude"
    hooks = lambda *c: {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": x} for x in c]}]}}  # noqa: E731
    plugins = {
        "21st": {".mcp.json": {"mcpServers": {"magic": {}}}},
        "kit": {"skills/draw/SKILL.md": "---\nname: draw\n---\n", "agents/scout.md": "x"},
        "hooky": {"hooks/hooks.json": hooks(_cmd("hooky"))},
        "stopper": {".claude-plugin/plugin.json": {"name": "stopper", **hooks(_cmd("stop"))}},
        "twin-a": {"hooks/hooks.json": hooks(SHARED)},
        "twin-b": {"hooks/hooks.json": hooks(SHARED)},
        "modonly": {"hooks/hooks.json": {"modules": ["./m.js"]}},
        "styler": {"output-styles/s.md": "x"},
        "idle": {"commands/go.md": "x"},
        "off": {"commands/go.md": "x"},
    }
    installed, enabled = {}, {}
    for name, files in plugins.items():
        root = home / "plugins" / "cache" / name
        root.mkdir(parents=True)
        for rel, data in files.items():
            _put(root / rel, data)
        installed[f"{name}@m"] = [{"installPath": str(root)}]
        enabled[f"{name}@m"] = name != "off"
    _put(home / "plugins" / "installed_plugins.json", {"plugins": installed})
    _put(home / "settings.json", {"enabledPlugins": enabled})
    _put(home.parent / ".claude.json", {"mcpServers": {"my server": {"env": {"K": "do-not-leak"}}, "quiet": {}}})
    return home


def _tool(tid, name, inp, agent=None):
    msg = {"role": "assistant", "id": "m" + tid, "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}
    return line(SID, "assistant", msg, agent=agent)


def _hook(tid, command, type_="hook_success", event="Stop", **extra):
    att = {"type": type_, "toolUseID": tid, "hookEvent": event, **({"command": command} if command else {}), **extra}
    return line(SID, "attachment", attachment=att)


def _build(tmp_path):
    root, data = tmp_path / "projects", tmp_path / "data"
    write_jsonl(root / PROJ / f"{SID}.jsonl", [
        user(SID, "go"),
        _tool("t1", "mcp__plugin_21st_magic__search", {}),
        _tool("t2", "mcp__my_server__do", {}),
        _tool("t3", "Agent", {"subagent_type": "kit:scout"}),
        _tool("t4", "Skill", {"skill": "kit:draw"}),
        _hook("h1", _cmd("hooky"), event="PreToolUse"),
        _hook("h2", _cmd("hooky"), "hook_cancelled", event="PreToolUse"),
        # one Stop run, seen twice
        _hook("h3", None, "hook_blocking_error", blockingError={"command": _cmd("stop"), "blockingError": "no"}),
        line(SID, "system", subtype="stop_hook_summary", toolUseID="h3", hookInfos=[{"command": _cmd("stop")}]),
        _hook("h4", SHARED),
    ])
    write_jsonl(root / PROJ / SID / "subagents" / "agent-a1.jsonl",
                [_tool("t5", "mcp__plugin_21st_magic__get", {}, agent="a1")])
    archive_tree(root, data)
    return data, {"data_dir": data, "claude_home": _home(tmp_path)}


def test_evidence_is_credited_and_lists_are_split(tmp_path):
    data, cfg = _build(tmp_path)
    rep = plugin_report(data, cfg)
    rows = {r["name"]: r for r in rep["rows"]}
    assert rows["21st@m"]["mcp_calls"] == 2  # one of them from the subagent file
    assert rows["my server"]["mcp_calls"] == 1 and rows["my server"]["kind"] == "mcp"
    assert (rows["kit@m"]["agent_spawns"], rows["kit@m"]["skills"], rows["kit@m"]["sessions"]) == (1, 1, 1)
    assert rows["hooky@m"]["hook_runs"] == 2 and rows["stopper@m"]["hook_runs"] == 1
    assert rows["hooky@m"]["last_used"].startswith("2026-01-01")
    assert rep["used"] == ["21st@m", "hooky@m", "kit@m", "my server", "stopper@m"]
    assert rep["unused"] == ["idle@m", "quiet"]
    assert {c["name"]: c["why"] for c in rep["cannot_tell"]} == {
        "modonly@m": "no trace possible", "styler@m": "no trace possible",
        "twin-a@m": "only shared hooks or skill names", "twin-b@m": "only shared hooks or skill names"}
    assert rep["shared_hooks"] == [{"plugins": ["twin-a@m", "twin-b@m"], "runs": 1}]
    text = "\n".join(report_lines(rep))
    assert "lower bound" in text and "do-not-leak" not in text + json.dumps(rep)


def test_scan_is_incremental_and_never_counts_twice(tmp_path):
    data, cfg = _build(tmp_path)
    first = plugin_report(data, cfg)
    assert plugin_report(data, cfg) == first
    path = tmp_path / "projects" / PROJ / f"{SID}.jsonl"
    with open(path, "ab") as f:
        f.write((json.dumps(_tool("t9", "mcp__my_server__do", {})) + "\n").encode())
    archive_tree(tmp_path / "projects", data)
    rows = {r["name"]: r for r in plugin_report(data, cfg)["rows"]}
    assert rows["my server"]["mcp_calls"] == 2 and rows["21st@m"]["mcp_calls"] == 2


def test_status_prints_the_plugin_lists(tmp_path, monkeypatch, capsys):
    data, cfg = _build(tmp_path)
    monkeypatch.setattr(cli, "parse_with_config", lambda c: None)
    monkeypatch.setattr(cli, "score_sessions", lambda d: None)
    monkeypatch.setattr(cli, "skill_report", lambda *a: {
        "never_used": [], "used": [], "unmatched_commands": 0,
        "tokens": {"total_unused": 0, "mean_per_session": 0, "sessions": 0}})
    monkeypatch.setattr(cli, "skill_status", lambda *a, **k: {"skills": [], "never_used": [], "baseline": None})
    cli.run_status(cfg)
    assert "unused (traceable, no evidence): idle@m, quiet" in capsys.readouterr().out
    cli.run_status(cfg, as_json=True)
    assert "21st@m" in json.loads(capsys.readouterr().out)["plugins"]["used"]


def test_nothing_archived_gives_no_report(tmp_path):
    assert plugin_report(tmp_path / "data", {}) is None and report_lines(None) == []


def test_status_message_credits_and_quiet_hook_plugins_are_not_unused(tmp_path):
    # caveman logs its statusMessage in the command field; site has skills plus a mod; sec has skills plus a quiet hook
    root, data, home = tmp_path / "projects", tmp_path / "data", tmp_path / "home" / ".claude"
    step = {"type": "command", "command": "node act.js", "statusMessage": "Loading caveman mode..."}
    plugins = {"caveman": {".claude-plugin/plugin.json": {"name": "caveman", "hooks": {"SessionStart": [{"hooks": [step]}]}}},
               "site": {"skills/brief/SKILL.md": "---\nname: brief\n---\n", "hooks/hooks.json": {"modules": ["./r.js"]}},
               "sec": {"skills/scan/SKILL.md": "---\nname: scan\n---\n",
                       "hooks/hooks.json": {"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "sh h.sh"}]}]}}},
               "plain": {"skills/idle/SKILL.md": "---\nname: idle\n---\n"}}
    installed = {}
    for name, files in plugins.items():
        for rel, d in files.items():
            _put(home / "plugins" / "cache" / name / rel, d)
        installed[f"{name}@m"] = [{"installPath": str(home / "plugins" / "cache" / name)}]
    _put(home / "plugins" / "installed_plugins.json", {"plugins": installed})
    _put(home / "settings.json", {"enabledPlugins": dict.fromkeys(installed, True)})
    write_jsonl(root / PROJ / f"{SID}.jsonl", [user(SID, "go"), _hook("h1", "Loading caveman mode...", event="SessionStart")])
    archive_tree(root, data)
    rep = plugin_report(data, {"data_dir": data, "claude_home": home})
    assert rep["used"] == ["caveman@m"] and rep["unused"] == ["plain@m"]
    assert {c["name"]: c["why"] for c in rep["cannot_tell"]} == {
        "sec@m": "hooks may run without a log line", "site@m": "hooks may run without a log line"}
