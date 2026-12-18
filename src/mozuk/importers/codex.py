"""Codex CLI sessions: <CODEX_HOME or ~/.codex>/sessions/**/rollout-*.jsonl. Only message lines are read (user and
assistant text); a line in an unknown shape is counted as skipped. auth.json and every other file in the Codex folder
are never opened: only files named rollout-*.jsonl under sessions/ are."""
import glob
import json
import os
from pathlib import Path

from mozuk.claude_ai import Refused, _key
from mozuk.importers.base import record

SOURCE = "codex"
ROLE = {"user": "human", "assistant": "assistant"}
INJECTED = ("<environment_context>", "<user_instructions>", "# AGENTS.md", "<user_action>", "<turn_aborted>")


def home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def session_files(root=None):
    return sorted(glob.glob(str(Path(root or home()) / "sessions" / "**" / "rollout-*.jsonl"), recursive=True))


def _text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") in ("input_text", "output_text", "text")]
    return "\n\n".join(p for p in parts if isinstance(p, str) and p.strip())


def collect(root=None):
    def run(sink):
        files = session_files(root)
        if not files:
            raise Refused("no Codex session files found")
        known_lines = 0
        for f in files:
            sid, cwd = Path(f).stem, ""
            with open(f, encoding="utf-8", errors="replace") as fh:
                for n, ln in enumerate(fh, 1):
                    try:
                        o = json.loads(ln)
                        p = o["payload"]
                    except (ValueError, KeyError, TypeError):
                        sink.skipped += 1
                        continue
                    if o.get("type") == "session_meta" and isinstance(p, dict):
                        cwd = os.path.basename(str(p.get("cwd") or "").replace("\\", "/").rstrip("/"))
                        known_lines += 1
                        continue
                    if o.get("type") != "response_item" or not isinstance(p, dict) or p.get("type") != "message":
                        continue
                    role, text = ROLE.get(p.get("role")), _text(p.get("content")).strip()
                    if not role or not text or text.startswith(INJECTED):
                        sink.skipped += 1
                        continue
                    known_lines += 1
                    sink.add(_key(SOURCE, sid, n), record(SOURCE, sid, cwd, role, text, str(o.get("timestamp") or "")))
        if not known_lines:
            raise Refused("no recognizable Codex lines (session_meta or message); format may have changed")
    return run
