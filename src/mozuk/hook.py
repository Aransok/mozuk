# SPDX-License-Identifier: AGPL-3.0-or-later
import os
import subprocess
import sys
import time
from pathlib import Path

from . import frame, handoff
from .config import load_config

STALE_SECONDS = 2 * 3600


def lock_path(data_dir):
    return data_dir / "archive" / "archive.lock"


def _pid_alive(pid):
    if os.name == "nt":  # os.kill(pid, 0) would terminate the process on Windows
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if h:
            ctypes.windll.kernel32.CloseHandle(h)
        return bool(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def _lock_is_live(lock):
    try:
        text = lock.read_text()
        if not text.strip():  # just created, its owner has not written into it yet
            return time.time() - lock.stat().st_mtime < 60
        pid, ts = text.split()
        return time.time() - float(ts) < STALE_SECONDS and _pid_alive(int(pid))
    except (OSError, ValueError):
        return False


def drop_lock(lock):
    """Delete the lock. Windows refuses while another process is reading it, so try again for up to a second."""
    for _ in range(50):
        try:
            lock.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.02)
    lock.unlink(missing_ok=True)


def release_lock(lock):
    """Delete the lock only if it is ours (a venv launcher makes us its parent's pid) or its owner is gone."""
    try:
        pid = int(lock.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        pid = None
    if pid in (os.getpid(), os.getppid()) or not _lock_is_live(lock):
        drop_lock(lock)


def _take_lock(lock):
    """Create the lock exclusively; False if a live one exists."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _lock_is_live(lock):
                return False
            drop_lock(lock)
            continue
        except PermissionError:  # Windows: the old lock is still being deleted
            return False
        with os.fdopen(fd, "w") as f:
            f.write(f"{os.getpid()} {time.time()}")
        return True
    return False


def _spawn(data_dir, args=("archive",)):
    cmd = [sys.executable, "-m", "mozuk", *args]
    with open(data_dir / "archive" / "hook.log", "ab") as log:
        kw = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True)
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP  # hidden console: its children never flash a window
        else:
            kw["start_new_session"] = True
        return subprocess.Popen(cmd, **kw)


def pending_drafts(data_dir):
    """[(name, kind, path)] of Forge drafts waiting in <data_dir>/forge/pending/: skill folders, rule-<name>.md
    rules, vault-<slug>.md code snippets and <name>.md agent definitions."""
    d = data_dir / "forge" / "pending"
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.iterdir()):
        if p.is_dir():
            out.append((p.name, "skill", p))
        elif p.suffix == ".md" and p.stem.startswith("vault-"):
            out.append((p.stem, "vault", p))
        elif p.suffix == ".md" and p.stem.startswith("guide-"):
            out.append((p.stem, "guide", p))
        elif p.suffix == ".md":
            rule = p.stem.startswith("rule-")
            out.append((p.stem[5:] if rule else p.stem, "rule" if rule else "agent", p))
    return out


def pending_notice(data_dir):
    names = [n for n, _, _ in pending_drafts(data_dir)]
    if not names:
        return None
    shown = ", ".join(names[:5]) + (", ..." if len(names) > 5 else "")
    return (f"mozuk: {len(names)} new skill{'s' if len(names) > 1 else ''} ready ({shown}). "
            'Say "approve forge skills" or "show forge skills".')


def session_start(stdin=None):
    """Print one line when Forge drafts wait and the repo's handoff block, and spawn a detached `mozuk archive`.
    After a compact with F7 on, one more line says so. Always returns 0."""
    try:
        cfg = load_config()
        from . import compact
        if compact.config(cfg)["enabled"]:
            after = compact.after_line(cfg, compact._read_event(stdin))
            if after:
                print(frame.past_data(after))
        from .archive import damaged
        if broken := damaged(cfg["data_dir"]):
            print(f"mozuk: {len(broken)} damaged archive file(s) set aside, run: mozuk doctor")
        line = pending_notice(cfg["data_dir"])
        if line:
            print(line)
        if cfg.get("handoff", {}).get("enabled", True):
            text = handoff.block(cfg, Path.cwd())
            if text:
                print(frame.past_data(text))
    except Exception as e:
        print(f"mozuk: hook warning: {e}", file=sys.stderr)
    try:
        data_dir = load_config()["data_dir"]
        lock = lock_path(data_dir)
        if _take_lock(lock):
            try:
                # an install that was deferred for low RAM finishes here, in the background, once the memory is free
                from . import ram
                pending = (data_dir / "install-import-pending").is_file() and ram.free_ram() >= ram.KEYWORD_FLOOR
                from .forge import guide
                weekly = not pending and guide.weekly_due(load_config()) and ram.free_ram() >= ram.KEYWORD_FLOOR
                args = ("install", "--import-only") if pending else ("forge", "weekly") if weekly else ("archive",)
                proc = _spawn(data_dir, args)
                lock.write_text(f"{proc.pid} {time.time()}")
            except Exception:
                lock.unlink(missing_ok=True)
                raise
    except Exception as e:
        print(f"mozuk: hook warning: {e}", file=sys.stderr)
    return 0
