# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared SQLite index at <data_dir>/archive/index.sqlite.

Each module owns its own tables and creates them with its own ensure_schema(conn).
"""
import sqlite3
from pathlib import Path


def index_path(data_dir) -> Path:
    return Path(data_dir) / "archive" / "index.sqlite"


def open_index(data_dir) -> sqlite3.Connection:
    p = index_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.row_factory = sqlite3.Row
    return conn
