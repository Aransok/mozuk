# SPDX-License-Identifier: AGPL-3.0-or-later
"""mozuk backup / restore (R8, R9) on top of restic.

Snapshot layout (paths relative to data_dir, restic run with cwd=data_dir):
  archive/...                      live archive minus SQLite files and the lock
  .backup-staging/manifest.json    sizes, sha256 and counts for verify
  .backup-staging/db/<rel>.vacuum  VACUUM INTO copy of every *.sqlite / *.brain
Restore finds manifest.json anywhere in the restored tree, so it works whether
restic stored the paths relative or absolute.
"""
import glob
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import keyring

from .hook import _take_lock, lock_path

SERVICE = "mozuk"
PW_NAME = "restic-password"
STAGING = ".backup-staging"
TAG = ["--tag", "mozuk", "--host", "mozuk"]
RETENTION = ["--keep-daily", "7", "--keep-weekly", "4", "--keep-monthly", "12"]
EXCLUDES = ["*.sqlite", "*.sqlite-*", "*.brain", "*.brain-*", "archive.lock", "write.lock"]
NO_REPO = 10  # restic exit code: repository does not exist


class BackupError(Exception):
    pass


def find_restic():
    exe = shutil.which("restic")
    if exe:
        return exe
    pattern = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages",
                           "restic.restic_*", "restic*.exe")
    hits = sorted(glob.glob(pattern))
    if hits:
        return hits[-1]
    raise BackupError("restic not found. Fix: winget install restic.restic")


def repo_env(cfg, password):
    """Repo string plus the subprocess env. Secrets only ever go into this env."""
    env = dict(os.environ, RESTIC_PASSWORD=password)
    if cfg.get("backup_backend", "local") == "s3":
        url = cfg.get("backup_s3_url") or ""
        if not url.startswith("s3:"):
            raise BackupError("backup_backend is s3 but backup_s3_url is not set (s3:https://host/bucket)")
        ak = keyring.get_password(SERVICE, "s3-access-key")
        sk = keyring.get_password(SERVICE, "s3-secret-key")
        if not ak or not sk:
            raise BackupError("S3 keys missing in keyring. Fix: python -m keyring set mozuk s3-access-key "
                              "(and s3-secret-key)")
        env.update(AWS_ACCESS_KEY_ID=ak, AWS_SECRET_ACCESS_KEY=sk)
        return url, env
    return str(cfg["backup_repo"]), env


