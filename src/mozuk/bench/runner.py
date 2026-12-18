# SPDX-License-Identifier: AGPL-3.0-or-later
"""`mozuk bench smoke`: one build at a time, then checks, review and the result file."""
import json
import os
import queue
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date
from pathlib import Path

from ..hook import _take_lock
from ..ram import MIN_FREE_BYTES, free_ram
from .checks import CHECKS, group_kwargs, kill_tree, run_checks
from ..forge.usage import USD_PER_EUR
from .review import SCORES, haiku_runner, review

APPS = ("notes", "expenses", "shortener")
SETUPS = ("A", "B")
APPS_DIR = Path(__file__).resolve().parent / "apps"
RESULTS_DIR = Path(__file__).resolve().parents[3] / "eval" / "results"
MAX_TOKENS = 2_500_000
LIMIT_TEXT = re.compile(r"hit your .{0,20}limit|usage limit|rate.?limit", re.I)
LOST = ("error", "limit")  # runs that never built
MAX_SECONDS = 20 * 60
PROMPT = ("Read SPEC.md in the current folder and build the app it describes, in this folder. It must run with "
          "`uvicorn app:app --port <port>` after installing requirements.txt. There is no shell: you can read and "
          "write files only, so you cannot run the app or its tests. Do not ask questions; finish the whole "
          "build.\n")
# No-shell builds (Doan 2026-12-04, option A until a container setup exists): only file tools exist, edits are
# accepted, anything else that would prompt is denied. MCP: A gets only the mozuk server, B none (strict config).
# shortcut: Read and Glob are not confined to the build folder (only --restricted does that, and it drops the user
# settings that setup A measures); reading is not destructive. Upgrade: container runs (option C).
FILE_TOOLS = "Edit,Write,Read,Glob,Grep"
BUILD_CMD = ("claude", "-p", "--model", "haiku", "--no-session-persistence", "--output-format", "stream-json",
             "--verbose", "--max-turns", "80", "--permission-mode", "acceptEdits", "--tools", FILE_TOOLS,
             "--allowedTools", FILE_TOOLS, "--permission-prompts", "none", "--strict-mcp-config")
MOZUK_MCP = '{"mcpServers": {"mozuk": {"command": "%s", "args": ["-m", "mozuk.mcp_server"]}}}'
USAGE_KEYS = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
              "cache_read": "cache_read_input_tokens", "output": "output_tokens"}


FINAL_KEYS = {"input": "inputTokens", "cache_write": "cacheCreationInputTokens", "cache_read": "cacheReadInputTokens",
              "output": "outputTokens"}


# Doan 2026-12-04: the mission-control mod routes models by prompt text and overrode --model haiku in the pilot
A_SETTINGS = '{"enabledPlugins": {"mission-control@claude-playbook": false}}'
A_NOTE = "A runs with the mission-control plugin off (it switches models by prompt text)."


class BenchError(Exception):
    pass


def build_command(setup):
    if setup == "B":
        return [*BUILD_CMD, "--setting-sources", ""]
    return [*BUILD_CMD, "--mcp-config", MOZUK_MCP % sys.executable.replace("\\", "/"), "--settings", A_SETTINGS]


