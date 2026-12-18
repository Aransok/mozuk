# SPDX-License-Identifier: AGPL-3.0-or-later
"""F7: Mozuk survives compaction. Off by default ([f7] enabled = true turns it on).

`mozuk hook pre-compact` (PreCompact, auto and manual):
  1. indexes this session's new transcript lines at once (keyword rows; the next Stop embeds them), so every turn
     before the compact is searchable with mozuk_history,
  2. writes a small note (data_dir/f7/<session>.json) with the time, the trigger and the last task,
  3. prints one line, which Claude Code uses as instructions for the compaction summary.
It never blocks the compact: it always exits 0 and prints nothing when F7 is off.

After the compact, `mozuk hook session-start` (SessionStart, matcher compact) prints the handoff as before, plus
one F7 line saying the session was compacted and that the earlier turns are searchable.
"""
import datetime
import json
import re
import sys
from pathlib import Path

KEEP = ("mozuk: in the summary keep the current task, branches and commits, files changed, the last test results, "
        "open questions and the next step. Earlier turns stay searchable with mozuk_history.")
MAX_LINE = 300
MAX_TASK = 160
_SID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def config(cfg):
    return {"enabled": bool(cfg.get("f7", {}).get("enabled", False))}


def note_path(data_dir, sid):
    return Path(data_dir) / "f7" / f"{sid}.json"


def _read_event(stdin):
    if stdin is None:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        stdin = sys.stdin
    try:
        evt = json.loads(stdin.read() or "{}")
    except (ValueError, OSError):  # pytest's captured stdin raises OSError
        return {}
    return evt if isinstance(evt, dict) else {}


def _last_task(cfg, sid):
    """The newest user line of this session in the index, clipped; None when there is none."""
    from mozuk import history_index
    if not history_index.index_file(cfg["data_dir"]).is_file():
        return None
    conn = history_index.open_db(cfg["data_dir"])
    try:
        r = conn.execute("SELECT text FROM chunk WHERE doc_id=? AND role='user' ORDER BY line DESC, part DESC LIMIT 1",
                         (sid,)).fetchone()
    finally:
        conn.close()
    if not r:
        return None
    t = " ".join(r[0].split())
    return t if len(t) <= MAX_TASK else t[:MAX_TASK - 3] + "..."


def _index_now(cfg, sid, path, project):
    """Index the new lines of this session now. Skips (returns None) while another run holds a lock."""
    from mozuk import live
    from mozuk.hook import _lock_is_live, _take_lock, lock_path
    from mozuk.paths import canon
    data_dir = Path(cfg["data_dir"])
    if _lock_is_live(lock_path(data_dir)):
        return None
    lock = data_dir / "live" / f"{sid}.lock"
    if not _take_lock(lock):
        return None
    try:
        return live.append(cfg, sid, path, canon(project) if project else project)
    finally:
        lock.unlink(missing_ok=True)


def pre_compact(stdin=None, cfg=None, now=None):
    """PreCompact hook body. Always returns 0; prints KEEP when F7 is on."""
    try:
        if cfg is None:
            from mozuk.config import load_config
            cfg = load_config()
        if not config(cfg)["enabled"]:
            return 0
        evt = _read_event(stdin)
        sid, path = str(evt.get("session_id") or ""), str(evt.get("transcript_path") or "")
        added = None
        if _SID.match(sid) and path and Path(path).is_file():
            try:
                added = _index_now(cfg, sid, path, evt.get("cwd") or "")
            except Exception as e:  # noqa: BLE001 - the summary line still helps without the index
                print(f"mozuk: pre-compact index warning: {e}", file=sys.stderr)
            now = now or datetime.datetime.now(datetime.timezone.utc)
            note = {"ts": now.isoformat(timespec="seconds"), "trigger": str(evt.get("trigger") or "auto")[:10],
                    "indexed": added, "last_task": _last_task(cfg, sid)}
            p = note_path(cfg["data_dir"], sid)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(note), encoding="utf-8")
            try:
                from mozuk import report
                report.record(cfg["data_dir"], "f7_compact")
            except Exception:  # noqa: BLE001 - counting is optional
                pass
        print(KEEP)
    except Exception as e:  # noqa: BLE001 - a hook must never stop a compact
        print(f"mozuk: hook warning: {e}", file=sys.stderr)
    return 0


def after_line(cfg, evt):
    """The F7 line for SessionStart after a compact, or None (F7 off, not a compact, no note for this session)."""
    if not config(cfg)["enabled"] or evt.get("source") != "compact":
        return None
    sid = str(evt.get("session_id") or "")
    if not _SID.match(sid):
        return None
    p = note_path(cfg["data_dir"], sid)
    try:
        note = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    line = f"mozuk: this session was compacted at {str(note.get('ts', ''))[11:16]} UTC; earlier turns are searchable " \
           "with mozuk_history"
    if note.get("last_task"):
        line += f". Last request before it: {note['last_task']}"
    return line[:MAX_LINE]
