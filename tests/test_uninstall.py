import json
from types import SimpleNamespace

from mozuk import cli, rules_pack, uninstall


def fake_runner(texts):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "schtasks":
            return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: not found")
        return SimpleNamespace(returncode=texts.get(cmd[1], (0, ""))[0], stdout=texts.get(cmd[1], (0, ""))[1], stderr="")
    return run, calls


def setup(tmp_path):
    home, data = tmp_path / "claude", tmp_path / "data"
    rules_pack.install(home, honest=True, handoff=True)
    (home / "rules" / "mine.md").write_text("user rule", "utf-8")
    data.mkdir()
    (data / "archive.db").write_text("x", "utf-8")
    settings = {"model": "opus", "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "mozuk hook session-start"}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": '"C:/py/python.exe" -m mozuk.forge.routerhook'},
                                        {"type": "command", "command": "node other.js"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "node mozukish.js"}]}]}}
    (home / "settings.json").write_text(json.dumps(settings), "utf-8")
    return {"claude_home": home, "data_dir": data}


def test_uninstall_removes_what_mozuk_added_and_keeps_the_rest(tmp_path, capsys):
    cfg = setup(tmp_path)
    run, calls = fake_runner({"plugin": (0, "Successfully uninstalled"), "mcp": (1, 'No MCP server named "mozuk"')})
    assert uninstall.run(cfg, claude="claude", runner=run, ask=lambda _: "delete") == 0
    home = cfg["claude_home"]
    assert sorted(p.name for p in (home / "rules").iterdir()) == ["mine.md"]
    s = json.loads((home / "settings.json").read_text("utf-8"))
    assert s["model"] == "opus" and list(s["hooks"]) == ["UserPromptSubmit", "Stop"]
    assert s["hooks"]["UserPromptSubmit"][0]["hooks"] == [{"type": "command", "command": "node other.js"}]
    assert (home / "settings.json.mozuk-bak").is_file()
    assert (cfg["data_dir"] / "archive.db").is_file()  # no --purge: never asked, never deleted
    assert ["claude", "mcp", "remove", "mozuk", "--scope", "user"] in calls
    out = capsys.readouterr().out
    assert "MCP server mozuk: not present" in out and "FAIL" not in out


def test_purge_asks_and_only_deletes_on_the_exact_word(tmp_path):
    cfg = setup(tmp_path)
    run, _ = fake_runner({})
    assert uninstall.run(cfg, purge=True, claude="claude", runner=run, ask=lambda _: "yes") == 0
    assert cfg["data_dir"].exists()
    assert uninstall.run(cfg, purge=True, claude="claude", runner=run, ask=lambda _: "delete") == 0
    assert not cfg["data_dir"].exists()


def test_a_failed_step_is_reported_and_exits_1(tmp_path, capsys):
    cfg = setup(tmp_path)
    run, _ = fake_runner({"plugin": (1, "network error")})
    assert uninstall.run(cfg, claude="claude", runner=run) == 1
    assert "FAIL  plugin mozuk@mozuk and its hooks: failed (exit 1): network error" in capsys.readouterr().out


def test_no_claude_cli_prints_the_commands(tmp_path, capsys):
    cfg = setup(tmp_path)
    run, _ = fake_runner({})
    assert uninstall.run(cfg, claude="", runner=run) == 0  # a warning: the user runs the printed commands
    assert "WARN  MCP server mozuk: claude CLI not found; run: claude mcp remove mozuk --scope user" in capsys.readouterr().out


def test_uninstall_is_wired_and_never_imports(monkeypatch):
    seen = {}
    monkeypatch.setattr(uninstall, "run", lambda cfg, purge: seen.update(purge=purge) or 0)
    monkeypatch.setattr(cli, "run_install_import", lambda *a: (_ for _ in ()).throw(AssertionError("import ran")))
    assert cli.main(["uninstall", "--purge"]) == 0 and seen["purge"] is True