class StreamStats:
    """Counts from stream-json lines. Usage is kept per message id (one message spans several events)."""

    def __init__(self):
        self.messages = {}
        self.calls = {}  # tool_use id -> (name, input)
        self.failed = set()  # calls whose latest result was an error
        self.retries = 0
        self.result = None

    def feed(self, line):
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if not isinstance(ev, dict):
            return
        if ev.get("type") == "result":
            self.result = ev
            return
        msg = ev.get("message")
        if not isinstance(msg, dict):
            return
        if ev.get("type") == "assistant" and msg.get("id") and msg.get("usage"):
            m = self.messages.setdefault(msg["id"], {"model": msg.get("model"), **dict.fromkeys(USAGE_KEYS, 0)})
            for key, field in USAGE_KEYS.items():
                m[key] = max(m[key], msg["usage"].get(field) or 0)
        content = msg.get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use" and block.get("id") not in self.calls:
                call = (block.get("name"), json.dumps(block.get("input"), sort_keys=True))
                self.calls[block.get("id")] = call
                self.retries += call in self.failed
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in self.calls:
                call = self.calls[block["tool_use_id"]]
                (self.failed.add if block.get("is_error") else self.failed.discard)(call)

    def tokens(self):
        t = {key: sum(m[key] for m in self.messages.values()) for key in USAGE_KEYS}
        return {**t, "total": sum(t.values())}

    def outside(self, workdir):
        """File tool calls that named a path outside workdir (denied ones included)."""
        root, out = os.path.normcase(os.path.realpath(workdir)), []
        for name, raw in self.calls.values():
            inp = json.loads(raw) or {}
            for key in ("file_path", "path", "pattern") if name == "Glob" else ("file_path", "path"):
                value = inp.get(key)
                if not isinstance(value, str) or (key == "pattern" and not (os.path.isabs(value) or ".." in value)):
                    continue
                full = os.path.normcase(os.path.realpath(os.path.join(root, value)))
                if full != root and not full.startswith(root + os.sep):
                    out.append(f"{name} {value}")
        return out

    def per_model(self):
        out = {}
        for m in self.messages.values():
            row = out.setdefault(m["model"] or "unknown", dict.fromkeys(USAGE_KEYS, 0))
            for key in USAGE_KEYS:
                row[key] += m[key]
        return out


def build(setup, workdir, stderr_path, max_tokens=MAX_TOKENS, max_seconds=MAX_SECONDS):
    """Run one headless build in workdir under the budget. Returns the numbers of the run."""
    cmd = build_command(setup)
    cmd[0] = shutil.which(cmd[0]) or cmd[0]
    stats, lines, budget = StreamStats(), queue.Queue(), None
    start = time.monotonic()
    stream_path = Path(str(stderr_path).removesuffix(".stderr.log") + ".stream.jsonl")
    with open(stderr_path, "wb") as err, open(stream_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(cmd, cwd=workdir, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                encoding="utf-8", errors="replace", **group_kwargs())

        def pump():
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)

        try:
            threading.Thread(target=pump, daemon=True).start()
            try:
                proc.stdin.write(PROMPT)
                proc.stdin.close()
            except OSError:
                pass  # it exited before reading; the status below records that
            quiet_after_exit = 0
            while True:
                if time.monotonic() - start >= max_seconds:
                    budget = "time"
                    break
                try:
                    line = lines.get(timeout=0.2)
                except queue.Empty:
                    # a leftover child can hold stdout open after claude itself has exited
                    quiet_after_exit += proc.poll() is not None
                    if quiet_after_exit > 10:
                        break
                    continue
                if line is None:
                    break
                log.write(line)
                stats.feed(line)
                if stats.tokens()["total"] >= max_tokens:
                    budget = "tokens"
                    break
            if not budget:
                try:
                    proc.wait(timeout=max(0, max_seconds - (time.monotonic() - start)))
                except subprocess.TimeoutExpired:
                    budget = "time"
        finally:
            kill_tree(proc)
    result = stats.result or {}
    if result.get("subtype") == "error_max_turns":
        budget = budget or "turns"
    failed = proc.returncode != 0 or not stats.result or result.get("is_error")
    # the plan's usage limit: claude answers with a synthetic message and no build happens
    limited = bool(result.get("is_error")) and bool(LIMIT_TEXT.search(str(result.get("result") or "")))
    outside = stats.outside(workdir)
    for call in outside:  # paths stay on the console and in the stream log, never in the result file
        print(f"outside the build folder: {call}", flush=True)
    tokens, models = stats.tokens(), stats.per_model()
    if result.get("modelUsage"):  # claude's final totals: per-message output counts in the stream are partial
        models = {m: {k: u.get(f) or 0 for k, f in FINAL_KEYS.items()} for m, u in result["modelUsage"].items()}
        tokens = {k: sum(m[k] for m in models.values()) for k in FINAL_KEYS}
        tokens["total"] = sum(tokens.values())
    return {"status": "budget" if budget else "limit" if limited else "error" if failed else "done", "budget": budget,
            "seconds": round(time.monotonic() - start, 1), "tokens": tokens, "models": models,
            "denied": len(result.get("permission_denials") or []), "outside": len(outside),
            "tool_calls": len(stats.calls), "tool_retries": stats.retries,
            # claude's own end-of-run totals (absent after a kill), to cross-check the per-message sums when pricing
            "reported_usage": result.get("modelUsage"), "messages": list(stats.messages.values())}


