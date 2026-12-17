# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cloud-session coverage: Claude Code on the web (claude.ai/code) sessions are not on this machine, so the archive
never sees them. Their commits carry a `Claude-Session: https://claude.ai/code/session_...` trailer. This module
reads those trailers from local repos, turns each commit message into a pointer chunk (source "commit") so search at
least knows the work happened and where, and lists or teleports the sessions so their transcripts can be archived.

Repos: every Claude Code session project that is a git repo, plus the git folders directly under each path in the
config's history.commit_roots. A commit seen in two clones of one repo is kept once (by hash).
"""
import datetime
import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

URL_RX = re.compile(r"https://claude\.ai/code/(session_[A-Za-z0-9]+)")
FIELD, RECORD = "\x1f", "\x1e"
TELEPORT_PROMPT = "/cost"  # a local slash command: print mode loads the session and writes it, with no model turn
TOKEN_STOP = 1_500_000  # a batch that costs more than this stops the run


def _git(repo, *args):
    r = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(repo), *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else ""


def parse_log(out):
    """git log output (fields \\x1f, records \\x1e) -> [{hash, ts, iso, session, url, message}], trailer commits only."""
    rows = []
    for rec in out.split(RECORD):
        parts = rec.strip("\n").split(FIELD)
        if len(parts) != 5:
            continue
        h, ts, iso, trailer, msg = parts
        m = URL_RX.search(trailer) or URL_RX.search(msg)
        if not m:
            continue
        body = "\n".join(ln for ln in msg.strip().splitlines() if not ln.startswith(("Claude-Session:", "Co-Authored-By:")))
        rows.append({"hash": h, "ts": int(ts), "iso": iso, "session": m.group(1), "url": m.group(0),
                     "message": body.strip()})
    return rows


def cloud_commits(repo, since=None):
    fmt = FIELD.join(["%H", "%ct", "%cI", "%(trailers:key=Claude-Session,valueonly,separator= )", "%B"]) + RECORD
    args = ["log", "--all", f"--format={fmt}"] + ([f"--since={since}"] if since else [])
    return parse_log(_git(repo, *args))


def repos(cfg):
    from mozuk.forge.parse import brain_path
    found = set()
    try:
        conn = sqlite3.connect(f"file:{brain_path(cfg['data_dir']).as_posix()}?mode=ro", uri=True)
        try:
            found |= {Path(p) for (p,) in conn.execute("SELECT DISTINCT project FROM session") if p}
        finally:
            conn.close()
    except sqlite3.Error:
        pass
    for root in cfg.get("history", {}).get("commit_roots", []):
        if Path(root).is_dir():
            found |= {p for p in Path(root).iterdir() if p.is_dir()}
    return sorted(p for p in found if (p / ".git").exists())


def all_cloud_commits(cfg, since=None):
    """[(repo name, commit)], newest first, each commit hash once."""
    seen, out = set(), []
    for repo in repos(cfg):
        for c in cloud_commits(repo, since):
            if c["hash"] not in seen:
                seen.add(c["hash"])
                out.append((repo.name, c))
    return sorted(out, key=lambda rc: -rc[1]["ts"])


def pointer_text(repo, c):
    return f"Commit {c['hash'][:7]} in {repo}, {c['iso'][:10]}, cloud session {c['url']}\n\n{c['message']}"


def commit_chunks(cfg, rx=None):
    """One pointer per commit: doc = the cloud session id, line = the first 12 hex digits of the hash (commit time
    is not unique: a session can commit twice in one second)."""
    from mozuk.history import _chunks
    for repo, c in all_cloud_commits(cfg):
        yield from _chunks("commit", c["session"], repo, c["iso"], "assistant", f"commit:{repo}", int(c["hash"][:12], 16),
                           pointer_text(repo, c), rx)


def sessions(cfg, since=None):
    """[{session, url, repo, remote, last, commits}], newest last commit first, one row per cloud session."""
    by = {}
    for repo, c in all_cloud_commits(cfg, since):
        s = by.setdefault(c["session"], {"session": c["session"], "url": c["url"], "repo": repo, "last": c["iso"],
                                         "commits": 0})
        s["commits"] += 1
    return list(by.values())


def _done_path(cfg):
    return Path(cfg["data_dir"]) / "cloud" / "teleported.json"


def done(cfg):
    p = _done_path(cfg)
    return json.loads(p.read_text("utf-8")) if p.exists() else {}


def _failed_path(cfg):
    return Path(cfg["data_dir"]) / "cloud" / "failed.json"


def failed(cfg):
    p = _failed_path(cfg)
    return json.loads(p.read_text("utf-8")) if p.exists() else []


def teleport(cfg, s, repo_dirs, runner=subprocess.run):
    """Clone the repo under the data folder (never touch a working repo), teleport the session there in print
    mode, and record which local transcript it wrote. Returns the new transcript path or None."""
    base = Path(cfg["data_dir"]) / "cloud" / "clones"
    clone = base / s["repo"]
    if not clone.exists():
        remote = _git(repo_dirs[s["repo"]], "remote", "get-url", "origin").strip()
        if not remote:
            return None
        base.mkdir(parents=True, exist_ok=True)
        runner(["git", "clone", "-q", remote, str(clone)], check=False)
    before = {p: p.stat().st_mtime for p in Path(cfg["projects_root"]).rglob("*.jsonl")}
    r = runner([shutil.which("claude") or "claude", "-p", "--model", "haiku", "--teleport", s["session"], TELEPORT_PROMPT], cwd=clone,
               capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600, check=False)
    new = [p for p in Path(cfg["projects_root"]).rglob("*.jsonl") if before.get(p) != p.stat().st_mtime]
    if r.returncode != 0 or not new:
        return None
    path = str(max(new, key=lambda p: p.stat().st_size))
    rec = done(cfg)
    rec[s["session"]] = path
    _done_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    _done_path(cfg).write_text(json.dumps(rec, indent=1), "utf-8")
    return path


def inspect(path, since_ts=""):
    """(tokens, cut) of a fetched transcript: tokens = input + output of assistant turns written after since_ts (0 when
    the fetch used no model turn); cut = the session was compacted, so older turns are only in the summary."""
    tokens, cut = 0, False
    for line in Path(path).read_text("utf-8", "replace").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("isCompactSummary") or "continued from a previous conversation" in line[:2000]:
            cut = True
        u = (d.get("message") or {}).get("usage") if d.get("type") == "assistant" else None
        if u and (d.get("timestamp") or "") >= since_ts:
            tokens += sum(u.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                                "cache_read_input_tokens", "output_tokens"))
    return tokens, cut


def run_cli(cfg, fetch=False, limit=None, since=None):
    rows = sessions(cfg, since)
    have = done(cfg)
    bad = set(failed(cfg))
    todo = [s for s in rows if s["session"] not in have and s["session"] not in bad][:limit]
    if not fetch:
        for s in rows:
            mark = "done" if s["session"] in have else "new"
            print(f"{s['last'][:16]}  {s['repo']:<20} {s['commits']:>3} commits  {mark:<4} {s['url']}")
        print(f"sessions={len(rows)} new={len([s for s in rows if s['session'] not in have])}")
        return 0
    repo_dirs = {p.name: p for p in repos(cfg)}
    ok = tokens = cut = 0
    for s in todo:
        t0 = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        path = teleport(cfg, s, repo_dirs)
        if path:
            tk, c = inspect(path, t0)
            ok, tokens, cut = ok + 1, tokens + tk, cut + c
        if not path:
            _failed_path(cfg).parent.mkdir(parents=True, exist_ok=True)
            _failed_path(cfg).write_text(json.dumps(sorted({*failed(cfg), s["session"]})), "utf-8")
        print(f"{s['session']} {'ok' if path else 'failed (no longer loads, or no repo)'}", flush=True)
        if tokens > TOKEN_STOP:
            print(f"STOP: {tokens} tokens is over {TOKEN_STOP}")
            break
    print(f"fetched={ok}/{len(todo)} tokens={tokens} cut_at_compaction={cut}; run `mozuk archive` to archive them")
    return 0 if ok == len(todo) else 1


# ---- the weekly scheduled fetch: log, login check, warning

STALE_DAYS = 9  # a weekly job that has not logged for this long is not running


def log_path(cfg):
    return Path(cfg["data_dir"]) / "logs" / "cloud-fetch.log"


def write_log(cfg, **entry):
    p = log_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    entry = {"date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), **entry}
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def last_run(cfg):
    p = log_path(cfg)
    if not p.exists():
        return None
    for line in reversed(p.read_text("utf-8").splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return None


def login_problem(runner=subprocess.run, now=None):
    """'' when the claude.ai login works for teleport, else why not."""
    try:
        r = runner([shutil.which("claude") or "claude", "auth", "status"], capture_output=True, text=True,
                   stdin=subprocess.DEVNULL, timeout=60, check=False)
        st = json.loads(r.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return f"claude auth status failed: {type(e).__name__}"
    if not st.get("loggedIn") or st.get("authMethod") != "claude.ai":
        return "not logged in to claude.ai"
    exp = st.get("loginExpiresAt")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if exp and datetime.datetime.fromisoformat(exp.replace("Z", "+00:00")) <= now:
        return "claude.ai login expired"
    return ""


def warning(cfg, now=None):
    """One line when the last scheduled run failed or the job stopped logging, else ''."""
    e = last_run(cfg)
    if not e:
        return ""
    when = e.get("date", "")[:10]
    if e.get("error"):
        return f"mozuk cloud fetch failed on {when}: log in to claude and run mozuk history cloud --fetch"
    now = now or datetime.datetime.now().astimezone()
    try:
        age = (now - datetime.datetime.fromisoformat(e["date"])).days
    except (KeyError, ValueError):
        return ""
    return f"mozuk cloud fetch has not run since {when}: check the scheduled task" if age > STALE_DAYS else ""


def scheduled(cfg, runner=subprocess.run, archive=None):
    """The weekly job: check the login, fetch the new sessions with no model turn, archive them, log one line.
    Expired sessions count as failed fetches, not as a failed run; a run fails on a login problem or an error."""
    problem = login_problem(runner)
    if problem:
        write_log(cfg, fetched=0, failed=0, error=problem)
        return 1
    try:
        rows, have, bad = sessions(cfg), done(cfg), set(failed(cfg))
        todo = [s for s in rows if s["session"] not in have and s["session"] not in bad]
        repo_dirs = {p.name: p for p in repos(cfg)}
        ok = 0
        for s in todo:
            path = teleport(cfg, s, repo_dirs, runner)
            ok += bool(path)
            if not path:
                _failed_path(cfg).parent.mkdir(parents=True, exist_ok=True)
                _failed_path(cfg).write_text(json.dumps(sorted({*failed(cfg), s["session"]})), "utf-8")
        if archive:
            archive()
        write_log(cfg, fetched=ok, failed=len(todo) - ok, error="")
        return 0
    except Exception as e:  # the log is how a silent weekly job reports
        write_log(cfg, fetched=0, failed=0, error=f"{type(e).__name__}: {e}"[:300])
        return 1
