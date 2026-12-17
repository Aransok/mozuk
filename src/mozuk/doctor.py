# SPDX-License-Identifier: AGPL-3.0-or-later
"""mozuk doctor: health checks with the exact fix command for each failure."""
import glob
import importlib
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import keyring

from mozuk.forge.feedback import NOT_FF, diverged, git, is_lab, lab_repo, read_feedback
from mozuk.forge.report import previous_month

DAY = 86400
GB = 1024 ** 3
MIN_CLEANUP_DAYS = 365
MIN_FREE_GB = 5
DEFAULT_BACKUP_REPO = r"C:\mozuk-backup"
CLEANUP_FIX = 'set "cleanupPeriodDays": 3650 in {}'


@dataclass
class Check:
    name: str
    ok: bool | None  # None = unknown or skipped
    detail: str
    fix: str
    warn: bool = False  # shown as WARN; does not fail the run


def find_restic():
    if shutil.which("restic"):
        return shutil.which("restic")
    pattern = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages", "restic.restic_*", "restic*.exe")
    hits = glob.glob(pattern)
    return hits[0] if hits else None


def _check_python(cfg, now):
    v = sys.version_info
    return Check("python", v[:2] >= (3, 11), f"{v[0]}.{v[1]}.{v[2]}", "winget install Python.Python.3.11")


def _check_zstandard(cfg, now):
    try:
        importlib.import_module("zstandard")
    except ImportError:
        return Check("zstandard", False, "not importable", "pip install zstandard")
    return Check("zstandard", True, "importable", "pip install zstandard")


def backup_in_use(cfg):
    """Backups are set up: the config says so, or the repo already holds snapshots (s3: a URL is set)."""
    if cfg.get("backup_enabled"):
        return True
    if cfg.get("backup_backend", "local") == "s3":
        return bool(cfg.get("backup_s3_url"))
    return (Path(cfg.get("backup_repo", DEFAULT_BACKUP_REPO)) / "snapshots").is_dir()


def _check_restic(cfg, now):
    """restic is only needed for `mozuk backup`: a WARN with the install hint until backups are set up."""
    path = find_restic()
    if path:
        return Check("restic", True, path, "winget install restic.restic")
    if backup_in_use(cfg):
        return Check("restic", False, "not found, and backups are set up", "winget install restic.restic")
    return Check("restic", False, "not found (only needed for mozuk backup)", "winget install restic.restic", warn=True)


def hook_command_path(path=None, windows=os.name == "nt"):
    """Where the hooks' bare `mozuk` resolves. Claude Code runs hooks in Git Bash on
    Windows, which runs mozuk.exe or an extensionless script but not mozuk.cmd."""
    if not windows:
        return shutil.which("mozuk", path=path)
    for d in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep):
        for name in ("mozuk.exe", "mozuk"):
            p = os.path.join(d, name)
            if d and os.path.isfile(p):
                return p
    return None


def _is_windows():
    return os.name == "nt"


def _check_hook_command(cfg, now):
    path = hook_command_path()
    if _is_windows():
        return Check("hook command", path is not None, path or "`mozuk` not on PATH for Git Bash; hooks fail silently",
                     "add the folder holding mozuk.exe to PATH (uv tool update-shell, or the pip Scripts folder)")
    return Check("hook command", path is not None, path or "`mozuk` not on PATH; hooks fail silently",
                 "run `uv tool update-shell` or add ~/.local/bin to PATH")


def _check_keyring(cfg, now):
    fix = "mozuk backup"
    if not backup_in_use(cfg):
        return Check("keyring", None, "backups not set up yet (mozuk backup stores the restic password)", fix)
    try:
        value = keyring.get_password("mozuk", "restic-password")
    except Exception as e:  # keyring backend errors; never print the value
        return Check("keyring", False, f"error: {type(e).__name__}", fix)
    if value is None:
        return Check("keyring", False, "restic-password entry missing", fix)
    return Check("keyring", True, "restic-password entry present", fix)