def _restic(restic, repo, env, *args, cwd=None):
    return subprocess.run([restic, "-r", repo, *args], env=env, cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def _check(proc, what):
    if proc.returncode != 0:
        raise BackupError(f"restic {what} failed (exit {proc.returncode}): {proc.stderr.strip()[-800:]}")
    return proc


def forget_cmd():
    return ["forget", *TAG[:2], "--group-by", "tags", *RETENTION, "--prune"]


def _inside(child, parent):
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _row_counts(db):
    conn = sqlite3.connect(db)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {n: conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}
    finally:
        conn.close()


def archive_stats(archive_dir):
    files = [p for p in Path(archive_dir).rglob("*.zst") if p.is_file()]
    return {"files": len(files), "bytes": sum(p.stat().st_size for p in files)}


def build_staging(data_dir, staging):
    """VACUUM INTO every DB first, then count archive files (index never claims more than files hold)."""
    staging.mkdir(parents=True)
    dbs = []
    for pat in ("*.sqlite", "*.brain"):
        for src in sorted(data_dir.rglob(pat)):
            if _inside(src, staging):
                continue
            rel = src.relative_to(data_dir).as_posix()
            dst = staging / "db" / (rel + ".vacuum")
            dst.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(src, timeout=30)
            try:
                conn.execute("VACUUM INTO ?", (str(dst),))
            finally:
                conn.close()
            dbs.append({"path": rel, "size": dst.stat().st_size, "sha256": _sha256(dst),
                        "rows": _row_counts(dst)})
    manifest = {"created": time.strftime("%Y-%m-%dT%H:%M:%S"), "dbs": dbs,
                "archive": archive_stats(data_dir / "archive")}
    (staging / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def _ensure_repo(restic, repo, env, cfg):
    """Return the password, creating it and the repo on first use."""
    pw = keyring.get_password(SERVICE, PW_NAME)
    probe = _restic(restic, repo, dict(env, RESTIC_PASSWORD=pw or "probe"), "cat", "config")
    if probe.returncode != NO_REPO:
        if pw is None:
            raise BackupError(f"restic repo {repo} already exists but the keyring has no password "
                              f"({SERVICE}/{PW_NAME}). Restore it with: python -m keyring set {SERVICE} "
                              f"{PW_NAME}. Nothing was created.")
        _check(probe, "open repo")
        return pw
    if pw is None:
        pw = secrets.token_urlsafe(32)
        keyring.set_password(SERVICE, PW_NAME, pw)
    _check(_restic(restic, repo, dict(env, RESTIC_PASSWORD=pw), "init"), "init")
    print(f"mozuk backup: created restic repo at {repo}")
    print("WARNING: the repo password lives only in Windows Credential Manager "
          f"({SERVICE}/{PW_NAME}). Save it somewhere else too (recovery sheet: mozuk setup).")
    if cfg.get("backup_backend", "local") == "local":
        print("WARNING: a repo on the same disk does not survive disk loss. "
              "Point backup_repo at a USB drive, e.g. E:\\mozuk-backup.")
    return pw


def run_backup(cfg, prune=True):
    data_dir = Path(cfg["data_dir"])
    try:
        if cfg.get("backup_backend", "local") == "local" and _inside(cfg["backup_repo"], data_dir):
            raise BackupError(f"backup_repo {cfg['backup_repo']} is inside data_dir {data_dir}; pick a folder outside it")
        if not (data_dir / "archive").is_dir():
            raise BackupError(f"nothing to back up: {data_dir / 'archive'} does not exist")
        restic = find_restic()
        repo, env = repo_env(cfg, "")
        env["RESTIC_PASSWORD"] = _ensure_repo(restic, repo, env, cfg)
        lock = lock_path(data_dir)
        if not _take_lock(lock):
            raise BackupError("an archive run is in progress; try again in a minute")
        staging = data_dir / STAGING
        try:
            shutil.rmtree(staging, ignore_errors=True)
            build_staging(data_dir, staging)
            excl = [a for p in EXCLUDES for a in ("--exclude", p)]
            paths = ["archive", STAGING]
            if (data_dir / "assets").is_dir():  # asset vault: scripts, params, meta; GLBs only when asked (they rebuild)
                paths.append("assets")
                if not cfg.get("assets", {}).get("backup_glb", False):
                    excl += ["--exclude", "*.glb"]
            out = _check(_restic(restic, repo, env, "backup", "--json", *TAG, *excl, *paths,
                                 cwd=data_dir), "backup")
        finally:
            shutil.rmtree(staging, ignore_errors=True)
            lock.unlink(missing_ok=True)
        if prune:  # migrate-markers snapshots with prune=False: it never removes a snapshot
            _check(_restic(restic, repo, env, *forget_cmd()), "forget")
    except BackupError as e:
        print(f"mozuk backup: {e}", file=sys.stderr)
        return 1
    summary = next((json.loads(x) for x in out.stdout.splitlines()
                    if x.startswith("{") and '"summary"' in x), {})
    print(f"mozuk backup: snapshot={summary.get('snapshot_id', '?')[:8]} "
          f"files={summary.get('total_files_processed', '?')} bytes={summary.get('total_bytes_processed', '?')}")
    return 0


def verify(data_dir, manifest):
    """Return [(check, ok, detail)] for a restored data_dir."""
    data_dir = Path(data_dir)
    rows = []
    for db in manifest["dbs"]:
        p = data_dir / db["path"]
        if not p.is_file():
            rows.append((f"db {db['path']}", False, "missing"))
            continue
        ok_sha = _sha256(p) == db["sha256"]
        rows.append((f"sha256 {db['path']}", ok_sha, "match" if ok_sha else "mismatch"))
        conn = sqlite3.connect(p)
        try:
            res = conn.execute("PRAGMA integrity_check").fetchone()[0]
        except sqlite3.DatabaseError as e:
            res = str(e)
        finally:
            conn.close()
        rows.append((f"integrity {db['path']}", res == "ok", res))
    got, want = archive_stats(data_dir / "archive"), manifest["archive"]
    rows.append(("archive file count", got["files"] == want["files"], f"{got['files']} / {want['files']}"))
    rows.append(("archive bytes", got["bytes"] == want["bytes"], f"{got['bytes']} / {want['bytes']}"))
    idx = data_dir / "archive" / "index.sqlite"
    if idx.is_file():
        conn = sqlite3.connect(idx)
        try:
            short = [r[0] for r in conn.execute("SELECT archive_path, archive_bytes FROM file")
                     if not (data_dir / "archive" / r[0]).is_file()
                     or (data_dir / "archive" / r[0]).stat().st_size < r[1]]
        except sqlite3.DatabaseError as e:
            short = [str(e)]
        finally:
            conn.close()
        rows.append(("archive >= index bytes", not short, f"{len(short)} short" + (f": {short[0]}" if short else "")))
    return rows


def print_table(rows):
    w = max(len(r[0]) for r in rows)
    print(f"{'CHECK'.ljust(w)}  RESULT  DETAIL")
    for name, ok, detail in rows:
        print(f"{name.ljust(w)}  {'PASS' if ok else 'FAIL':6}  {detail}")


def run_restore(cfg, to):
    target = Path(to).resolve()
    created = not target.exists()
    try:
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise BackupError(f"{target} exists and is not an empty folder")
        restic = find_restic()
        repo, env = repo_env(cfg, "")
        pw = keyring.get_password(SERVICE, PW_NAME)
        if pw is None:
            raise BackupError(f"no restic password in keyring ({SERVICE}/{PW_NAME}). "
                              f"Fix: python -m keyring set {SERVICE} {PW_NAME}")
        env["RESTIC_PASSWORD"] = pw
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="mozuk-restore-", dir=target.parent))
        try:
            _check(_restic(restic, repo, env, "restore", "latest", *TAG, "--target", str(tmp)), "restore")
            mf = next((p for p in tmp.rglob("manifest.json") if p.parent.name == STAGING), None)
            if mf is None:
                raise BackupError("latest snapshot has no manifest.json")
            manifest = json.loads(mf.read_text(encoding="utf-8"))
            target.mkdir(exist_ok=True)
            shutil.move(str(mf.parent.parent / "archive"), str(target / "archive"))
            for db in manifest["dbs"]:
                dst = target / db["path"]
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(mf.parent / "db" / (db["path"] + ".vacuum")), str(dst))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    except BackupError as e:
        if created:
            shutil.rmtree(target, ignore_errors=True)
        print(f"mozuk restore: {e}", file=sys.stderr)
        return 1
    rows = verify(target, manifest)
    print(f"mozuk restore: restored into {target}")
    print_table(rows)
    return 0 if all(ok for _, ok, _ in rows) else 1
