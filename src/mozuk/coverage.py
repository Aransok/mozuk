# SPDX-License-Identifier: AGPL-3.0-or-later
"""F4: coverage health and the session-deletion warning (specs/f4-coverage-health.md).

Reads file times and the archive index only. Prints counts and days, never session text, paths or titles (R7).
Behind [f4] enabled (default off). Never changes Claude Code settings without a yes (R6).
"""
import datetime
import difflib
import json
import os
import shutil
from pathlib import Path

from mozuk.index_db import index_path, open_index

DAY = 86400
RECENT_DAYS = 30  # "recent" for the coverage number (Doan, 14 Dec: a fixed 30 days)
NEAR_DAYS = 7
DEFAULT_CLEANUP = 30  # Claude Code's default cleanupPeriodDays
EXPORT_STALE_DAYS = 30
RAISE_TO = 3650


def config(cfg):
    return {"enabled": bool(cfg.get("f4", {}).get("enabled", False))}


def _cleanup_value(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("cleanupPeriodDays") if isinstance(data, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _first_cwd(jsonl):
    try:
        with Path(jsonl).open(encoding="utf-8") as f:
            first = json.loads(f.readline())
    except (OSError, ValueError):
        return None
    return first.get("cwd") if isinstance(first, dict) else None


def _sessions(projects_root):
    """(project folder, [(main session .jsonl path, its stat)]) for each project folder. One directory scan per folder and
    no extra stat call per file: on Windows each stat call costs tens of microseconds, which showed up as 70 ms for 300 sessions."""
    root = Path(projects_root)
    if not root.is_dir():
        return
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        try:
            with os.scandir(folder) as it:
                files = sorted(((Path(e.path), e.stat()) for e in it if e.name.endswith(".jsonl") and e.is_file()),
                               key=lambda x: x[0].name)
        except OSError:
            continue
        if files:
            yield folder, files


def effective_cleanup(cfg, cwd=None):
    """Days Claude Code keeps a session: the project value if lower than the user value, else the user value, else 30."""
    user = _cleanup_value(Path(cfg["claude_home"]) / "settings.json")
    days = user if user is not None else DEFAULT_CLEANUP
    if cwd:
        for name in ("settings.json", "settings.local.json"):
            value = _cleanup_value(Path(cwd) / ".claude" / name)
            if value is not None and value < days:
                days = value
    return days


def _done(cfg):
    """src_path -> src_bytes_done from the archive index; empty when nothing was ever archived."""
    if not index_path(cfg["data_dir"]).is_file():
        return {}
    conn = open_index(cfg["data_dir"])
    try:
        return {r["src_path"]: r["src_bytes_done"] for r in conn.execute("SELECT src_path, src_bytes_done FROM file")}
    except Exception:  # noqa: BLE001 - no file table yet: nothing archived
        return {}
    finally:
        conn.close()


def _archived(done, path, size):
    return done.get(str(path)) == size


def coverage(cfg, now):
    """R1: {recent, archived, pct} over main session files modified in the last 30 days. A file counts as archived only
    when the index holds all of its bytes."""
    done, recent, archived = _done(cfg), 0, 0
    for _, files in _sessions(cfg["projects_root"]):
        for f, st in files:
            if now - st.st_mtime > RECENT_DAYS * DAY:
                continue
            recent += 1
            archived += _archived(done, f, st.st_size)
    pct = 100 if recent == 0 else int(100 * archived / recent)
    return {"recent": recent, "archived": archived, "pct": pct}


def near_deletion(cfg, now, days=NEAR_DAYS):
    """R2: days left before Claude Code's cleanup deletes each not fully archived session, for those due within `days`.
    Sorted, soonest first. Numbers only."""
    done, left = _done(cfg), []
    for folder, files in _sessions(cfg["projects_root"]):
        keep = effective_cleanup(cfg, _first_cwd(max(files, key=lambda x: x[1].st_mtime)[0]))
        for f, st in files:
            if _archived(done, f, st.st_size):
                continue
            remaining = keep - (now - st.st_mtime) / DAY
            if remaining <= days:
                left.append(max(0.0, remaining))
    return sorted(left)


def export_age(cfg, now):
    """R3: days since the newest claude.ai import, or None when nothing was ever imported (claude.ai not in use)."""
    if not index_path(cfg["data_dir"]).is_file():
        return None
    conn = open_index(cfg["data_dir"])
    try:
        row = conn.execute("SELECT mtime, src_bytes_done FROM file WHERE src_path='claude-ai'").fetchone()
    except Exception:  # noqa: BLE001
        row = None
    finally:
        conn.close()
    if row is None or not row["src_bytes_done"] or not row["mtime"]:
        return None
    return max(0.0, (now - row["mtime"]) / DAY)


def _plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def doctor_rows(cfg, now):
    """R4: three rows, WARN at worst, never FAIL. Empty when F4 is off. Returns (name, ok, detail, fix) tuples."""
    if not config(cfg)["enabled"]:
        return []
    c = coverage(cfg, now)
    missing = c["recent"] - c["archived"]
    cov = ("coverage", missing == 0,
           f"Mozuk has {c['pct']}% of your work: {missing} of {_plural(c['recent'], 'session')} from the last "
           f"{RECENT_DAYS} days {'is' if missing == 1 else 'are'} not archived yet", "mozuk archive")
    near = near_deletion(cfg, now)
    if near:
        soon = f"{near[0]:.0f}" if near[0] >= 1 else "less than 1"
        nd = ("near deletion", False,
              f"{_plural(len(near), 'session')} not archived yet will be deleted by Claude Code within {NEAR_DAYS} days "
              f"(soonest in {soon} days)", "mozuk archive; or keep them longer: mozuk doctor --fix-cleanup")
    else:
        nd = ("near deletion", True, f"nothing due for deletion within {NEAR_DAYS} days", "")
    age = export_age(cfg, now)
    fix_exp = "download a new export (claude.ai Settings > Privacy > Export data), then: mozuk import-claude-ai <zip>"
    if age is None:
        exp = ("claude.ai export", None, "no claude.ai import yet", fix_exp)
    else:
        exp = ("claude.ai export", age <= EXPORT_STALE_DAYS, f"newest import {age:.0f} days old", fix_exp)
    return [cov, nd, exp]


def _marker(cfg, now):
    day = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m-%d")
    return Path(cfg["data_dir"]) / "f4" / f"handoff-{day}"


def handoff_line(cfg, now):
    """R5: one line for the session-start handoff when sessions are near deletion, at most once per day. None otherwise.
    The caller marks it shown with mark_shown() once it made it into the handoff."""
    if not config(cfg)["enabled"] or _marker(cfg, now).exists():
        return None
    near = near_deletion(cfg, now)
    if not near:
        return None
    return (f"warning: {_plural(len(near), 'session')} not archived yet will be deleted by Claude Code within "
            f"{NEAR_DAYS} days; run: mozuk archive")


def mark_shown(cfg, now):
    m = _marker(cfg, now)
    m.parent.mkdir(parents=True, exist_ok=True)
    for old in m.parent.glob("handoff-*"):  # keep one marker, not one per day forever
        if old != m:
            old.unlink(missing_ok=True)
    m.touch()


CLEANUP_WARNING = ("Claude Code's own session files stay unscrubbed, so a token pasted by mistake can sit there in plain "
                   "text for as long as this setting allows. Sessions Mozuk has archived are kept whatever the value "
                   "is, so a shorter value (30 to 90 days) is fine while archiving runs.")


def parse_days(answer):
    """y/yes -> RAISE_TO; n/no/blank -> None (skip); a whole number above 0 -> that many days; else ValueError."""
    a = str(answer).strip().lower()
    if a in ("y", "yes"):
        return RAISE_TO
    if a in ("", "n", "no"):
        return None
    if a.isascii() and a.isdigit() and int(a) > 0:
        return int(a)
    raise ValueError(answer)


def _new_settings(data, days):
    return json.dumps(dict(data, cleanupPeriodDays=days), indent=2, ensure_ascii=False) + "\n"


def _diff(path, old_text, new_text):
    diff = difflib.unified_diff(old_text.splitlines(keepends=True), new_text.splitlines(keepends=True),
                                fromfile=str(path), tofile=str(path) + " (new)")
    return "".join(diff).rstrip("\n")


def fix_cleanup(cfg, ask=input, out=print, gated=True):
    """R6: show the diff that raises the user-level cleanupPeriodDays, apply it only after a yes, backup copy first.
    User level only (Doan, 14 Dec). A file that is not plain JSON (comments) or unreadable is left alone.
    gated=False: `mozuk setup` asks on its own, so [f4] enabled does not apply there."""
    if gated and not config(cfg)["enabled"]:
        out("F4 is off. Turn it on with [f4] enabled = true in the Mozuk config.")
        return 1
    path = Path(cfg["claude_home"]) / "settings.json"
    if path.exists():
        try:
            old_text = path.read_text(encoding="utf-8")
            data = json.loads(old_text)
        except (OSError, ValueError):
            out(f"left alone: {path} is not plain JSON (comments?) or not readable. "
                f'Set "cleanupPeriodDays": {RAISE_TO} there by hand.')
            return 1
        if not isinstance(data, dict):
            out(f"left alone: {path} does not hold a JSON object.")
            return 1
    else:
        old_text, data = "", {}
    current = data.get("cleanupPeriodDays")
    if isinstance(current, int) and not isinstance(current, bool) and current >= RAISE_TO:
        out(f"nothing to change: cleanupPeriodDays is {current}")
        return 0
    new_text = _new_settings(data, RAISE_TO)
    out(_diff(path, old_text, new_text))
    out(CLEANUP_WARNING)
    days = None
    for _ in range(3):
        answer = ask(f"Set cleanupPeriodDays: y = {RAISE_TO} (about 10 years), n = skip, or a number of days such as 90? "
                     "[y/N/days] ")
        try:
            days = parse_days(answer)
            break
        except ValueError:
            out(f"{str(answer).strip()!r} is not y, n or a whole number of days above 0.")
    if days is None:
        out("not changed")
        return 0
    if days < DEFAULT_CLEANUP:
        out(f"warning: {days} days is below Claude Code's own default of {DEFAULT_CLEANUP}. Sessions Mozuk has not "
            f"archived yet are deleted after {days} days.")
    if days == current:
        out(f"nothing to change: cleanupPeriodDays is {current}")
        return 0
    if days != RAISE_TO:
        new_text = _new_settings(data, days)
        out(_diff(path, old_text, new_text))
    if path.exists():
        backup = path.with_name(path.name + ".bak")
        shutil.copy2(path, backup)
        out(f"backup: {backup}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_text, encoding="utf-8")
    out(f"cleanupPeriodDays set to {days}")
    return 0
