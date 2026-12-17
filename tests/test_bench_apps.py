"""S1 of specs/bench-smoke.md: the hidden acceptance tests and flows pass on a correct
reference app and fail on a broken copy of it."""
import importlib.util
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="bench reference apps need the 'bench' extra (fastapi)")
pytest.importorskip("uvicorn", reason="bench reference apps need the 'bench' extra (uvicorn)")

APPS = Path(__file__).resolve().parents[1] / "src" / "mozuk" / "bench" / "apps"
REFERENCE = Path(__file__).parent / "bench_reference"
NAMES = ["notes", "expenses", "shortener"]
# one behaviour disabled per app: (text in app.py, replacement, acceptance test that must fail)
BROKEN = {
    "notes": ('sql("DELETE FROM notes WHERE id = ?", (note_id,))', "pass", "test_delete"),
    "expenses": ('.replace(",", " ")', '.replace(",", ".")', "test_display_format"),
    "shortener": ("clicks = clicks + 1", "clicks = clicks", "test_redirect_302_and_clicks"),
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def serve(name, tmp_path, broken=False):
    app_dir = tmp_path / name
    shutil.copytree(REFERENCE / name, app_dir)
    if broken:
        old, new, _ = BROKEN[name]
        src = (app_dir / "app.py").read_text()
        assert old in src
        (app_dir / "app.py").write_text(src.replace(old, new))
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--port", str(port)],
                            cwd=app_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 20
        while True:
            try:
                with urllib.request.urlopen(base + "/", timeout=2) as r:
                    assert r.status == 200
                break
            except OSError:
                assert proc.poll() is None and time.time() < deadline, "app did not start"
                time.sleep(0.2)
        yield base
    finally:
        proc.terminate()
        proc.wait(10)


def run_accept(name, base):
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         str(APPS / name / "accept" / "test_accept.py")],
        env={**os.environ, "BASE_URL": base}, capture_output=True, text=True, timeout=180)


def test_layout():
    for name in NAMES:
        spec = APPS / name / "SPEC.md"
        assert spec.read_text(encoding="ascii")
        assert sorted(p.name for p in (APPS / name / "accept").glob("*.py")) == ["flow.py", "test_accept.py"]
        for p in (APPS / name / "accept").glob("*.py"):
            p.read_text(encoding="ascii")


@pytest.mark.parametrize("name", NAMES)
def test_accept_passes_on_reference(name, tmp_path):
    with serve(name, tmp_path) as base:
        r = run_accept(name, base)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("name", NAMES)
def test_accept_fails_on_broken(name, tmp_path):
    with serve(name, tmp_path, broken=True) as base:
        r = run_accept(name, base)
    assert r.returncode == 1, r.stdout + r.stderr
    assert re.search(rf"FAILED \S+::{BROKEN[name][2]}\b", r.stdout), r.stdout


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except sync_api.Error as e:
            pytest.skip(f"chromium not installed for playwright (playwright install chromium): {e}")
        yield b
        b.close()


def run_flow(name, browser, base):
    spec = importlib.util.spec_from_file_location(f"flow_{name}", APPS / name / "accept" / "flow.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    page = browser.new_page()
    errors = []
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(10_000)
    try:
        mod.flow(page, base)
    finally:
        page.close()
    return errors


@pytest.mark.parametrize("name", NAMES)
def test_flow_passes_on_reference(name, tmp_path, browser):
    with serve(name, tmp_path) as base:
        assert run_flow(name, browser, base) == []


@pytest.mark.parametrize("name", NAMES)
def test_flow_fails_on_broken(name, tmp_path, browser):
    with serve(name, tmp_path, broken=True) as base:
        with pytest.raises(AssertionError):
            run_flow(name, browser, base)
