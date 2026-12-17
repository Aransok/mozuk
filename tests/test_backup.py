import json
import shutil
import sqlite3
import subprocess

import keyring
import pytest
from keyring.backend import KeyringBackend

from conftest import append_lines
from mozuk import backup
from mozuk.archive import archive_tree
from mozuk.cli import main


def _restic_or_none():
    try:
        return backup.find_restic()
    except backup.BackupError:
        return None


RESTIC = _restic_or_none()
needs_restic = pytest.mark.skipif(RESTIC is None, reason="restic not installed")


class MemKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.store = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        self.store.pop((service, username), None)


@pytest.fixture
def kr():
    old = keyring.get_keyring()
    mem = MemKeyring()
    keyring.set_keyring(mem)
    yield mem
    keyring.set_keyring(old)


@pytest.fixture
def env(projects_tree, tmp_path, kr):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    brain = sqlite3.connect(data / "notes.brain")
    brain.execute("CREATE TABLE t(x)")
    brain.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(5)])
    brain.commit()
    brain.close()
    cfg = {"data_dir": data, "backup_repo": tmp_path / "repo", "backup_backend": "local",
           "backup_s3_url": "", "projects_root": projects_tree.root}
    return cfg


def _password(kr):
    return kr.store[(backup.SERVICE, backup.PW_NAME)]


def _snapshots(cfg, kr):
    out = subprocess.run([RESTIC, "-r", str(cfg["backup_repo"]), "snapshots", "--json", "--tag", "mozuk"],
                         env={**backup.os.environ, "RESTIC_PASSWORD": _password(kr)},
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_forget_has_retention():
    cmd = backup.forget_cmd()
    s = " ".join(cmd)
    assert cmd[0] == "forget" and "--prune" in cmd and "--tag mozuk" in s
    assert "--keep-daily 7" in s and "--keep-weekly 4" in s and "--keep-monthly 12" in s


def test_refuse_repo_inside_data_dir(env, kr, capsys):
    env["backup_repo"] = env["data_dir"] / "repo"
    assert backup.run_backup(env) == 1
    assert "inside data_dir" in capsys.readouterr().err
    assert not (env["data_dir"] / "repo").exists() and not kr.store


def test_s3_env_from_keyring(kr):
    kr.set_password("mozuk", "s3-access-key", "AK")
    kr.set_password("mozuk", "s3-secret-key", "SK")
    cfg = {"backup_backend": "s3", "backup_s3_url": "s3:https://host/bucket", "backup_repo": "unused"}
    repo, e = backup.repo_env(cfg, "pw")
    assert repo == "s3:https://host/bucket"
    assert e["AWS_ACCESS_KEY_ID"] == "AK" and e["AWS_SECRET_ACCESS_KEY"] == "SK" and e["RESTIC_PASSWORD"] == "pw"
    kr.delete_password("mozuk", "s3-secret-key")
    with pytest.raises(backup.BackupError, match="S3 keys missing"):
        backup.repo_env(cfg, "pw")


@needs_restic
def test_backup_twice_and_password_hidden(env, kr, projects_tree, tmp_path, capsys):
    assert backup.run_backup(env) == 0
    first = capsys.readouterr()
    assert "created restic repo" in first.out and "Credential Manager" in first.out
    snaps = _snapshots(env, kr)
    assert len(snaps) == 1 and snaps[0]["tags"] == ["mozuk"]
    assert not (env["data_dir"] / backup.STAGING).exists()

    append_lines(projects_tree.main, 3)
    archive_tree(projects_tree.root, env["data_dir"])
    assert backup.run_backup(env) == 0
    second = capsys.readouterr()
    assert "created restic repo" not in second.out and "snapshot=" in second.out
    assert len(_snapshots(env, kr)) == 2

    pw = _password(kr).encode()
    assert pw not in (first.out + first.err + second.out + second.err).encode()
    for p in tmp_path.rglob("*"):
        if p.is_file():
            assert pw not in p.read_bytes(), p


@needs_restic
def test_repo_exists_without_password(env, kr, capsys):
    assert backup.run_backup(env) == 0
    kr.store.clear()
    capsys.readouterr()
    assert backup.run_backup(env) == 1
    assert "already exists but the keyring has no password" in capsys.readouterr().err
    assert not kr.store


@needs_restic
def test_restore_roundtrip_and_refusals(env, kr, tmp_path, capsys, monkeypatch):
    assert backup.run_backup(env) == 0
    capsys.readouterr()
    to = tmp_path / "restored"
    monkeypatch.setenv("MOZUK_DATA", str(env["data_dir"]))
    monkeypatch.setenv("MOZUK_BACKUP_REPO", str(env["backup_repo"]))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    assert main(["restore", "--to", str(to)]) == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out and "PASS" in out
    src = backup.archive_stats(env["data_dir"] / "archive")
    assert backup.archive_stats(to / "archive") == src
    assert (to / "archive" / "index.sqlite").is_file() and (to / "notes.brain").is_file()
    con = sqlite3.connect(to / "notes.brain")
    assert con.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 5
    con.close()
    assert not list(tmp_path.glob("mozuk-restore-*"))

    assert backup.run_restore(env, to) == 1
    assert "not an empty folder" in capsys.readouterr().err


def test_verify_detects_truncated_archive(env, tmp_path, capsys):
    staging = tmp_path / "stage"
    manifest = backup.build_staging(env["data_dir"], staging)
    copy = tmp_path / "copy"
    shutil.copytree(env["data_dir"] / "archive", copy / "archive",
                    ignore=shutil.ignore_patterns("index.sqlite*"))
    for db in manifest["dbs"]:
        (copy / db["path"]).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(staging / "db" / (db["path"] + ".vacuum"), copy / db["path"])
    assert all(ok for _, ok, _ in backup.verify(copy, manifest))

    victim = max((copy / "archive").rglob("*.zst"), key=lambda p: p.stat().st_size)
    with open(victim, "r+b") as f:
        f.truncate(victim.stat().st_size - 10)
    rows = dict((name, ok) for name, ok, _ in backup.verify(copy, manifest))
    assert rows["archive bytes"] is False and rows["archive >= index bytes"] is False
    backup.print_table(backup.verify(copy, manifest))
    assert "FAIL" in capsys.readouterr().out
