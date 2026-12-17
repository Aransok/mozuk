"""Smoke benchmark (specs/bench-smoke.md B1 to B9). A fake `claude` on PATH stands in; the real one is never called."""
import argparse
import json
import os
import shutil
import sys
import time

import pytest

from mozuk.bench import checks, review, runner
from mozuk.hook import _pid_alive

GOOD_APP = '''
PAGE = b"<!doctype html><link rel=icon href=data:,><h1>hello</h1>"


async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/html")]})
    await send({"type": "http.response.body", "body": PAGE})
'''
BAD_APP = GOOD_APP.replace("<h1>hello</h1>", "<h1>wrong</h1><script>console.error('boom')</script>")
ACCEPT_TEST = '''
import os
import urllib.request


def test_hello():
    assert b"<h1>hello</h1>" in urllib.request.urlopen(os.environ["BASE_URL"] + "/").read()
'''
FLOW = '''
def flow(page, base_url):
    page.goto(base_url + "/")
    assert page.inner_text("h1") in ("hello", "wrong")
'''


def msg(mid, usage, content=(), model="model-x"):
    i, w, r, o = usage
    return {"type": "assistant", "message": {"id": mid, "model": model, "content": list(content), "usage": {
        "input_tokens": i, "cache_creation_input_tokens": w, "cache_read_input_tokens": r, "output_tokens": o}}}


def use(tid, command):
    return {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": command}}


def res(tid, error):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "is_error": error}]}}


DONE = {"type": "result", "subtype": "success", "is_error": False}
# hand counted: 2 messages (both repeated or split), input 11, write 22, read 33, output 44; 4 tool calls, 1 retry
STREAM = [msg("m1", (10, 20, 30, 1), [use("t1", "make")]), msg("m1", (10, 20, 30, 40), [use("t1", "make")]),
          res("t1", True), msg("m2", (1, 2, 3, 4), [use("t2", "make")], "model-y"), res("t2", False),
          msg("m2", (1, 2, 3, 4), [use("t3", "make"), use("t4", "other")], "model-y"), DONE]

FAKE = r'''
import json, os, subprocess, sys, time
from pathlib import Path
home = Path(os.environ["FAKE_CLAUDE"])
plan = json.loads((home / "plan.json").read_text())
args, stdin = sys.argv[1:], sys.stdin.read()
with open(home / "calls.jsonl", "a") as f:
    f.write(json.dumps({"args": args, "stdin": stdin, "files": sorted(os.listdir("."))}) + "\n")
if "--tools" in args and args[args.index("--tools") + 1] == "":  # the reviewer has no tools at all
    print(json.dumps({"correctness": 4, "quality": 3, "spec": 5, "why": "see src/secret_path.py"}))
    sys.exit(0)
for name, text in plan.get("files", {}).items():
    Path(name).write_text(text)
if plan.get("hang"):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    (home / "child.pid").write_text(str(child.pid))
for ev in plan["stream"]:
    print(json.dumps(ev), flush=True)
if plan.get("hang"):
    time.sleep(120)
'''


@pytest.fixture
def fake(tmp_path, monkeypatch):
    home = tmp_path / "fake"
    home.mkdir()
    (home / "fake.py").write_text(FAKE)
    if os.name == "nt":
        (home / "claude.cmd").write_text(f'@"{sys.executable}" "{home / "fake.py"}" %*\n')
    else:
        (home / "claude").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{home / "fake.py"}" "$@"\n')
        (home / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", str(home) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_CLAUDE", str(home))
    assert os.path.normcase(os.path.dirname(shutil.which("claude"))) == os.path.normcase(str(home))

    class Fake:
        def plan(self, **kw):
            (home / "plan.json").write_text(json.dumps({"stream": STREAM, **kw}))

        def calls(self):
            return [json.loads(x) for x in (home / "calls.jsonl").read_text().splitlines()]

    f = Fake()
    f.home = home
    f.plan()
    return f


@pytest.fixture
def apps(tmp_path):
    pytest.importorskip("playwright", reason="bench checks need the bench extra and Chromium")
    root = tmp_path / "apps"
    for name in runner.APPS:
        (root / name / "accept").mkdir(parents=True)
        (root / name / "SPEC.md").write_text(f"spec of {name}")
        (root / name / "accept" / "test_accept.py").write_text(ACCEPT_TEST)
        (root / name / "accept" / "flow.py").write_text(FLOW)
    return root


def smoke(tmp_path, root, **kw):
    args = dict(apps_dir=root, results_dir=tmp_path / "results", free=lambda: 8 * 1024 ** 3,
                checker=lambda *_: dict.fromkeys(checks.CHECKS, True))
    return runner.run_smoke({"data_dir": tmp_path / "data"}, **{**args, **kw})