def wait_for_ram(free=free_ram, timeout=600, poll=30):
    end = time.monotonic() + timeout
    while (have := free()) < MIN_FREE_BYTES:
        if time.monotonic() >= end:
            raise BenchError(f"gave up after {timeout / 60:g} minutes: {have / 1024 ** 3:.1f} GB RAM free, "
                             f"{MIN_FREE_BYTES / 1024 ** 3:g} GB needed. Close programs and run again.")
        time.sleep(poll)


def _unused(base, suffixes=("",)):
    """base, or base-2, base-3 ... so that older runs are never overwritten."""
    path, n = base, 1
    while any(path.with_name(path.name + s).exists() for s in suffixes):
        n += 1
        path = base.with_name(f"{base.name}-{n}")
    return path


def _skip_envs(folder, names):
    return [n for n in names if n in ("__pycache__", "node_modules", ".pytest_cache")
            or os.path.isfile(os.path.join(folder, n, "pyvenv.cfg"))]


def summary(records):
    out = {}
    for setup in SETUPS:
        rows = [r for r in records if r["setup"] == setup]
        if rows:
            scores = [sum(r["review"][k] for k in SCORES) / len(SCORES) for r in rows if r["review"]]
            out[setup] = {"runs": len(rows), "passed": sum(r["passed"] for r in rows),
                          "mean_score": round(statistics.mean(scores), 2) if scores else None,
                          "median_tokens": statistics.median(r["tokens"]["total"] for r in rows),
                          "median_seconds": statistics.median(r["seconds"] for r in rows)}
    return out


def spread(records):
    """Rows for the repeat table: per setup over all apps, then per app and setup. Mean, sample deviation, range.
    Runs that never built (status error or limit) are left out: their zeros would drag every mean down."""
    records = [r for r in records if r.get("status") not in LOST]
    def stat(values, digits):
        if not values:
            return "-"
        sd = f" sd {statistics.stdev(values):.{digits}f}" if len(values) > 1 else ""
        return f"{statistics.mean(values):.{digits}f}{sd} ({min(values):.{digits}f}-{max(values):.{digits}f})"

    def row(app, setup, rows):
        scores = [sum(r["review"][k] for k in SCORES) / len(SCORES) for r in rows if r["review"]]
        eur = [sum(u.get("costUSD") or 0 for u in r["reported_usage"].values()) / USD_PER_EUR
               for r in rows if r.get("reported_usage")]
        return [app, setup, len(rows), sum(r["passed"] for r in rows), stat(scores, 2),
                stat([r["tokens"]["total"] for r in rows], 0), stat([r["tokens"]["output"] for r in rows], 0),
                stat([r["seconds"] for r in rows], 1), stat(eur, 4)]

    apps = ["all", *dict.fromkeys(r["app"] for r in records)]
    out = []
    for app in apps:
        for setup in SETUPS:
            rows = [r for r in records if r["setup"] == setup and app in ("all", r["app"])]
            if rows:
                out.append(row(app, setup, rows))
    return out


