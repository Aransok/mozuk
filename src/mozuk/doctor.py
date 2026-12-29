# SPDX-License-Identifier: AGPL-3.0-or-later
"""mozuk doctor: health checks with the exact fix command for each failure."""
import glob
import importlib
import json
import os
import shutil
import sys
import sqlite3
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


def _check_damaged(cfg, now):
    from .archive import damaged
    files = damaged(cfg["data_dir"])
    if not files:
        return Check("damaged archive", True, "none", "mozuk archive")
    try:
        log = (Path(cfg["data_dir"]) / "archive" / "archive.log").read_text(encoding="utf-8").splitlines()
    except OSError:
        log = []
    last = next((x.split()[0] for x in reversed(log) if " new=" in x), "never")
    return Check("damaged archive", False, f"{len(files)} set aside, first: {files[0].name}; last good run {last}",
                 "restore first: mozuk archive rebuilds the session while Claude Code still has its original; if not, look "
                 "for a good copy in your backup with mozuk restore --to <new empty folder>. Only when you have a complete "
                 f"copy, delete the files in {files[0].parent}")


def _check_scrub_rules(cfg, now):
    """The scrub rules change between releases; text archived earlier keeps the old rules until a rescrub."""
    root = Path(cfg["data_dir"]) / "archive"
    if not root.is_dir() or not any(root.rglob("*.zst")):
        return Check("scrub rules", True, "nothing archived yet", "mozuk archive")
    from mozuk import rescrub
    old = rescrub.stamped(cfg["data_dir"])
    if old == rescrub.rules_hash():
        return Check("scrub rules", True, f"archive scrubbed with the current rules ({old})", "mozuk archive --rescrub")
    why = ("no record of the rules the archive was scrubbed with" if old is None
           else "the scrub rules changed since the archive was last scrubbed")
    return Check("scrub rules", False, why, "mozuk archive --rescrub (dry run), then --rescrub --apply", warn=True)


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
    repo, fix = lab_repo(cfg), "mozuk forge report --push"
    if not is_lab(repo, cfg):
        return Check("monthly report", None, "no lab_remote configured (optional: mozuk forge report --push needs one)", fix)
    due = _report_due(now)
    problems = []
    for m in sorted({f.stem for f in (repo / "reports" / "monthly").glob("*.md")} | {due}):
        rel = f"reports/monthly/{m}.md"
        there = git(repo, "cat-file", "-e", f"@{{u}}:{rel}").returncode == 0
        if (repo / rel).is_file() and not (there and git(repo, "diff", "--quiet", "@{u}", "--", rel).returncode == 0):
            problems.append(f"report not pushed: {m}")
            committed = (git(repo, "cat-file", "-e", f"HEAD:{rel}").returncode == 0
                         and git(repo, "diff", "--quiet", "HEAD", "--", rel).returncode == 0)
            fix = f'git -C "{repo}" push origin HEAD' if committed else f"mozuk forge report --push --month {m}"
        elif not there:
            problems.append(f"no report on the remote for {m}")
            fix = f"mozuk forge report --push --month {m}"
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


def _check_f3(cfg, now):
    """F3 error -> fix: on or off, and how many confirmed fixes are known. Informational unless on with none."""
    from mozuk import errfix
    on = errfix.config(cfg)["enabled"]
    db = Path(cfg["data_dir"]) / "errfix" / "errfix.sqlite"
    n = 0
    if db.is_file():
        import sqlite3
        conn = sqlite3.connect(db)
        try:
            n = conn.execute("SELECT COUNT(*) FROM errfix").fetchone()[0]
        except sqlite3.Error:
            n = 0
        finally:
            conn.close()
    return Check("F3 error->fix", True, f"{'on' if on else 'off'}, {n} known fixes",
                 "mozuk errors mine; turn on with [f3] enabled = true", warn=on and n == 0)


