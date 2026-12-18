# SPDX-License-Identifier: AGPL-3.0-or-later
"""Embedding cache: sha256(model name + digest + text) -> float32 vector, in <data_dir>/forge/."""
import hashlib
import json
import sqlite3
from pathlib import Path

import numpy as np


def cache_key(name: str, digest: str, text: str) -> str:
    return hashlib.sha256(f"{name}\0{digest}\0{text}".encode("utf-8")).hexdigest()


class EmbedCache:
    def __init__(self, data_dir):
        self.dir = Path(data_dir) / "forge"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.dir / "embed_cache.sqlite", timeout=30)
        self.conn.execute("CREATE TABLE IF NOT EXISTS vec (key TEXT PRIMARY KEY, dim INTEGER NOT NULL, v BLOB NOT NULL)")

    def get_many(self, keys):
        out = {}
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            q = "SELECT key, dim, v FROM vec WHERE key IN (%s)" % ",".join("?" * len(part))
            for k, dim, v in self.conn.execute(q, part):
                a = np.frombuffer(v, dtype=np.float32)
                if a.size == dim:
                    out[k] = a
        return out

    def put_many(self, items):
        with self.conn:
            self.conn.executemany("INSERT OR REPLACE INTO vec VALUES (?,?,?)",
                                  [(k, int(v.size), v.astype(np.float32).tobytes()) for k, v in items])

    def close(self):
        self.conn.close()


def write_lock(data_dir, name, digest, dim):
    """models.lock: which model name + digest + dim built the stored vectors."""
    p = Path(data_dir) / "forge" / "models.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock = json.loads(p.read_text("utf-8")) if p.is_file() else {}
    except (ValueError, UnicodeDecodeError):  # zero-filled or cut off after a crash: rewritten, never fatal
        lock = {}
    if not isinstance(lock, dict):
        lock = {}
    lock[name] = {"digest": digest, "dim": dim}
    p.write_text(json.dumps(lock, indent=2, sort_keys=True), "utf-8")
