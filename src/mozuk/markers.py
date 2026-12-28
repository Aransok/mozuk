# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keyed secret markers (0.1 security fix, 2026-12-14).

Old markers were `[SECRET:<rule>:<sha256(value)[:8]>]`: a plain hash, so a short password could be guessed offline
against it. New markers use HMAC-SHA256 with a random 32-byte key that lives in the OS keyring (service `mozuk`,
name `marker-key`, the same pattern as the restic password), or, with no keyring, in a key file in the data folder
readable by the user only. Same marker shape, so every reader keeps working.

No key: the marker carries no hash at all (`00000000`). Never the plain hash.

The key becomes active only when it is stored under `marker-key`: `mozuk migrate-markers --apply` creates it as
`marker-key-pending`, rewrites every old marker h to HMAC(key, h)[:8], then promotes it. So no store ever mixes old
and new markers, and data written during the migration carries `00000000`, which the migration leaves alone.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path

SERVICE = "mozuk"
KEY_NAME = "marker-key"
PENDING_NAME = "marker-key-pending"
NO_KEY = "00000000"
STATE = "markers-v2.json"
_MARKER = re.compile(rb"\[SEC" rb"RET:([a-z-]+):([0-9a-f]{8})\]")  # split: a secret scanner reads the literal as a key
_SQLITE = b"SQLite format 3\x00"
SKIP_DIRS = {".backup-staging", "models"}  # model weights; staging is rebuilt by every backup
SKIP_PARTS = (("cloud", "clones"),)  # git clones of the user's own repos: not Mozuk data
MAX_FILE = 200 << 20


KEYRING_WAIT = 10  # seconds. A locked macOS Keychain can wait for a click that never comes (headless, ssh, CI).