def _check_f7(cfg, now):
    """F7 compaction handoff: on or off, and when this machine last caught a compact. Informational."""
    from mozuk import compact
    on = compact.config(cfg)["enabled"]
    d = Path(cfg["data_dir"]) / "f7"
    notes = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime) if d.is_dir() else []
    last = time.strftime("%Y-%m-%d", time.localtime(notes[-1].stat().st_mtime)) if notes else "none yet"
    return Check("F7 compact handoff", True, f"{'on' if on else 'off'}, last compact caught: {last}",
                 "turn on with [f7] enabled = true", warn=False)


def _check_secrets(cfg, now):
    """Secret pointers (0.3): counts only; sweeps expired pending entries; WARN when one waits over 10 days."""
    from mozuk import secrets
    if not secrets.config(cfg)["enabled"]:
        return Check("secret pointers", None, "off ([secrets] enabled = true turns it on)", "")
    from mozuk import markers
    if markers.current_key() is None:
        return Check("secret pointers", False, "on, but no marker key yet: nothing is captured until there is one",
                     "mozuk migrate-markers --apply", warn=True)
    try:
        gone = secrets.sweep(cfg["data_dir"])
    except Exception:  # noqa: BLE001
        gone = 0
    c = secrets.counts(cfg["data_dir"])
    old = c["oldest_days"] > secrets.WARN_DAYS
    detail = f"{c['pending']} pending, {c['kept']} kept" + (f", {gone} expired now" if gone else "") + \
        (f", oldest waits {c['oldest_days']} days (deleted at 14)" if old else "")
    return Check("secret pointers", not old, detail, "mozuk secrets review", warn=True)


def _check_capture_layout(cfg, now):
    """The capture extension's claude.ai layout check: broken means claude.ai replies are not being saved."""
    from mozuk.capture import layout
    rec = layout.read(cfg)
    if rec is None:
        return Check("capture layout", None, "no report yet (chat with the capture extension loaded)", "")
    if rec["state"] == "ok":
        return Check("capture layout", True, f"claude.ai replies are read ({rec['date']})", "")
    return Check("capture layout", False,
                 f"claude.ai changed its layout: replies are not saved (since {rec['date']})",
                 f"save a claude.ai chat page, ask Claude to fix {rec['selector']} in "
                 f"src/mozuk/capture/extension/{rec['file']}, then reload the extension in chrome://extensions",
                 warn=True)


def _check_capture_api(cfg, now):
    """The capture extension's claude.ai message-list check: a fallback means saved messages carry the capture time and
    page order, not claude.ai's own time and order (nothing is lost)."""
    from mozuk.capture import layout
    rec = layout.read_api(cfg)
    if rec is None:
        return Check("capture order", None, "no report yet (chat with the capture extension loaded)", "")
    if rec["state"] == "ok":
        return Check("capture order", True, f"claude.ai's own message order and times are used ({rec['date']})", "")
    why = {"http": "claude.ai refused the request", "timeout": "claude.ai did not answer in time",
           "shape": "claude.ai's answer looks different"}.get(rec.get("reason"), "unknown reason")
    return Check("capture order", False,
                 f"falling back to page order and capture time since {rec['date']}: {why}",
                 "messages are still saved; check you are logged in to claude.ai, or the answer format changed "
                 "(src/mozuk/capture/extension/capture.js), then reload the extension in chrome://extensions",
                 warn=True)


def _check_f5(cfg, now):
    """F5 auto-recall: SKIP when off, WARN when on without a search index, OK with the last latency run's p95."""
    from mozuk import recall
    c = recall.config(cfg)
    if not c["enabled"]:
        return Check("auto-recall", None, "off; turn on with [f5] enabled = true", "")
    if not recall.index_file(cfg["data_dir"]).is_file():
        return Check("auto-recall", False, "on, but there is no search index: nothing can be recalled", "mozuk install",
                     warn=True)
    lat = recall.last_latency(cfg["data_dir"])
    if not lat:
        return Check("auto-recall", True, f"on ({c['mode']} mode), no latency run yet (scripts/f5_latency.py)", "")
    return Check("auto-recall", True, f"on ({c['mode']} mode), p95 {lat['noop_p95']:.0f} ms no-op, "
                 f"{lat['search_p95']:.0f} ms with a search ({lat['date']})", "")


