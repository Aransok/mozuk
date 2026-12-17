# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic checks of a built app (B5). The builder's code runs here, unsandboxed, as the current user."""
import contextlib
import os
import runpy
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

CHECKS = ("install", "tests", "start", "flow", "console")
_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # localhost never goes through a proxy


def group_kwargs():
    return {} if os.name == "nt" else {"start_new_session": True}


def kill_tree(proc):
    """Kill a process started with group_kwargs() and everything under it."""
    if proc.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            import signal
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=30)


def make_env(app_dir, venv_dir):
    """Fresh venv with the app's requirements.txt; returns its python. Raises on failure."""
    py = Path(venv_dir) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    env = {**os.environ, "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    for cmd in ([sys.executable, "-m", "venv", str(venv_dir)], [str(py), "-m", "pip", "install", "-r", "requirements.txt"]):
        subprocess.run(cmd, cwd=app_dir, env=env, check=True, capture_output=True, timeout=600)
    return str(py)


def _answers(url):
    try:
        with _HTTP.open(url, timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


@contextlib.contextmanager
def serve(py, app_dir, start_timeout=20):
    """Run a copy of the app without leftover database files. Yields its base URL, or None if GET / is not 200."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        run = Path(tmp) / "app"
        shutil.copytree(app_dir, run, symlinks=True,
                        ignore=shutil.ignore_patterns("*.db", "*.sqlite", "*.sqlite3", "*.db-*", "__pycache__"))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = subprocess.Popen([py, "-m", "uvicorn", "app:app", "--port", str(port)], cwd=run, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **group_kwargs())
        try:
            url, end = f"http://127.0.0.1:{port}", time.monotonic() + start_timeout
            up = False
            while not up and proc.poll() is None and time.monotonic() < end:
                up = _answers(url + "/")
                if not up:
                    time.sleep(0.2)
            yield url if up else None
        finally:
            kill_tree(proc)


def acceptance_tests(accept_dir, base_url):
    accept_dir = Path(accept_dir).resolve()  # pytest runs from another folder
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        try:
            r = subprocess.run([sys.executable, "-m", "pytest", str(Path(accept_dir) / "test_accept.py"), "-q",
                                "-p", "no:cacheprovider", f"--rootdir={accept_dir}"], cwd=tmp, capture_output=True,
                               env={**os.environ, "BASE_URL": base_url, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=300)
        except subprocess.TimeoutExpired:
            return False
    return r.returncode == 0


def click_through(accept_dir, base_url):
    """(flow passed, no console or page errors). A browser or flow file that cannot load fails both."""
    errors = []
    try:
        from playwright.sync_api import sync_playwright
        flow = runpy.run_path(str(Path(accept_dir) / "flow.py"))["flow"]  # run_path writes no bytecode
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.on("console", lambda m: m.type == "error" and errors.append(m.text))
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(15000)
            try:
                flow(page, base_url)
                passed = True
            except Exception:  # any failure of the flow is the check result
                passed = False
            page.wait_for_timeout(500)  # late errors
            browser.close()
    except Exception:
        return False, False
    return passed, not errors


def run_checks(app_dir, accept_dir, make_env=make_env, start_timeout=20):
    """{check name: bool} for every name in CHECKS."""
    result = dict.fromkeys(CHECKS, False)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as venv:
        try:
            py = make_env(app_dir, venv)
        except (OSError, subprocess.SubprocessError):
            return result
        result["install"] = True
        with serve(py, app_dir, start_timeout) as url:
            if not url:
                return result
            result["start"] = True
            result["tests"] = acceptance_tests(accept_dir, url)
        with serve(py, app_dir, start_timeout) as url:  # fresh data for the click-through
            if url:
                result["flow"], result["console"] = click_through(accept_dir, url)
    return result