def _keyring(op, *args):
    """keyring.<op>(*args), but never longer than KEYRING_WAIT: on timeout raise TimeoutError, so callers fall back to the key file."""
    box = {}

    def run():
        try:
            import keyring
            box["v"] = getattr(keyring, op)(*args)
        except BaseException as e:  # noqa: BLE001 - handed to the caller below
            box["e"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(KEYRING_WAIT)
    if t.is_alive():
        raise TimeoutError(f"keyring {op} did not answer in {KEYRING_WAIT} s")
    if "e" in box:
        raise box["e"]
    return box.get("v")


def key_file(data_dir, pending=False):
    return Path(data_dir) / ("marker.key.pending" if pending else "marker.key")


def _data_dir():
    from mozuk.config import load_config
    return Path(load_config()["data_dir"])


def _get(name, data_dir):
    """Key bytes from the keyring, else from the key file, else None. Never raises."""
    try:
        v = _keyring("get_password", SERVICE, name)
        if v:
            return bytes.fromhex(v)
    except Exception:  # noqa: BLE001 - no backend, locked, bad value: try the file
        pass
    try:
        return bytes.fromhex(key_file(data_dir, name == PENDING_NAME).read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=1)
def current_key():
    """The active key, read once per process. None until a migration (or a fresh install) created it."""
    try:
        return _get(KEY_NAME, _data_dir())
    except Exception:  # noqa: BLE001 - a scrub must never fail on the key
        return None


def keyed(key, text):
    return hmac.new(key, text.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()[:8]


def marker_hash(value):
    key = current_key()
    return NO_KEY if key is None else keyed(key, value)


def _user_only(path):
    if sys.platform == "win32":
        user = os.environ.get("USERNAME", "")
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"], capture_output=True,
                       check=True)
    else:
        os.chmod(path, 0o600)


def _put(name, key, data_dir):
    """Store under name: keyring first, else a user-only key file. Returns where it went."""
    try:
        _keyring("set_password", SERVICE, name, key.hex())
        if _get(name, data_dir) == key:
            return "keyring"
    except Exception:  # noqa: BLE001
        pass
    p = key_file(data_dir, name == PENDING_NAME)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(key.hex())
    _user_only(tmp)
    os.replace(tmp, p)
    return "key file"


def _drop(name, data_dir):
    try:
        _keyring("delete_password", SERVICE, name)
    except Exception:  # noqa: BLE001
        pass
    key_file(data_dir, name == PENDING_NAME).unlink(missing_ok=True)


def ensure_fresh_key(data_dir):
    """mozuk install: a new data folder has no old markers, so its key can be active at once."""
    data_dir = Path(data_dir)
    if _get(KEY_NAME, data_dir) or _old_data(data_dir):
        return None
    where = _put(KEY_NAME, secrets.token_bytes(32), data_dir)
    _state_write(data_dir, {"done": True, "items": [], "fresh": True})
    getattr(current_key, "cache_clear", lambda: None)()
    return where


def _old_data(data_dir):
    archive = Path(data_dir) / "archive"
    return archive.is_dir() and any(archive.rglob("*.zst"))


def _state(data_dir):
    try:
        return json.loads((Path(data_dir) / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"done": False, "items": []}


def _state_write(data_dir, st):
    p = Path(data_dir) / STATE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(st), encoding="utf-8")
    os.replace(tmp, p)


def _swap(data, key):
    """(new bytes, markers rewritten). 00000000 markers (written without a key) stay as they are."""
    n = 0

    def one(m):
        nonlocal n
        if m.group(2) == NO_KEY.encode():
            return m.group(0)
        n += 1
        return b"[SECRET:" + m.group(1) + b":" + keyed(key, m.group(2).decode()).encode() + b"]"
    return _MARKER.sub(one, data), n


def _count(data):
    return sum(1 for m in _MARKER.finditer(data) if m.group(2) != NO_KEY.encode())


def _skip(rel):
    parts = rel.parts
    if parts[:2] == ("archive", "damaged"):  # kept byte for byte
        return True
    return bool(SKIP_DIRS & set(parts)) or any(parts[:len(s)] == s for s in SKIP_PARTS) or rel.name in (
        STATE, "marker.key", "marker.key.pending", "archive.lock", "write.lock") or rel.name.endswith((".tmp", ".rescrub"))


def _items(data_dir):
    """(kind, path) for every store that can hold markers: archive zst files, SQLite files, other files."""
    data_dir = Path(data_dir)
    for p in sorted(data_dir.rglob("*")):
        rel = p.relative_to(data_dir)
        if not p.is_file() or _skip(rel):
            continue
        if p.name.endswith(("-wal", "-shm", "-journal")):
            continue  # checkpointed through the database itself
        with open(p, "rb") as f:
            head = f.read(16)
        kind = "db" if head == _SQLITE else "zst" if p.suffix == ".zst" else "file"
        # databases are read by SQLite, not into memory; archive and other files are read whole
        yield ("toolarge" if kind != "db" and p.stat().st_size > MAX_FILE else kind), p


def _fts_shadow(conn):
    """Names of FTS shadow tables and of the virtual tables themselves."""
    virt = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL%'")]
    shadow = {f"{v}_{s}" for v in virt for s in ("data", "idx", "docsize", "config", "content")}
    return set(virt), shadow


def _db(path, key, apply):
    """Markers in every text cell of every ordinary table; FTS5 tables kept in step. Returns markers found."""
    conn = (sqlite3.connect(path, timeout=60) if apply
            else sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro&immutable=1", uri=True, timeout=60))  # dry run: read only
    conn.row_factory = sqlite3.Row
    found = 0
    try:
        virt, shadow = _fts_shadow(conn)
        if apply:
            conn.execute("PRAGMA secure_delete=ON")  # freed pages are zeroed: the old hash does not linger
        with conn:
            for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                if t in shadow or t.startswith("sqlite_"):
                    continue
                cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')]
                regular_fts = t in virt and "content=''" not in (conn.execute(
                    "SELECT sql FROM sqlite_master WHERE name=?", (t,)).fetchone()[0] or "").replace(" ", "")
                if t in virt and not regular_fts:
                    continue  # contentless FTS: handled with its base table (chunk -> chunk_fts)
                for col in cols:
                    rows = conn.execute(f'SELECT rowid AS rid, * FROM "{t}" WHERE CAST("{col}" AS TEXT) LIKE ?',
                                        ("%[SECRET:%",)).fetchall()
                    for r in rows:
                        v = r[col]
                        raw = v.encode("utf-8", "surrogatepass") if isinstance(v, str) else v
                        if not isinstance(raw, bytes):
                            continue
                        n = _count(raw)
                        found += n
                        if not apply or not n:
                            continue
                        new = _swap(raw, key)[0]
                        new_v = new.decode("utf-8", "surrogatepass") if isinstance(v, str) else new
                        if t == "chunk" and "chunk_fts" in virt and col in ("text", "project"):
                            old = (r["text"], r["project"])
                            conn.execute("INSERT INTO chunk_fts(chunk_fts, rowid, text, project) VALUES('delete',?,?,?)",
                                         (r["rid"], *old))
                            cur = {"text": r["text"], "project": r["project"], col: new_v}
                            conn.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(?,?,?)",
                                         (r["rid"], cur["text"], cur["project"]))
                        conn.execute(f'UPDATE "{t}" SET "{col}"=? WHERE rowid=?', (new_v, r["rid"]))
        if apply and found:
            for v in virt:
                conn.execute(f"INSERT INTO \"{v}\"(\"{v}\") VALUES('optimize')")  # merge away old segments
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
    finally:
        conn.close()
    return found


def _zst(path, key, apply, conn, root):
    import zstandard

    from mozuk.archive import _hook
    from mozuk.rescrub import _read
    data = _read(path)
    found = _count(data)
    if apply and found:
        frame = zstandard.ZstdCompressor(level=3).compress(_swap(data, key)[0])
        tmp = path.with_name(path.name + ".rescrub")
        with open(tmp, "wb") as f:
            f.write(frame)
            f.flush()
            os.fsync(f.fileno())
        with conn:  # index first: archive._recover finishes the swap if we stop before it (same as rescrub)
            conn.execute("UPDATE file SET archive_bytes=? WHERE archive_path=?",
                         (len(frame), path.relative_to(root).as_posix()))
        _hook("rescrub_before_replace")
        os.replace(tmp, path)
    return found


def _file(path, key, apply):
    data = path.read_bytes()
    found = _count(data)
    if apply and found:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(_swap(data, key)[0])  # same length: 8 hex for 8 hex
        os.replace(tmp, path)
    return found


def migrate(cfg, apply=False, snapshot=None, progress=lambda s: None):
    """Dry run unless apply. Returns a report dict (counts only). snapshot() must return 0 before anything is
    written; a non-zero result stops the run with nothing changed."""
    from mozuk.hook import _take_lock, lock_path
    from mozuk.index_db import open_index
    data_dir = Path(cfg["data_dir"])
    st = _state(data_dir)
    rep = {"done_before": bool(st.get("done")), "items": 0, "with_markers": 0, "markers": 0, "changed": 0,
           "by_kind": {"zst": [0, 0], "db": [0, 0], "file": [0, 0]}, "snapshot": None}
    if st.get("done"):
        return rep
    key, lock = None, None
    if apply:
        if snapshot is not None:
            rc = snapshot()
            rep["snapshot"] = rc
            if rc != 0:
                raise RuntimeError("the restic snapshot failed; nothing was changed")
        key = _get(PENDING_NAME, data_dir)
        if key is None:
            key = secrets.token_bytes(32)
            _put(PENDING_NAME, key, data_dir)
        lock = lock_path(data_dir)
        if not _take_lock(lock):
            raise RuntimeError("an archive run is in progress; try again in a minute")
    from mozuk.archive import take_writer
    writer = take_writer(data_dir) if apply else None
    if apply and writer is None:
        lock.unlink(missing_ok=True)
        raise RuntimeError("an archive run is in progress; try again in a minute")
    done = set(st.get("items", []))
    conn = open_index(data_dir) if apply else None
    try:
        for kind, p in list(_items(data_dir)):
            rel = p.relative_to(data_dir).as_posix()
            rep["items"] += 1
            if kind == "toolarge":
                rep["too_large"] = rep.get("too_large", 0) + 1
                continue
            if rel in done:
                continue
            progress(f"migrate-markers: {kind} {rep['items']}")
            try:
                n = (_zst(p, key, apply, conn, data_dir / "archive") if kind == "zst"
                     else _db(p, key, apply) if kind == "db" else _file(p, key, apply))
            except (OSError, sqlite3.DatabaseError, ValueError) as e:
                if kind == "db" and isinstance(e, sqlite3.DatabaseError) and not apply:
                    continue
                raise
            rep["markers"] += n
            rep["with_markers"] += bool(n)
            rep["by_kind"][kind][0] += bool(n)
            rep["by_kind"][kind][1] += n
            if apply:
                rep["changed"] += bool(n)
                done.add(rel)
                st["items"] = sorted(done)
                st["changed_files"] = st.get("changed_files", 0) + bool(n)  # across resumed runs
                st["markers"] = st.get("markers", 0) + n
                _state_write(data_dir, st)
        if apply:
            _put(KEY_NAME, key, data_dir)
            _drop(PENDING_NAME, data_dir)
            st.update(done=True, finished=time.strftime("%Y-%m-%dT%H:%M:%S"))
            _state_write(data_dir, st)
            getattr(current_key, "cache_clear", lambda: None)()
    finally:
        if conn is not None:
            conn.close()
        if writer is not None:
            writer.close()
        if lock is not None:
            lock.unlink(missing_ok=True)
    return rep


def run_cli(cfg, apply=False):
    from mozuk.backup import run_backup
    try:
        rep = migrate(cfg, apply, snapshot=(lambda: run_backup(cfg, prune=False)) if apply else None,
                      progress=lambda s: None)
    except RuntimeError as e:
        print(f"mozuk migrate-markers: refused: {e}", file=sys.stderr)
        return 1
    if rep["done_before"]:
        print("mozuk migrate-markers: already migrated; 0 changes")
        return 0
    k = rep["by_kind"]
    print(f"mozuk migrate-markers ({'applied' if apply else 'dry run, nothing written'}): {rep['items']} files scanned, "
          f"{rep['with_markers']} hold old markers, {rep['markers']} markers to rewrite\n"
          f"  archive files: {k['zst'][0]} files, {k['zst'][1]} markers\n"
          f"  databases:     {k['db'][0]} files, {k['db'][1]} markers\n"
          f"  other files:   {k['file'][0]} files, {k['file'][1]} markers"
          + (f"\n  NOT scanned (over {MAX_FILE >> 20} MB): {rep['too_large']} files" if rep.get("too_large") else ""))
    if not apply:
        print("  run with --apply to write (a restic snapshot is taken first; snapshots are never pruned by this).\n"
              "  Restic snapshots made before the migration keep the old weak markers until you prune them.")
    return 0


def run_verify(cfg, query="mozuk"):
    """After --apply: the migration state, the key, one history query, the doctor row, the newest restic snapshot.
    Prints counts and names only. Exit 0 when every line is OK."""
    import subprocess

    from mozuk import backup, doctor, history_index
    data_dir, ok = Path(cfg["data_dir"]), True
    st = _state(data_dir)
    done = bool(st.get("done"))
    print(f"migration done:     {'yes' if done else 'NO'}  ({st.get('changed_files', 0)} files migrated, "
          f"{st.get('markers', 0)} markers)")
    ok &= done
    key = _get(KEY_NAME, data_dir)
    print(f"marker key:         {'present' if key else 'MISSING'}")
    ok &= bool(key)
    try:
        hits, note = history_index.search(cfg, query, k=3)
        print(f"history query:      {len(hits)} hits for {query!r}{(' (' + note + ')') if note else ''}")
        ok &= bool(hits)
    except Exception as e:  # noqa: BLE001
        print(f"history query:      FAILED ({type(e).__name__})")
        ok = False
    getattr(current_key, "cache_clear", lambda: None)()
    row = doctor._check_markers(cfg, 0)
    print(f"doctor, markers:    {'OK' if row.ok else 'WARN'}  {row.detail}")
    ok &= bool(row.ok)
    try:
        import keyring
        restic = backup.find_restic()
        repo, env = backup.repo_env(cfg, keyring.get_password(SERVICE, backup.PW_NAME) or "")
        out = subprocess.run([restic, "-r", repo, "snapshots", "--json", *backup.TAG[:2]], env=env, capture_output=True,
                             text=True, timeout=120)
        snaps = json.loads(out.stdout or "[]") if out.returncode == 0 else []
        newest = max(snaps, key=lambda s: s["time"]) if snaps else None
        print("restic snapshots:   " + (f"{len(snaps)} total, newest {newest['short_id']} at {newest['time'][:19]}"
                                         if newest else "NONE FOUND"))
        ok &= bool(newest)
    except Exception as e:  # noqa: BLE001
        print(f"restic snapshots:   FAILED ({type(e).__name__})")
        ok = False
    print("verify: " + ("all OK" if ok else "SOMETHING IS WRONG, see above"))
    return 0 if ok else 1
