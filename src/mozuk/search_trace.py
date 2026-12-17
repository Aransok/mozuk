# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local search trace: one JSON line per mozuk_history or mozuk_decisions call, in <data>/logs/search-trace.jsonl.

Counts, timings and the path taken only: never the query, the topic or any result text. The file never leaves the
machine; nothing in Mozuk uploads it. It rotates at MAX_BYTES and keeps KEEP old files. [history] trace = false turns
it off. A trace failure never breaks a search.
"""
import datetime
import json
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
KEEP = 3


def trace_path(data_dir):
    return Path(data_dir) / "logs" / "search-trace.jsonl"


def _rotate(p):
    for i in range(KEEP, 0, -1):
        src = p if i == 1 else p.with_name(f"{p.name}.{i - 1}")
        dst = p.with_name(f"{p.name}.{i}")
        if src.exists():
            src.replace(dst)


def record(cfg, **fields):
    if not cfg.get("history", {}).get("trace", True):
        return
    try:
        p = trace_path(cfg["data_dir"])
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size >= MAX_BYTES:
            _rotate(p)
        line = {"ts": datetime.datetime.now().isoformat(timespec="milliseconds"), **fields}
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except (OSError, TypeError, ValueError):
        pass
