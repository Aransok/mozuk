# SPDX-License-Identifier: AGPL-3.0-or-later
"""Capture extension (specs/capture-extension.md): a Chrome extension reads the DOM of claude.ai chats Doan opens and
sends them through Chrome native messaging to `mozuk capture-host`, which scrubs, archives and indexes them the way an
export is. Only stdlib at module level: history.py imports this for the paths and the "don't save" list."""
import json
import os
from pathlib import Path

ARCHIVE_PATH = "capture/records.jsonl.zst"  # under <data>/archive, same record shape as claude-ai/records.jsonl.zst
SRC = "capture"  # src_path of its row in the archive `file` table
HOST_NAME = "com.mozuk.capture"


def state_dir(data_dir):
    return Path(data_dir) / "capture"


def blocked_path(data_dir):
    return state_dir(data_dir) / "blocked.json"


def blocked(data_dir):
    """Chat ids marked "don't save": never archived again, never chunked from any archive."""
    try:
        ids = json.loads(blocked_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return set()
    return {x for x in ids if isinstance(x, str)} if isinstance(ids, list) else set()


def add_blocked(data_dir, chat_id):
    ids = blocked(data_dir) | {chat_id}
    p = blocked_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(ids)), "utf-8")
    os.replace(tmp, p)