def same_python(app_dir, venv_dir):
    return sys.executable  # no venv, no pip, no network


def test_run_order_folder_argv_and_results(tmp_path, fake, apps):
    fake.plan(files={"app.py": "x = 1\n"})
    out = smoke(tmp_path, apps)
    calls = fake.calls()
    builds = [c for c in calls if c["args"][c["args"].index("--tools") + 1] != ""]  # builders have file tools
    assert len(builds) == 6 and len(calls) == 12
    assert all(c["files"] == ["SPEC.md"] for c in builds)  # B2: never accept/
    a, b = builds[0]["args"], builds[1]["args"]
    # B3 as changed 2026-12-04 (no shell, option A): A adds only the mozuk MCP server and, by Doan's decision of
    # the same day, mission-control off; B only the bare settings
    i = a.index("--mcp-config")
    assert a[:i] + a[i + 4:] + ["--setting-sources", ""] == b and "mozuk.mcp_server" in a[i + 1]
    assert a[i + 2:i + 4] == ["--settings", runner.A_SETTINGS] and "mission-control" in a[i + 3]
    assert a[a.index("--tools") + 1] == "Edit,Write,Read,Glob,Grep" and "--strict-mcp-config" in a  # no shell
    assert len({c["stdin"] for c in builds}) == 1
    assert "--dangerously-skip-permissions" not in a
    for flag, value in (("--model", "haiku"), ("--max-turns", "80"), ("--output-format", "stream-json")):
        assert a[a.index(flag) + 1] == value
    reviewer = calls[1]["args"]
    for flag, value in (("--model", "haiku"), ("--tools", ""), ("--setting-sources", "")):
        assert reviewer[reviewer.index(flag) + 1] == value
    data = json.loads(out.with_suffix(".json").read_text())
    assert [(r["app"], r["setup"]) for r in data["runs"]] == [(x, s) for x in runner.APPS for s in "AB"]
    first = data["runs"][0]
    assert first["tokens"] == {"input": 11, "cache_write": 22, "cache_read": 33, "output": 44, "total": 110}
    assert first["models"]["model-y"] == {"input": 1, "cache_write": 2, "cache_read": 3, "output": 4}
    assert len(first["messages"]) == 2 and first["passed"] and first["status"] == "done"
    assert first["review"] == {"correctness": 4, "quality": 3, "spec": 5}
    report = out.read_text() + out.with_suffix(".json").read_text()
    assert "secret_path" not in report and "mozuk-bench-" not in report and "x = 1" not in report
    assert (next((tmp_path / "data" / "bench").glob("*/notes-A")) / "app.py").is_file()
    assert not (tmp_path / "data" / "bench" / "bench.lock").exists()
    again = smoke(tmp_path, apps, apps=["notes"], setups=["B"])  # B8: older files kept
    assert again != out and out.is_file() and again.is_file()
    assert list((tmp_path / "data" / "bench").glob("*/notes-B-2"))


def test_stream_numbers():
    s = runner.StreamStats()
    for ev in STREAM:
        s.feed(json.dumps(ev))
    s.feed("not json")
    assert s.tokens()["total"] == 110
    assert len(s.calls) == 4 and s.retries == 1  # t2 repeats the failed t1; t3 follows a success


@pytest.mark.parametrize("limits,stream,reason", [
    (dict(max_tokens=100), [msg("m1", (50, 0, 60, 0))], "tokens"),
    (dict(max_seconds=3), [msg("m1", (1, 0, 0, 0))], "time"),
])
def test_budget_kills_tree(tmp_path, fake, limits, stream, reason):
    fake.plan(stream=stream, hang=True)
    start = time.monotonic()
    run = runner.build("A", tmp_path, tmp_path / "err.log", **limits)
    assert (run["status"], run["budget"]) == ("budget", reason)
    assert time.monotonic() - start < 60
    pid = int((fake.home / "child.pid").read_text())
    for _ in range(50):
        if not _pid_alive(pid):
            break
        time.sleep(0.1)
    assert not _pid_alive(pid)


def test_turn_limit_and_error_status(tmp_path, fake):
    fake.plan(stream=[{"type": "result", "subtype": "error_max_turns", "is_error": True}])
    run = runner.build("A", tmp_path, tmp_path / "err.log")
    assert (run["status"], run["budget"]) == ("budget", "turns")
    fake.plan(stream=[])
    assert runner.build("A", tmp_path, tmp_path / "err.log")["status"] == "error"


def test_lock_refuses_second_run(tmp_path, fake, apps):
    lock = tmp_path / "data" / "bench" / "bench.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{os.getpid()} {time.time()}")
    with pytest.raises(runner.BenchError, match="another bench run"):
        smoke(tmp_path, apps)
    assert lock.exists() and not (fake.home / "calls.jsonl").exists()


