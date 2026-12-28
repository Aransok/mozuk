"""Many archive runs at once while a session grows: every line and every .meta.json is stored exactly once."""
import collections
import json
import os
import subprocess
import sys
import threading
import time

import zstandard

from mozuk.index_db import open_index
from test_archive import unz

RUNS, ROUNDS = 12, 20

# Each child is a real process. It imports first and then waits for the go file, so all runs start together.
CHILD = """
import os, sys, time
from mozuk.archive import archive_tree
root, data, go = sys.argv[1:]
print("ready", flush=True)
while not os.path.exists(go):
    time.sleep(0.001)
archive_tree(root, data)
"""


def _lines(tag, n):
    return b"".join(json.dumps({"uuid": f"{tag}-{i}", "timestamp": "2026-01-02T03:04:05Z", "type": "user",
                                "message": {"content": f"made-up line {i} of {tag} " + "word " * 30}}).encode() + b"\n"
                    for i in range(n))


def _archive(root, data, go, n, src=None):
    """Run n archive processes together and return those that failed. src: take mozuk from there instead."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(([str(src)] if src else []) + sys.path)}
    procs = [subprocess.Popen([sys.executable, "-c", CHILD, str(root), str(data), str(go)], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(n)]
    for p in procs:
        p.stdout.readline()
    go.touch()
    errors = [p.communicate(timeout=120)[1] for p in procs]
    return [e.strip().splitlines()[-1] for p, e in zip(procs, errors) if p.returncode]


def race(tmp, src=None):
    """One round: what the archive holds after RUNS runs at once and one quiet run at the end."""
    root, data = tmp / "projects", tmp / "data"
    main = root / "proj" / "session-a.jsonl"
    sub = root / "proj" / "session-a" / "subagents"
    sub.mkdir(parents=True)
    main.write_bytes(_lines("start", 50))
    (sub / "agent-1.jsonl").write_bytes(_lines("agent", 50))
    (sub / "agent-1.meta.json").write_text(json.dumps({"agentType": "made-up", "description": "a made-up agent"}))
    stop = threading.Event()

    def grow():
        n = 0
        while not stop.is_set() and n < 100:  # bounded: a run reads to the end of the file, so it must end
            with open(main, "ab") as f:
                f.write(_lines(f"grow{n}", 5))
            n += 1
            time.sleep(0.02)

    writer = threading.Thread(target=grow)
    writer.start()
    try:
        failed = _archive(root, data, tmp / "go", RUNS, src)
    finally:
        stop.set()
        writer.join()
    failed += _archive(root, data, tmp / "go", 1, src)

    out = {"failed": failed, "repeated": 0, "missing": 0, "meta": 0, "wrong": [], "unreadable": []}
    conn = open_index(data)
    try:
        rows = conn.execute("SELECT src_path, archive_path FROM file").fetchall()
    finally:
        conn.close()
    assert len(rows) == 3
    for path, archived in rows:
        with open(path, "rb") as f:
            want = f.read()
        try:
            got = unz(data / "archive" / archived)
        except zstandard.ZstdError:
            out["unreadable"].append(os.path.basename(path))
            continue
        if got != want:
            out["wrong"].append(os.path.basename(path))
        if path.endswith(".meta.json"):
            out["meta"] = got.count(want)
        else:
            a, b = collections.Counter(got.splitlines()), collections.Counter(want.splitlines())
            out["repeated"] += sum((a - b).values())
            out["missing"] += sum((b - a).values())
    return out


def test_runs_at_once_while_a_session_grows_store_everything_once(tmp_path):
    for i in range(ROUNDS):
        assert race(tmp_path / str(i)) == {"failed": [], "repeated": 0, "missing": 0, "meta": 1, "wrong": [], "unreadable": []}, i