def _index_ro(data_dir):
    from mozuk.recall import index_file
    p = index_file(data_dir)
    return sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=30) if p.is_file() else None


def _check_keyword_index(cfg, now):
    """Keyword entries for rows that are gone. SQLite's own integrity checks do not see them."""
    from mozuk import history_index as hi
    name = "keyword index"
    try:
        conn = _index_ro(cfg["data_dir"])
        if conn is None:
            return Check(name, None, "no search index yet", "")
        try:
            n = hi.fts_ghosts(conn)
        finally:
            conn.close()
    except sqlite3.Error as e:
        return Check(name, False, f"cannot be read ({type(e).__name__})", "mozuk doctor --rebuild-search")
    if n:
        return Check(name, False, f"damaged: {n} leftover entries, some searches fail. Your messages are fine",
                     "mozuk doctor --rebuild-search")
    return Check(name, True, "no leftover entries", "")


def rebuild_search(cfg, ask=input):
    """`mozuk doctor --rebuild-search`: after a yes, back up the search index, make its keyword part again and check
    that the messages are the same number as before."""
    from mozuk import history_index as hi
    if not hi.index_file(cfg["data_dir"]).is_file():
        print("no search index yet: nothing to rebuild")
        return 0
    if ask("Rebuild the keyword index from your messages? A backup is made first. [y/N] ").strip().lower() != "y":
        print("nothing changed")
        return 1
    conn = hi.open_db(cfg["data_dir"])
    try:
        bak = hi.index_file(cfg["data_dir"]).with_name("index.sqlite.bak-keyword")
        out = sqlite3.connect(bak)
        try:
            conn.backup(out)
        finally:
            out.close()
        before = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
        hi.rebuild_fts(conn)
        after = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
        left = hi.fts_ghosts(conn)
    finally:
        conn.close()
    ok = after >= before and not left  # >=: a live chat may add rows meanwhile
    print(f"messages before {before}, after {after}; leftover entries {left}; backup: {bak}")
    return 0 if ok else 1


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
          _check_f3, _check_f5, _check_keyword_index, _check_f7, _check_markers, _check_context_mode, _check_embeddings)


CHECKS += (_check_secrets,)  # own line: keeps merges with other branches that edit CHECKS clean
CHECKS += (_check_capture_layout,)  # own line, same reason
CHECKS += (_check_capture_api,)  # own line, same reason
CHECKS += (_check_scrub_rules,)  # own line, same reason
CHECKS += (_check_damaged,)  # own line, same reason


def run_checks(cfg, *, now=None):
    """now is epoch seconds (tests fake it); defaults to time.time()."""
    now = time.time() if now is None else now
    checks = [check(cfg, now) for check in CHECKS]
    from mozuk import coverage  # F4 rows: present only with [f4] enabled, WARN at worst, never FAIL
    checks += [Check(name, ok, detail, fix, warn=True) for name, ok, detail, fix in coverage.doctor_rows(cfg, now)]
    raw = cfg.get("history", {}).get("note_files")
    if raw:  # opt-in note indexing: a row only when it is configured
        from mozuk.history import note_files
        names, odd = note_files(raw)
        checks.append(Check("note files", not odd, f"{len(names)} indexed: {', '.join(names)}" + (
            f"; ignored: {len(odd)} entries that are not file names or are past 20" if odd else ""),
            'note_files takes up to 20 file names, e.g. ["HANDOFF.md", "NOTES.md"]', warn=True))
    return checks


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
