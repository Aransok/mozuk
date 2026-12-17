# SPDX-License-Identifier: AGPL-3.0-or-later
"""Feedback months (F37, F38): strict reader, fast-forward-only pull, agree/disagree/neutral against the numbers.

Notes are for Doan's eyes only: they are printed by the CLI and never reach a prompt or a report.
"""
import os
import re
import sqlite3
import subprocess
from pathlib import Path

from mozuk.forge.parse import brain_path

DEFAULT_ROOT = Path(__file__).resolve().parents[3]
FEELINGS = {"easier": 1, "same": 0, "rougher": -1}
VALUE = {"agree": 1, "neutral": 0, "disagree": -1}
DEAD_ZONE = 0.02
FEEDBACK_WEIGHT = 5  # one month counts as this many hand labels; [forge] feedback_weight overrides
MIN_MONTHS = 3
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def lab_repo(cfg):
    return Path(cfg.get("lab_repo") or DEFAULT_ROOT)


def _parse(text):
    """(feeling, notes), or ValueError with the reason (never the file's text). The cloud check-in format:
    header lines `source: ...` and `feeling: ...`, then the answers as plain text."""
    lines = text.splitlines()
    meta, i = {}, 0
    for i, ln in enumerate(lines):
        key, sep, val = (s.strip() for s in ln.partition(":"))
        if not sep or key not in ("source", "feeling"):
            break
        if key in meta:
            raise ValueError("header allows only one source and one feeling line")
        meta[key] = val
        if len(meta) == 2:  # both read: everything after is an answer, even if it looks like a header
            i += 1
            break
    else:
        i = len(lines)
    if not meta:
        raise ValueError("missing header, need source and feeling lines first")
    if meta.get("feeling") not in FEELINGS:
        raise ValueError("bad feeling, need easier, same or rougher")
    return meta["feeling"], "\n".join(lines[i:]).strip()


def read_feedback(root):
    """({month: {"feeling", "notes"}}, [errors]). The month is the file name, YYYY-MM.md. A file with an
    error is ignored."""
    found, errors = {}, []
    for f in sorted((Path(root) / "feedback").glob("*.md")):
        if not _MONTH.match(f.stem):
            errors.append(f"{f.name}: bad file name, need YYYY-MM.md")
            continue
        try:
            feeling, notes = _parse(f.read_text(encoding="utf-8-sig"))
        except UnicodeDecodeError:
            errors.append(f"{f.name}: not UTF-8")
        except (OSError, ValueError) as e:
            errors.append(f"{f.name}: {e}")
        else:
            found[f.stem] = {"feeling": feeling, "notes": notes}
    return found, errors


_CHECK = re.compile(r"^[ \t]*(fc\d\d)[ \t]*:[ \t]*(y|n|yes|no)[ \t]*$", re.M | re.I)


def check_answers(root):
    """{month: {item id: bool}}: the `fc01: y` lines of valid feedback files whose source line says human (R15).
    Nothing else of the notes leaves this function."""
    out = {}
    for month, entry in read_feedback(root)[0].items():
        head = (Path(root) / "feedback" / f"{month}.md").read_text(encoding="utf-8-sig").splitlines()[:2]
        if not any(ln.strip().lower().startswith("source:") and "human" in ln.lower() for ln in head):
            continue
        got = {i.lower(): v.lower().startswith("y") for i, v in _CHECK.findall(entry["notes"])}
        if got:
            out[month] = got
    return out


def months(root):
    """The months with a valid file, for callers that must never see the notes."""
    return sorted(read_feedback(root)[0])


# ---- git (F37, F39): the only network call here is `git pull --ff-only` with the private lab remote

def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=120,
                          stdin=subprocess.DEVNULL, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def is_lab(repo, cfg):
    from mozuk.forge.report import DEFAULT_LAB_REMOTE, remote_ok
    return (Path(repo) / ".git").exists() and remote_ok(repo, cfg.get("lab_remote", DEFAULT_LAB_REMOTE))


def diverged(repo):
    r = git(repo, "rev-list", "--left-right", "--count", "HEAD...@{u}")
    return r.returncode == 0 and all(int(n) > 0 for n in r.stdout.split())


NOT_FF = "git pull is not a fast-forward (never merged or rebased); local files used as they are"