def render(day, records, planned):
    """Markdown report: numbers and statuses only."""
    def table(head, rows):
        return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head),
                *("| " + " | ".join(str(c) for c in row) + " |" for row in rows)]

    runs = [[r["app"], r["setup"], "pass" if r["passed"] else "fail",
             r["status"] + (f" ({r['budget']})" if r["budget"] else ""), f"{r['checks_passed']}/{len(CHECKS)}",
             *([r["review"][k] for k in SCORES] if r["review"] else ["unscored"] * 3),
             r["tokens"]["input"], r["tokens"]["cache_write"], r["tokens"]["cache_read"], r["tokens"]["output"],
             r["tokens"]["total"], r["tool_calls"], r["seconds"], r["tool_retries"], r["review_retries"]]
            for r in records]
    models = [[r["app"], r["setup"], model, t["input"], t["cache_write"], t["cache_read"], t["output"]]
              for r in records for model, t in r["models"].items()]
    ab = [[s, v["runs"], v["passed"], "unscored" if v["mean_score"] is None else v["mean_score"],
           v["median_tokens"], v["median_seconds"]] for s, v in summary(records).items()]
    return "\n".join([
        f"# Smoke benchmark {day}", "", f"Runs recorded: {len(records)} of {planned}. A = normal setup, B = bare. {A_NOTE}", "",
        "## Runs", "",
        *table(["App", "Setup", "Result", "Build", "Checks", "Correct", "Quality", "Spec", "Input", "Cache write",
                "Cache read", "Output", "Total", "Tool calls", "Seconds", "Tool retries", "Review retries"], runs), "",
        "## A vs B", "", *table(["Setup", "Runs", "Passed", "Mean score", "Median tokens", "Median seconds"], ab), "",
        "## Spread over repeats", "",
        "Runs with status error or limit are left out. Mean, sample standard deviation and range. Review score: mean of the three rubric items. EUR: estimate "
        "from the build's own reported cost at API prices, review calls not included.", "",
        *table(["App", "Setup", "Runs", "Passed", "Review score", "Total tokens", "Output tokens", "Seconds",
                "EUR (estimate)"], spread(records)), "",
        "## Safety", "",
        *table(["App", "Setup", "Denied tool calls", "File calls outside the build folder"],
               [[r["app"], r["setup"], r.get("denied", "-"), r.get("outside", "-")] for r in records]), "",
        "## Tokens per model", "",
        *table(["App", "Setup", "Model", "Input", "Cache write", "Cache read", "Output"], models), ""])


def write_results(stem, day, records, planned, stopped=None):
    md = render(day, records, planned)
    if stopped:
        head, _, rest = md.partition("\n\n")
        md = f"{head}\n\nStopped early: {stopped}.\n\n{rest}"
    stem.with_name(stem.name + ".md").write_text(md, "utf-8")
    stem.with_name(stem.name + ".json").write_text(json.dumps(
        {"date": day, "planned": planned, "stopped": stopped, "summary": summary(records), "runs": records},
        indent=1) + "\n", "utf-8")


def preflight(plan, apps_dir):
    """Fail before any tokens are spent."""
    if not shutil.which("claude"):
        raise BenchError("claude is not on PATH")
    for app in sorted({a for a, _ in plan}):
        for rel in ("SPEC.md", "accept/test_accept.py", "accept/flow.py"):
            if not (Path(apps_dir) / app / rel).is_file():
                raise BenchError(f"missing apps/{app}/{rel}")
    try:
        import pytest  # noqa: F401
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
    except Exception as e:
        raise BenchError(f"the checks need pytest and Playwright with Chromium in this Python: {str(e)[:200]}") from e