def _cleanup_value(path):
    """The cleanupPeriodDays int in a settings file, or None if missing or unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("cleanupPeriodDays") if isinstance(data, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _project_cwds(projects_root):
    """One cwd per project folder: the first line of its newest *.jsonl."""
    cwds = set()
    root = Path(projects_root)
    if not root.is_dir():
        return cwds
    for folder in root.iterdir():
        jsonls = list(folder.glob("*.jsonl")) if folder.is_dir() else []
        if not jsonls:
            continue
        newest = max(jsonls, key=lambda p: p.stat().st_mtime)
        try:
            with newest.open(encoding="utf-8") as f:
                first = json.loads(f.readline())
        except (OSError, ValueError):
            continue
        if isinstance(first, dict) and first.get("cwd"):
            cwds.add(first["cwd"])
    return cwds


def _check_cleanup(cfg, now):
    problems, files = [], []
    user_file = Path(cfg["claude_home"]) / "settings.json"
    user_value = _cleanup_value(user_file)
    if user_value is None or user_value < MIN_CLEANUP_DAYS:
        shown = "not set (default 30)" if user_value is None else str(user_value)
        problems.append(f"user level {shown} in {user_file}")
        files.append(user_file)
    for cwd in sorted(_project_cwds(cfg["projects_root"])):
        for name in ("settings.json", "settings.local.json"):
            path = Path(cwd) / ".claude" / name
            value = _cleanup_value(path)
            if value is not None and value < MIN_CLEANUP_DAYS:
                problems.append(f"{path} sets {value}")
                files.append(path)
    fixes = "; ".join(CLEANUP_FIX.format(f) for f in dict.fromkeys(files))
    if problems:  # a warning: Claude Code then deletes old sessions by itself, but nothing here is broken
        return Check("cleanupPeriodDays", False, "; ".join(problems), fixes, warn=True)
    return Check("cleanupPeriodDays", True, f"user level {user_value}, no lower project value", fixes)


def _newest_age(files, now):
    return None if not files else now - max(f.stat().st_mtime for f in files)


def _history_older_than(projects_root, now, seconds):
    root = Path(projects_root)
    if not root.is_dir():
        return False
    try:
        return any(now - f.stat().st_mtime > seconds for f in root.rglob("*.jsonl"))
    except OSError:
        return False


def _check_archive(cfg, now):
    root = Path(cfg["data_dir"]) / "archive"
    files = list(root.rglob("*.zst")) if root.is_dir() else []
    age = _newest_age(files, now)
    if age is None:
        if _history_older_than(cfg["projects_root"], now, 7 * DAY):
            return Check("archive age", False, "Claude Code sessions older than 7 days exist and nothing is archived",
                         "mozuk archive", warn=True)
        return Check("archive age", True, "nothing archived yet", "mozuk archive")
    return Check("archive age", age <= 2 * DAY, f"newest {age / DAY:.1f} days old", "mozuk archive")


def _check_backup(cfg, now):
    if cfg.get("backup_backend", "local") == "s3":
        return Check("backup age", None, "not checked for s3", "mozuk backup")
    if not backup_in_use(cfg):
        return Check("backup age", None, "backups not set up yet (mozuk backup starts them)", "mozuk backup")
    snaps = Path(cfg.get("backup_repo", DEFAULT_BACKUP_REPO)) / "snapshots"
    files = [f for f in snaps.rglob("*") if f.is_file()] if snaps.is_dir() else []
    age = _newest_age(files, now)
    if age is None:
        return Check("backup age", False, "no snapshots found", "mozuk backup")
    return Check("backup age", age <= 8 * DAY, f"newest {age / DAY:.1f} days old", "mozuk backup")


def _check_disk(cfg, now):
    p = Path(cfg["data_dir"])
    while not p.exists() and p != p.parent:
        p = p.parent
    free = shutil.disk_usage(p).free / GB
    return Check("free disk", free >= MIN_FREE_GB, f"{free:.1f} GB free on {p}", "free disk space or move data_dir in config.toml")


def _report_due(now):
    """The newest month whose report must be on the remote: last month from the 1st at 20:40 (F36)."""
    t = datetime.fromtimestamp(now)
    month = previous_month(today=t)
    return previous_month(month) if t.day == 1 and (t.hour, t.minute) < (20, 40) else month


def _check_report(cfg, now):
    """F35, F36: read from local refs only (a push updates them)."""
    repo, fix = lab_repo(cfg), "mozuk forge report"
    if not is_lab(repo, cfg):
        return Check("monthly report", None, "no lab repo with the private remote", fix)
    due = _report_due(now)
    problems = []
    for m in sorted({f.stem for f in (repo / "reports" / "monthly").glob("*.md")} | {due}):
        rel = f"reports/monthly/{m}.md"
        there = git(repo, "cat-file", "-e", f"@{{u}}:{rel}").returncode == 0
        if (repo / rel).is_file() and not (there and git(repo, "diff", "--quiet", "@{u}", "--", rel).returncode == 0):
            problems.append(f"report not pushed: {m}")
            committed = (git(repo, "cat-file", "-e", f"HEAD:{rel}").returncode == 0
                         and git(repo, "diff", "--quiet", "HEAD", "--", rel).returncode == 0)
            fix = f'git -C "{repo}" push origin HEAD' if committed else f"mozuk forge report --month {m}"
        elif not there:
            problems.append(f"no report on the remote for {m}")
            fix = f"mozuk forge report --month {m}"
    return Check("monthly report", not problems, "; ".join(problems) or f"{due} is on the remote", fix)


def _check_feedback(cfg, now):
    """F37: bad feedback files and a lab repo that can no longer fast-forward."""
    repo, fix = lab_repo(cfg), "fix the named file in the lab repo feedback folder"
    if not repo.is_dir():
        return Check("feedback", None, "no lab repo", fix)
    entries, problems = read_feedback(repo)
    if is_lab(repo, cfg) and diverged(repo):
        problems.append(NOT_FF)
        fix = f'git -C "{repo}" status, then reconcile by hand'
    return Check("feedback", not problems, "; ".join(problems) or f"{len(entries)} months read", fix)


def _check_cloud(cfg, now):
    from mozuk import commits
    fix = "claude auth login, then mozuk history cloud --fetch"
    e = commits.last_run(cfg)
    if not e:
        return Check("cloud fetch", None, "no scheduled run logged yet", fix)
    line = commits.warning(cfg)
    return Check("cloud fetch", not line, line or f"{e['date'][:10]}: fetched {e.get('fetched', 0)}, "
                 f"expired {e.get('failed', 0)}", fix, warn=True)


def _check_markers(cfg, now):
    """Secret markers: keyed (HMAC) once a key exists; before that they carry no hash (00000000)."""
    from mozuk import markers
    if markers.current_key() is not None:
        return Check("secret markers", True, "keyed (HMAC)", "")
    return Check("secret markers", False, "no marker key yet: new markers carry no hash, old ones may be plain hashes",
                 "mozuk migrate-markers (dry run), then mozuk migrate-markers --apply", warn=True)


def _check_embeddings(cfg, now):
    """Chunks without a vector are searchable by keyword only (Ollama was down or RAM was low at index time)."""
    from mozuk import history_index
    if not history_index.index_file(cfg["data_dir"]).is_file():
        return Check("embeddings", None, "no search index yet", "mozuk install")
    conn = history_index.open_db(cfg["data_dir"])
    try:
        left = history_index.needs_embedding(conn)
        total = conn.execute("SELECT COUNT(*) FROM chunk WHERE role != 'summary' AND archive_path IS NOT 'live'").fetchone()[0]
    finally:
        conn.close()
    if left:
        return Check("embeddings", False, f"{left} of {total} chunks are keyword-only (search by meaning skips them)",
                     "start Ollama (ollama pull bge-m3), free 3.8 GB of RAM, then: mozuk history index", warn=True)
    return Check("embeddings", True, f"all {total} chunks embedded", "")


def _check_context_mode(cfg, now):
    """context-mode replaces any tool result over 4,096 B with a search stub and has no per-tool exclude (2.2.11), so
    the model never sees a long mozuk_history answer. Mozuk keeps its answer small by default ([history] compact)."""
    try:
        enabled = json.loads((Path(cfg["claude_home"]) / "settings.json").read_text("utf-8")).get("enabledPlugins", {})
    except (OSError, ValueError, AttributeError):
        enabled = {}
    if not any(k.startswith("context-mode@") and v for k, v in enabled.items()):
        return Check("context-mode", None, "not installed", "")
    if cfg.get("history", {}).get("compact", True):
        return Check("context-mode", True, "installed; mozuk_history answers are capped under its 4,096 B limit", "")
    return Check("context-mode", False, "installed, and [history] compact is off: long mozuk_history answers get replaced "
                 "by a ctx_search stub", "set compact = true under [history] in the Mozuk config, or remove the line", warn=True)


CHECKS = (_check_python, _check_zstandard, _check_hook_command, _check_restic, _check_keyring,
          _check_cleanup, _check_archive, _check_backup, _check_disk, _check_report, _check_feedback, _check_cloud,
          _check_markers, _check_context_mode, _check_embeddings)


def run_checks(cfg, *, now=None):
    """now is epoch seconds (tests fake it); defaults to time.time()."""
    now = time.time() if now is None else now
    return [check(cfg, now) for check in CHECKS]


def main(cfg):
    checks = run_checks(cfg)
    width = max(len(c.name) for c in checks)
    print(f"{'CHECK':<{width}}  STATUS  DETAIL")
    for c in checks:
        status = "SKIP" if c.ok is None else ("OK" if c.ok else ("WARN" if c.warn else "FAIL"))
        print(f"{c.name:<{width}}  {status:<6}  {c.detail}")
    fails = [c for c in checks if c.ok is False and not c.warn]
    for c in checks:
        if c.ok is False:
            print(f"FIX {c.name}: {c.fix}")
    return 1 if fails else 0
