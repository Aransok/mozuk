"""The suite never touches the developer's real ~/.mozuk or ~/.claude.

isolate() gives the run, and every child process, a fake home. It then watches this process and stops the whole
run at the first open, list or change under the real folders, or a python child handed the real home. Why: a test
once started a real `mozuk archive` on real data (17 and 23 Dec 2026)."""
import os
import shutil
import sys
import tempfile

_EVENTS = {"open", "sqlite3.connect", "os.listdir", "os.scandir", "os.mkdir", "os.remove", "os.rmdir",
           "os.rename", "shutil.rmtree"}


class RealHomeTouched(KeyboardInterrupt):
    """A KeyboardInterrupt, so no `except Exception` swallows it and pytest stops the whole run."""


def _norm(p):
    return os.path.normcase(os.path.abspath(os.fsdecode(p)))


def watch(real_home):
    roots = tuple(_norm(os.path.join(real_home, d)) for d in (".mozuk", ".claude"))
    home = _norm(real_home)

    def inside(p):
        if not isinstance(p, (str, bytes, os.PathLike)):
            return False
        p = _norm(p)
        return any(p == r or p.startswith(r + os.sep) for r in roots)

    def audit(event, args):
        if event in _EVENTS:
            for p in args[:2] if event == "os.rename" else args[:1]:
                if inside(p):
                    raise RealHomeTouched(f"the tests touched the real home folder: {event} {os.fsdecode(p)}")
        elif event == "subprocess.Popen" and args[3] is not None:
            env = args[3]
            child = env.get("USERPROFILE" if os.name == "nt" else "HOME")
            command = f"{args[0]} {args[1]}".lower()
            if ("python" in command or "mozuk" in command) and (not child or _norm(child) == home):
                raise RealHomeTouched(f"a test started a child with the real home: {command[:200]}")

    sys.addaudithook(audit)


def isolate():
    """Returns the fake home. Workers and nested runs reuse the one the first process made."""
    real = os.environ.setdefault("MOZUK_TEST_REAL_HOME", os.path.expanduser("~"))
    fake = os.environ.get("MOZUK_TEST_HOME")
    if not fake:
        fake = os.environ["MOZUK_TEST_HOME"] = tempfile.mkdtemp(prefix="mozuk-tests-home-")
    # Playwright looks for its browsers under HOME on Linux and macOS, so point it at the real ones.
    browsers = {"linux": ".cache/ms-playwright", "darwin": "Library/Caches/ms-playwright"}.get(sys.platform)
    if browsers:
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.join(real, *browsers.split("/")))
    os.environ["USERPROFILE"] = os.environ["HOME"] = fake
    for name in ("MOZUK_DATA", "MOZUK_PROJECTS", "MOZUK_CLAUDE_HOME", "MOZUK_BACKUP_REPO"):
        os.environ.pop(name, None)
    watch(real)
    return fake


def cleanup(fake):
    shutil.rmtree(fake, ignore_errors=True)
