import json
import os
import sys
import time
from collections import namedtuple

import keyring
import pytest

from mozuk import doctor, rescrub
from mozuk.doctor import main, run_checks

DAY = 86400
GB = 1024 ** 3
SECRET = "SECRET-VALUE-123"
Usage = namedtuple("Usage", "total used free")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    claude.mkdir()
    (claude / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 3650}), encoding="utf-8")
    data = tmp_path / "data"
    (data / "archive").mkdir(parents=True)
    (data / "archive" / "a.jsonl.zst").write_bytes(b"x")
    rescrub.stamp(data)  # a current install has the scrub-rules stamp
    repo = tmp_path / "backup"
    (repo / "snapshots").mkdir(parents=True)
    (repo / "snapshots" / "snap.tar").write_bytes(b"x")
    monkeypatch.setattr(doctor, "find_restic", lambda: "C:/bin/restic.exe")
    monkeypatch.setattr(doctor, "hook_command_path", lambda *a, **k: "C:/bin/mozuk.exe")
    monkeypatch.setattr(keyring, "get_password", lambda service, user: SECRET)
    monkeypatch.setattr(doctor.shutil, "disk_usage", lambda p: Usage(100 * GB, 0, 100 * GB))
    return {
        "data_dir": data,
        "projects_root": tmp_path / "projects",
        "claude_home": claude,
        "backup_repo": repo,
        "backup_backend": "local",
    }


def age(path, days):
    t = time.time() - days * DAY
    os.utime(path, (t, t))


def out_of(cfg, capsys):
    rc = main(cfg)
    return rc, capsys.readouterr().out


def test_all_green(cfg, capsys):
    rc, out = out_of(cfg, capsys)
    assert rc == 0
    assert "FAIL" not in out
    assert "FIX" not in out
    assert SECRET not in out


def test_python_too_old(cfg, capsys, monkeypatch):
    monkeypatch.setattr(doctor.sys, "version_info", (3, 10, 9, "final", 0))
    rc, out = out_of(cfg, capsys)
    assert rc == 1
    assert "winget install Python.Python.3.11" in out


def test_zstandard_missing(cfg, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "zstandard", None)
    rc, out = out_of(cfg, capsys)
    assert rc == 1
    assert "pip install zstandard" in out


def test_restic_missing_fails_when_backups_are_set_up(cfg, capsys, monkeypatch):
    monkeypatch.setattr(doctor, "find_restic", lambda: None)  # the fixture's repo holds snapshots: backups are in use
    rc, out = out_of(cfg, capsys)
    assert rc == 1
    assert "restic" in out and "FAIL" in out and "winget install restic.restic" in out


def test_restic_missing_is_a_warning_before_backups_are_set_up(cfg, capsys, monkeypatch):
    monkeypatch.setattr(doctor, "find_restic", lambda: None)
    cfg["backup_repo"] = cfg["data_dir"].parent / "no-backup-yet"
    rc, out = out_of(cfg, capsys)
    assert rc == 0
    assert "WARN" in out and "only needed for mozuk backup" in out and "FIX restic: winget install restic.restic" in out
    assert "FAIL" not in out


def test_restic_missing_with_backup_enabled_in_config_fails(cfg, capsys, monkeypatch):
    monkeypatch.setattr(doctor, "find_restic", lambda: None)
    cfg["backup_repo"] = cfg["data_dir"].parent / "no-backup-yet"
    cfg["backup_enabled"] = True
    assert out_of(cfg, capsys)[0] == 1


def test_keyring_entry_missing(cfg, capsys, monkeypatch):
    monkeypatch.setattr(keyring, "get_password", lambda service, user: None)
    rc, out = out_of(cfg, capsys)
    assert rc == 1
    assert "FIX keyring: mozuk backup" in out


def test_user_cleanup_missing(cfg, capsys):
    (cfg["claude_home"] / "settings.json").write_text("{}", encoding="utf-8")
    rc, out = out_of(cfg, capsys)
    assert rc == 0  # a warning, not a failure
    assert any(ln.startswith("cleanupPeriodDays") and "WARN" in ln for ln in out.splitlines())
    assert 'set "cleanupPeriodDays": 3650 in ' + str(cfg["claude_home"] / "settings.json") in out


def test_user_cleanup_too_low(cfg, capsys):
    (cfg["claude_home"] / "settings.json").write_text('{"cleanupPeriodDays": 30}', encoding="utf-8")
    rc, out = out_of(cfg, capsys)
    assert rc == 0 and "WARN" in out
    assert "user level 30" in out


def test_project_cleanup_too_low_is_named(cfg, capsys):
    proj = cfg["data_dir"].parent / "myproj"
    (proj / ".claude").mkdir(parents=True)
    settings = proj / ".claude" / "settings.json"
    settings.write_text('{"cleanupPeriodDays": 30}', encoding="utf-8")
    session_dir = cfg["projects_root"] / "-myproj"
    session_dir.mkdir(parents=True)
    line = json.dumps({"cwd": str(proj)})
    (session_dir / "s1.jsonl").write_text(line + "\n", encoding="utf-8")
    rc, out = out_of(cfg, capsys)
    assert rc == 0 and "WARN" in out
    assert str(settings) + " sets 30" in out
    assert 'set "cleanupPeriodDays": 3650 in ' + str(settings) in out


def test_empty_archive_on_a_fresh_install_is_ok(cfg, capsys):
    (cfg["data_dir"] / "archive" / "a.jsonl.zst").unlink()
    rc, out = out_of(cfg, capsys)
    assert rc == 0 and "FAIL" not in out and "WARN" not in out
    assert any(ln.startswith("archive age") and "OK" in ln and "nothing archived yet" in ln for ln in out.splitlines())