def test_low_ram_gives_up(tmp_path, fake, apps):
    with pytest.raises(runner.BenchError, match="RAM free"):
        smoke(tmp_path, apps, free=lambda: 1024 ** 3, ram_timeout=0.2, ram_poll=0.05)
    assert not (fake.home / "calls.jsonl").exists()
    assert not (tmp_path / "data" / "bench" / "bench.lock").exists()
    seen = iter([0, 4 * 1024 ** 3])
    runner.wait_for_ram(lambda: next(seen), timeout=5, poll=0)
    assert runner.free_ram() > 0


def test_cli_dry_run(tmp_path, capsys):
    p = argparse.ArgumentParser()
    runner.add_bench_parser(p.add_subparsers(dest="cmd"))
    args = p.parse_args(["bench", "smoke", "--apps", "notes", "--setups", "B,A", "--dry-run"])
    assert runner.run_from_args({"data_dir": tmp_path / "data"}, args) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [x.split(":")[0] for x in lines] == ["notes-A", "notes-B"]
    assert not (tmp_path / "data").exists()
    args.apps = "nope"
    assert runner.run_from_args({"data_dir": tmp_path / "data"}, args) == 1


def app_folder(tmp_path, source):
    d = tmp_path / "built"
    d.mkdir()
    (d / "app.py").write_text(source)
    (d / "requirements.txt").write_text("uvicorn\n")
    return d


@pytest.mark.parametrize("source,expected", [
    (GOOD_APP, dict(install=True, tests=True, start=True, flow=True, console=True)),
    (BAD_APP, dict(install=True, tests=False, start=True, flow=True, console=False)),
    ("raise SystemExit(1)\n", dict(install=True, tests=False, start=False, flow=False, console=False)),
])
def test_checks_good_and_bad_apps(tmp_path, apps, source, expected):
    got = checks.run_checks(app_folder(tmp_path, source), apps / "notes" / "accept", make_env=same_python)
    assert got == expected


def test_failing_flow(tmp_path, apps):
    (apps / "notes" / "accept" / "flow.py").write_text("def flow(page, base_url):\n    raise AssertionError('no')\n")
    got = checks.run_checks(app_folder(tmp_path, GOOD_APP), apps / "notes" / "accept", make_env=same_python)
    assert got["tests"] and not got["flow"] and got["console"]


def test_real_venv_install(tmp_path):
    d = tmp_path / "built"
    d.mkdir()
    (d / "requirements.txt").write_text("# nothing to download\n")
    assert os.path.isfile(checks.make_env(d, tmp_path / "venv"))
    (d / "requirements.txt").unlink()
    assert not any(checks.run_checks(d, tmp_path).values())


@pytest.mark.parametrize("replies,scored,retries", [
    (['{"correctness": 5, "quality": 4, "spec": 3, "why": "ok"}'], True, 0),
    (["nonsense", '```json\n{"correctness": 5, "quality": 4, "spec": 3, "why": "ok"}\n```'], True, 1),
    (['{"correctness": 6, "quality": 4, "spec": 3, "why": "x"}', '{"correctness": true}'], False, 1),
    ([RuntimeError("down"), RuntimeError("down")], False, 1),
])
def test_review_parse_and_retry(tmp_path, replies, scored, retries):
    left = list(replies)

    def reply(prompt):
        r = left.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    scores, n = review.review(app_folder(tmp_path, "x = 1\n"), {"install": True}, reply)
    assert bool(scores) == scored and n == retries and not left


def test_packet_is_cut(tmp_path):
    d = app_folder(tmp_path, "# filler\n" * 20000)
    (d / "SPEC.md").write_text("the spec")
    text = review.packet(d, {"install": False})
    assert len(text.encode()) <= 40 * 1024
    assert "the spec" in text and "install: fail" in text and "requirements.txt" in text


def test_render_from_records():
    def rec(setup, passed, total, seconds, score):
        return {"app": "notes", "setup": setup, "passed": passed, "status": "done", "budget": None, "seconds": seconds,
                "checks_passed": 5 if passed else 2, "tool_calls": 3, "tool_retries": 0, "review_retries": 0,
                "tokens": dict(input=1, cache_write=2, cache_read=3, output=4, total=total), "models": {},
                "review": score and dict(correctness=score, quality=score, spec=score)}

    records = [rec("A", True, 100, 10, 4), rec("A", False, 300, 30, 2), rec("B", False, 50, 5, None)]
    s = runner.summary(records)
    assert s["A"] == dict(runs=2, passed=1, mean_score=3, median_tokens=200, median_seconds=20)
    assert s["B"]["mean_score"] is None
    text = runner.render("2026-01-02", records, 6)
    assert "# Smoke benchmark 2026-01-02" in text and "3 of 6" in text and "unscored" in text