def run_smoke(cfg, apps=APPS, setups=SETUPS, dry_run=False, apps_dir=APPS_DIR, results_dir=RESULTS_DIR,
              checker=run_checks, reviewer=haiku_runner, free=free_ram, ram_timeout=600, ram_poll=30, repeat=1):
    """Run the benchmark; returns the result file path (None for a dry run)."""
    for given, known in ((apps, APPS), (setups, SETUPS)):
        if not given or set(given) - set(known):
            raise BenchError(f"expected some of {', '.join(known)}, got: {', '.join(given) or 'nothing'}")
    if repeat < 1:
        raise BenchError("--repeat must be 1 or more")
    # whole rounds one after another, so slow drift (load, service) hits both setups alike
    plan = [(a, s) for _ in range(repeat) for a in APPS if a in apps for s in SETUPS if s in setups]
    if dry_run:
        for app, setup in plan:
            print(f"{app}-{setup}: {subprocess.list2cmdline(build_command(setup))}")
        return None
    preflight(plan, apps_dir)
    data = Path(cfg["data_dir"]) / "bench"
    lock = data / "bench.lock"
    if not _take_lock(lock):
        raise BenchError("another bench run is alive (lock file); not starting")
    try:
        day = date.today().isoformat()
        (data / day).mkdir(parents=True, exist_ok=True)
        Path(results_dir).mkdir(parents=True, exist_ok=True)
        stem = _unused(Path(results_dir) / f"{day}-smoke", (".md", ".json"))
        records = []
        for app, setup in plan:
            wait_for_ram(free, ram_timeout, ram_poll)
            lock.write_text(f"{os.getpid()} {time.time()}")  # the lock goes stale by age and a full run is long
            print(f"{app}-{setup}: building", flush=True)
            dest = _unused(data / day / f"{app}-{setup}")
            # long path: under a Windows short name (USERNA~2) claude denies every write as outside the folder
            work = Path(os.path.realpath(tempfile.mkdtemp(prefix="mozuk-bench-")))
            shutil.copyfile(Path(apps_dir) / app / "SPEC.md", work / "SPEC.md")
            run = build(setup, work, dest.with_name(dest.name + ".stderr.log"))
            shutil.copytree(work, dest, symlinks=True, ignore=_skip_envs)
            shutil.rmtree(work, ignore_errors=True)
            print(f"{app}-{setup}: checking", flush=True)
            checks = checker(dest, Path(apps_dir) / app / "accept")
            scores, review_retries = review(dest, checks, reviewer)
            if scores:  # the free-text reason stays with the build, not in the result file
                dest.with_name(dest.name + ".review.txt").write_text(scores.pop("why") + "\n", "utf-8")
            passed = run["status"] == "done" and all(checks.values())
            records.append({"app": app, "setup": setup, "passed": passed, **run, "checks": checks,
                            "checks_passed": sum(checks.values()), "review": scores, "review_retries": review_retries})
            write_results(stem, day, records, len(plan))  # after every run: numbers already paid for are never lost
            print(f"{app}-{setup}: {'pass' if passed else 'fail'}", flush=True)
            if run["status"] == "limit":
                left = len(plan) - len(records)
                write_results(stem, day, records, len(plan), stopped=f"plan limit hit, {left} of {len(plan)} runs not run")
                print(f"stopped: plan limit hit, {left} of {len(plan)} runs not run", flush=True)
                break
        return stem.with_name(stem.name + ".md")
    finally:
        lock.unlink(missing_ok=True)


def add_bench_parser(subparsers):
    """Adds `bench smoke`, `bench models`, `bench chart` and `bench rank` to the mozuk argument parser."""
    bench = subparsers.add_parser("bench", help="benchmarks").add_subparsers(dest="bench_cmd", required=True)
    smoke = bench.add_parser("smoke", help="Haiku builds the smoke apps with the normal setup (A) and bare (B)")
    smoke.add_argument("--apps", default=",".join(APPS), help="comma-separated, default: %(default)s")
    smoke.add_argument("--setups", default=",".join(SETUPS), help="comma-separated, default: %(default)s")
    smoke.add_argument("--repeat", type=int, default=1, help="runs per app and setup, default: %(default)s")
    smoke.add_argument("--dry-run", action="store_true", help="print the planned runs and commands, run nothing")
    from mozuk.bench import matrix
    matrix.add_parsers(bench)


def run_from_args(cfg, args):
    if getattr(args, "bench_cmd", "smoke") in ("models", "chart", "rank"):
        from mozuk.bench import matrix
        return matrix.run_cli(cfg, args)
    def split(text):
        return [x.strip() for x in text.split(",") if x.strip()]

    try:
        out = run_smoke(cfg, split(args.apps), split(args.setups), dry_run=args.dry_run, repeat=args.repeat)
    except BenchError as e:
        print(f"bench: {e}")
        return 1
    if out:
        print(f"result: {out}")
    return 0