def sync(cfg):
    """Fast-forward the lab repo. -> None when fine or there is no lab repo, else one line saying why not."""
    repo = lab_repo(cfg)
    if not (repo / ".git").exists():
        return None
    try:
        if not is_lab(repo, cfg):
            return "pull skipped: origin is not the configured private lab remote"
        up = git(repo, "rev-parse", "--abbrev-ref", "@{u}")
        if up.returncode or not up.stdout.startswith("origin/"):
            return "pull skipped: the branch has no upstream on origin"
        r = git(repo, "pull", "--ff-only", "--no-rebase")
        if r.returncode == 0:
            return None
        if diverged(repo):
            return NOT_FF
        return "git pull failed: " + (r.stderr.strip().splitlines() or ["no output"])[-1][:200]
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"git pull failed: {type(e).__name__}"


# ---- F38

def _sign(d):
    d = round(d, 9)
    return (d > DEAD_ZONE) - (d < -DEAD_ZONE)


def measured(score_change, rate_change):
    """+1 easier, -1 rougher, 0 flat or mixed. A higher score is easier, a higher correction rate is rougher."""
    s = _sign(score_change) - _sign(rate_change)
    return (s > 0) - (s < 0)


def verdict(feeling, got):
    want = FEELINGS[feeling]
    if want == got:
        return "agree"
    return "disagree" if want * got == -1 else "neutral"


def month_data(conn, month):
    """([(signals, corrections, stored score)], corrections per request) or None without data."""
    try:
        scores = dict(conn.execute("SELECT s.session_id, s.score FROM session_score s WHERE s.session_id IN "
                                   "(SELECT session_id FROM session WHERE substr(started,1,7)=?)", (month,)))
        sess = "(SELECT session_id FROM session WHERE substr(started,1,7)=?)"
        reqs = conn.execute(f"SELECT COUNT(*) FROM request WHERE session_id IN {sess}", (month,)).fetchone()[0]
        cors = dict(conn.execute(f"SELECT session_id, COUNT(*) FROM correction WHERE session_id IN {sess} "
                                 "GROUP BY session_id", (month,)))
        sigs = {}
        for sid, kind in conn.execute(f"SELECT session_id, kind FROM outcome_signal WHERE session_id IN {sess}", (month,)):
            sigs.setdefault(sid, set()).add(kind)
    except sqlite3.OperationalError:
        return None
    if not scores or not reqs:
        return None
    return [(sigs.get(s, set()), cors.get(s, 0), v) for s, v in sorted(scores.items())], sum(cors.values()) / reqs


def constraints(data_dir, entries):
    """[(month, feeling, this month's data, previous month's data)] for months where both have data."""
    from mozuk.forge.report import previous_month
    if not entries or not brain_path(data_dir).is_file():
        return []
    conn = sqlite3.connect(brain_path(data_dir).as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        rows = [(m, e["feeling"], month_data(conn, m), month_data(conn, previous_month(m))) for m, e in entries.items()]
    finally:
        conn.close()
    return [r for r in rows if r[2] and r[3]]


def month_verdict(row, score=lambda sigs, n, stored: stored):
    _, feeling, cur, prev = row
    mean = lambda d: sum(score(*s) for s in d[0]) / len(d[0])  # noqa: E731
    return verdict(feeling, measured(mean(cur) - mean(prev), cur[1] - prev[1]))


def verdicts(data_dir, entries):
    """{month: agree|disagree|neutral}; neutral when either month has no data."""
    got = {r[0]: month_verdict(r) for r in constraints(data_dir, entries)}
    return {m: got.get(m, "neutral") for m in entries}


def status(cfg, pull=None):
    """Everything `forge status` shows. pull is the line sync() returned."""
    entries, errors = read_feedback(lab_repo(cfg))
    words = verdicts(cfg["data_dir"], entries)
    return {"pull": pull, "errors": errors,
            "months": {m: {**e, "verdict": words[m]} for m, e in entries.items()}}


def status_lines(st):
    L = [f"feedback: {st['pull']}"] if st["pull"] else []
    L += [f"feedback error (file ignored): {e}" for e in st["errors"]]
    for m, e in st["months"].items():
        L.append(f"feedback {m}: feeling={e['feeling']} numbers={e['verdict']}")
        L += [f"    {ln}" for ln in e["notes"].splitlines()]
    return L