def test_end_to_end_with_real_checks(tmp_path, fake, apps):
    fake.plan(files={"app.py": GOOD_APP, "requirements.txt": "uvicorn\n"})
    out = smoke(tmp_path, apps, apps=["notes"], setups=["A"],
                checker=lambda d, a: checks.run_checks(d, a, make_env=same_python))
    run = json.loads(out.with_suffix(".json").read_text())["runs"][0]
    assert run["passed"] and run["checks_passed"] == 5


def test_final_usage_denials_outside_paths_and_stream_log(tmp_path, fake):
    work = tmp_path / "work"
    work.mkdir()
    calls = [{"type": "tool_use", "id": f"t{i}", "name": n, "input": inp} for i, (n, inp) in enumerate([
        ("Write", {"file_path": str(work / "app.py")}), ("Read", {"file_path": str(tmp_path / "accept.py")}),
        ("Glob", {"pattern": "**/*.py"}), ("Grep", {"pattern": "..", "path": ".."})])]
    done = {**DONE, "permission_denials": [{}], "modelUsage": {"model-x": {
        "inputTokens": 1, "cacheCreationInputTokens": 2, "cacheReadInputTokens": 3, "outputTokens": 900}}}
    fake.plan(stream=[msg("m1", (1, 2, 3, 4), calls), done])
    run = runner.build("B", work, tmp_path / "x.stderr.log")
    assert run["tokens"] == {"input": 1, "cache_write": 2, "cache_read": 3, "output": 900, "total": 906}
    assert (run["denied"], run["outside"]) == (1, 2)
    assert len((tmp_path / "x.stream.jsonl").read_text("utf-8").splitlines()) == 2


def test_repeat_runs_whole_rounds_and_reports_spread(tmp_path, fake, apps, capsys):
    runner.run_smoke({"data_dir": tmp_path / "d"}, apps=["notes"], dry_run=True, repeat=3, apps_dir=apps)
    assert [x.split(":")[0] for x in capsys.readouterr().out.splitlines()] == ["notes-A", "notes-B"] * 3
    out = smoke(tmp_path, apps, apps=["notes"], repeat=2)
    runs = json.loads(out.with_suffix(".json").read_text())["runs"]
    assert [r["setup"] for r in runs] == ["A", "B", "A", "B"]
    rec = {"app": "notes", "setup": "A", "passed": True, "review": dict.fromkeys(runner.SCORES, 4), "seconds": 10,
           "tokens": {"total": 100, "output": 10}, "reported_usage": {"m": {"costUSD": 1.0827}}}
    other = {**rec, "review": dict.fromkeys(runner.SCORES, 2), "seconds": 30, "tokens": {"total": 300, "output": 30},
             "passed": False}
    row = runner.spread([rec, other])[0]
    assert row[:4] == ["all", "A", 2, 1] and row[4] == "3.00 sd 1.41 (2.00-4.00)"
    assert row[5] == "200 sd 141 (100-300)" and row[8] == "1.0000 sd 0.0000 (1.0000-1.0000)"



LIMIT = {"type": "result", "subtype": "success", "is_error": True,
         "result": "You've hit your 5-hour limit \u00b7 resets 12:40pm (Europe/Sofia)"}


def test_plan_limit_stops_the_run_and_is_recorded(tmp_path, fake, apps, capsys):
    fake.plan(stream=[LIMIT])
    out = smoke(tmp_path, apps, repeat=3)
    runs = json.loads(out.with_suffix(".json").read_text())["runs"]
    assert [r["status"] for r in runs] == ["limit"] and runs[0]["passed"] is False
    assert len([c for c in fake.calls() if c["args"][c["args"].index("--tools") + 1] != ""]) == 1
    assert "stopped: plan limit hit, 17 of 18 runs not run" in capsys.readouterr().out
    assert "Stopped early: plan limit hit" in out.read_text("utf-8")


def test_spread_leaves_out_error_and_limit_runs():
    rec = {"app": "notes", "setup": "A", "passed": True, "status": "done", "review": dict.fromkeys(runner.SCORES, 4),
           "seconds": 10, "tokens": {"total": 100, "output": 10}, "reported_usage": {"m": {"costUSD": 1.0827}}}
    lost = [{**rec, "status": s, "passed": False, "review": None, "seconds": 2, "tokens": {"total": 0, "output": 0},
             "reported_usage": None} for s in ("error", "limit")]
    row = runner.spread([rec, *lost])[0]
    assert row[2:4] == [1, 1] and row[5] == "100 (100-100)" and row[7] == "10.0 (10.0-10.0)"
