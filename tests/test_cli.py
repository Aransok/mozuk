import json
from pathlib import Path

import pytest

from mozuk.cli import main
from mozuk.hook import lock_path

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"


@pytest.mark.parametrize("cmd", ["setup", "stats"])
def test_unimplemented_command_exits_2(cmd):
    assert main([cmd]) == 2


def test_archive_runs_then_nothing_new(projects_tree, tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    monkeypatch.setenv("MOZUK_DATA", str(data))
    monkeypatch.setenv("MOZUK_PROJECTS", str(projects_tree.root))
    monkeypatch.setenv("MOZUK_CLAUDE_HOME", str(tmp_path / "claude"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    lock = lock_path(data)
    lock.parent.mkdir(parents=True)
    lock.write_text("1 1")
    assert main(["archive"]) == 0
    first = capsys.readouterr().out
    assert f"new={len(projects_tree.files)}" in first and "sessions=1" in first
    assert not lock.exists()
    assert main(["archive"]) == 0
    assert "new=0" in capsys.readouterr().out
    assert (data / "archive" / "archive.log").read_text(encoding="utf-8").count("summaries: summaries off") == 2


def test_hooks_json_matchers():
    h = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["SessionStart"]
    assert {e["matcher"] for e in h} == {"startup", "resume", "compact"}
    assert all(e["hooks"][0]["command"] == "mozuk hook session-start" for e in h)


def test_plugin_json_and_no_bin():
    assert json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["name"] == "mozuk"
    assert not (PLUGIN / "bin").exists()


def test_since_filter_by_mtime(tmp_path):
    import os
    from mozuk.cli import _since_filter
    old, new = tmp_path / "old", tmp_path / "new"
    old.write_text("x")
    new.write_text("x")
    os.utime(old, (1_700_000_000, 1_700_000_000))  # 2023
    keep = _since_filter("2026-10-23")
    os.utime(new, None)
    assert not keep(old) and keep(new)


def test_doctor_is_wired(monkeypatch):
    import mozuk.cli as cli
    monkeypatch.setattr(cli, "run_doctor", lambda cfg: 7)
    assert cli.main(["doctor"]) == 7

def test_backup_is_wired(monkeypatch):
    import mozuk.cli as cli
    monkeypatch.setattr(cli, "run_backup", lambda cfg: 7)
    assert cli.main(["backup"]) == 7


def test_install_import_prints_counts_and_forgotten(monkeypatch, capsys, tmp_path):
    from mozuk import cli, decisions, history_index
    cfg = {"data_dir": tmp_path}
    monkeypatch.setattr(cli, "run_archive", lambda: 0)
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "sync", lambda c, **k: {"chunks": 7, "needs_embedding": 0, "reason": ""})
    monkeypatch.setattr(decisions, "sync", lambda c: {"decisions": 2})
    monkeypatch.setattr(decisions, "forgotten", lambda c: [{"ts": "2026-01-02T00:00:00", "project": "p", "text": "use X"}])
    assert cli.run_install_import(ignore_ram=True) == 0
    assert capsys.readouterr().out.splitlines()[1:] == ["imported: 7 chunks, 2 decisions",
                                                        "forgotten decision (2026-01-02, p): use X"]


def test_install_import_is_deferred_not_refused_on_low_ram(monkeypatch, capsys, tmp_path):
    import time
    from mozuk import cli, ram
    monkeypatch.setattr(ram, "free_ram", lambda: 1024 ** 3 // 2)
    monkeypatch.setattr(cli, "load_config", lambda: {"data_dir": tmp_path})
    monkeypatch.setattr(cli, "run_archive", lambda: 1 / 0)  # nothing heavy runs
    t = time.monotonic()
    assert cli.run_install_import() == 0  # exit 0: a low-RAM machine is not an install failure
    assert time.monotonic() - t < 2  # and it never waits
    out = capsys.readouterr()
    assert out.out.count("\n") == 1 and out.out.startswith("history import deferred: 0.5 GB RAM free, 1 GB needed")
    assert out.err == "" and "--ignore-ram" not in out.out
    assert cli.import_pending_path(tmp_path).is_file()


def test_deferred_marker_is_cleared_when_the_import_finally_runs(monkeypatch, tmp_path):
    from mozuk import cli, decisions, history_index
    cli.import_pending_path(tmp_path).write_text("deferred\n")
    monkeypatch.setattr(cli, "run_archive", lambda: 0)
    monkeypatch.setattr(cli, "load_config", lambda: {"data_dir": tmp_path})
    monkeypatch.setattr(history_index, "sync", lambda c, **k: {"chunks": 1, "needs_embedding": 0, "reason": ""})
    monkeypatch.setattr(decisions, "sync", lambda c: {"decisions": 0})
    monkeypatch.setattr(decisions, "forgotten", lambda c: [])
    assert cli.run_install_import(ignore_ram=True) == 0
    assert not cli.import_pending_path(tmp_path).exists()


def test_install_import_only_flag_runs_the_import_and_leaves_the_rules_alone(monkeypatch, tmp_path):
    from mozuk import cli, rules_pack
    monkeypatch.setattr(cli, "run_install_import", lambda ignore_ram=False: 0)
    monkeypatch.setattr(rules_pack, "install", lambda *a, **k: 1 / 0)  # honest mode is never touched
    assert cli.main(["install", "--import-only"]) == 0


def test_first_archive_makes_the_marker_key_before_it_writes(projects_tree, tmp_path, monkeypatch):
    from mozuk import cli, markers
    data = tmp_path / "data"
    for k, v in (("MOZUK_DATA", data), ("MOZUK_PROJECTS", projects_tree.root), ("MOZUK_CLAUDE_HOME", tmp_path / "claude"),
                 ("MOZUK_CONFIG", tmp_path / "none.toml")):
        monkeypatch.setenv(k, str(v))
    seen = []
    monkeypatch.setattr(markers, "ensure_fresh_key", lambda d: seen.append(any((Path(d) / "archive").rglob("*.zst"))))
    real = cli.archive_tree
    monkeypatch.setattr(cli, "archive_tree", lambda *a, **k: seen.append("archived") or real(*a, **k))
    assert main(["archive"]) == 0
    assert seen == [False, "archived"]  # the key comes first, while the archive is still empty