def test_no_archive_but_history_older_than_7_days_is_a_warning(cfg, capsys):
    (cfg["data_dir"] / "archive" / "a.jsonl.zst").unlink()
    session = cfg["projects_root"] / "-p" / "s1.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text("{}\n", encoding="utf-8")
    age(session, 8)
    rc, out = out_of(cfg, capsys)
    assert rc == 0 and "FAIL" not in out
    assert any(ln.startswith("archive age") and "WARN" in ln for ln in out.splitlines())
    assert "FIX archive age: mozuk archive" in out
    age(session, 3)  # recent history only: still fine
    assert "WARN" not in out_of(cfg, capsys)[1]


def test_archive_too_old(cfg, capsys):
    age(cfg["data_dir"] / "archive" / "a.jsonl.zst", 3)
    rc, out = out_of(cfg, capsys)
    assert rc == 1
    assert "FIX archive age: mozuk archive" in out


def test_backup_too_old(cfg, capsys):
    age(cfg["backup_repo"] / "snapshots" / "snap.tar", 9)
    rc, out = out_of(cfg, capsys)
    assert rc == 1
    assert "FIX backup age: mozuk backup" in out


def test_backup_age_is_skipped_before_backups_are_set_up(cfg, capsys):
    cfg["backup_repo"] = cfg["data_dir"].parent / "no-backup-yet"
    checks = {c.name: c for c in run_checks(cfg)}
    assert checks["backup age"].ok is None and "not set up yet" in checks["backup age"].detail
    assert out_of(cfg, capsys)[0] == 0


def test_backup_s3_is_skipped(cfg, capsys):
    cfg["backup_backend"] = "s3"
    checks = {c.name: c for c in run_checks(cfg)}
    assert checks["backup age"].ok is None
    assert "not checked for s3" in checks["backup age"].detail


def test_disk_low(cfg, capsys, monkeypatch):
    monkeypatch.setattr(doctor.shutil, "disk_usage", lambda p: Usage(10 * GB, 9 * GB, 1 * GB))
    rc, out = out_of(cfg, capsys)
    assert rc == 1
    assert "free disk space or move data_dir" in out


def test_hook_command_git_bash_needs_exe_or_script_not_cmd(tmp_path):
    cmd_only, exe, script = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for d in (cmd_only, exe, script):
        d.mkdir()
    (cmd_only / "mozuk.cmd").write_text("@echo off")
    (exe / "mozuk.exe").write_bytes(b"MZ")
    (script / "mozuk").write_text("#!/bin/sh")
    assert doctor.hook_command_path(str(cmd_only), windows=True) is None
    assert doctor.hook_command_path(os.pathsep.join([str(cmd_only), str(exe)]), windows=True) == str(exe / "mozuk.exe")
    assert doctor.hook_command_path(str(script), windows=True) == str(script / "mozuk")


def test_context_mode_check(tmp_path):
    home = tmp_path / "claude"
    home.mkdir()
    cfg = {"claude_home": home}
    assert doctor._check_context_mode(cfg, 0).ok is None  # no settings file: not installed
    (home / "settings.json").write_text('{"enabledPlugins": {"context-mode@context-mode": true}}', "utf-8")
    assert doctor._check_context_mode(cfg, 0).ok is True  # compact is on by default
    off = doctor._check_context_mode({**cfg, "history": {"compact": False}}, 0)
    assert off.ok is False and off.warn and "compact = true" in off.fix


def test_keyring_is_skipped_until_backups_are_set_up(cfg, monkeypatch):
    monkeypatch.setattr(keyring, "get_password", lambda service, user: None)
    cfg["backup_repo"] = cfg["data_dir"].parent / "no-backup-yet"
    c = doctor._check_keyring(cfg, 0)
    assert c.ok is None and "not set up" in c.detail  # a fresh install is not broken


def test_every_check_is_in_the_list():
    assert doctor._check_context_mode in doctor.CHECKS and doctor._check_markers in doctor.CHECKS


def test_embeddings_check_counts_keyword_only_chunks(cfg):
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    from test_history_index import CONVS, Fake, _cfg, _data
    from mozuk import history_index
    assert doctor._check_embeddings(cfg, 0).ok is None  # no index yet
    data = _data(cfg["data_dir"].parent / "h", CONVS)
    hcfg = {**cfg, "data_dir": data}
    history_index.sync(_cfg(data), embedder=Fake(fail=True))
    c = doctor._check_embeddings(hcfg, 0)
    assert c.ok is False and c.warn and "6 of 6" in c.detail and "mozuk history index" in c.fix
    history_index.sync(_cfg(data), embedder=Fake())
    assert doctor._check_embeddings(hcfg, 0).ok is True


@pytest.mark.parametrize("windows, wording, fix", [
    (True, "for Git Bash", "folder holding mozuk.exe"),
    (False, "`mozuk` not on PATH; hooks fail silently", "uv tool update-shell` or add ~/.local/bin to PATH"),
])
def test_hook_command_message_is_os_aware(cfg, monkeypatch, windows, wording, fix):
    monkeypatch.setattr(doctor, "hook_command_path", lambda *a, **k: None)
    monkeypatch.setattr(doctor, "_is_windows", lambda: windows)
    check = next(c for c in run_checks(cfg) if c.name == "hook command")
    assert check.ok is False and wording in check.detail and fix in check.fix
    assert ("Git Bash" in check.detail) is windows
