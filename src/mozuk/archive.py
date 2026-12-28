# SPDX-License-Identifier: AGPL-3.0-or-later
"""Incremental, crash-safe, scrubbed zstd archive of ~/.claude/projects (R1, R2, R3, R13, R14).

Archive layout: <data_dir>/archive/<yyyy>/<mm>/<sid>/<path relative to sid>.zst
(main file: <sid>/<sid>.jsonl.zst). State lives in the shared index (table `file`).
"""
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import zstandard

from mozuk.index_db import open_index
from mozuk.scrub import scrub_text

HEAD_BYTES = 4096
BLOCK = 64 * 1024 * 1024  # max source bytes per frame/commit
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf", ".zip", ".gz", ".zst", ".7z", ".tar",
                   ".bz2", ".xz", ".mp3", ".mp4", ".mov", ".wav", ".webm", ".docx", ".xlsx", ".pptx", ".exe", ".dll",
                   ".bin", ".so", ".pyc", ".db", ".sqlite", ".parquet", ".npy", ".woff", ".woff2", ".ttf"}
_CONTROL = bytes(c for c in range(32) if c not in (8, 9, 10, 12, 13, 27))  # rare in text, common in binary


class CrashInjected(Exception):
    """Raised at MOZUK_CRASH_AT points (test hook)."""


class ArchiveCorrupt(Exception):
    pass


@dataclass
class ArchiveReport:
    files_new: int = 0
    files_appended: int = 0
    files_versioned: int = 0
    files_unchanged: int = 0
    bytes_in: int = 0
    bytes_out: int = 0
    scrub_counts: dict = field(default_factory=dict)
    secrets_queued: int = 0
    skipped_binary: list = field(default_factory=list)
    busy: bool = False  # another process held the writer: nothing done


class Scrubber:
    """Default line transform: scrub_text adapted to str -> str, accumulating counts."""

    def __init__(self):
        self.counts = {}

    def __call__(self, text):
        out, counts = scrub_text(text)
        for k, v in counts.items():
            self.counts[k] = self.counts.get(k, 0) + v
        return out


def ensure_schema(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS file(
            src_path TEXT PRIMARY KEY, session_id TEXT, project TEXT, archive_path TEXT,
            kind TEXT, src_bytes_done INTEGER, archive_bytes INTEGER, head_sha256 TEXT,
            mtime REAL, version INTEGER);
        CREATE TABLE IF NOT EXISTS session_dir(session_id TEXT PRIMARY KEY, ym TEXT);
    """)
    conn.commit()


def _hook(point):
    if os.environ.get("MOZUK_CRASH_AT") == point:
        raise CrashInjected(point)
    name, _, secs = os.environ.get("MOZUK_SLEEP_AT", "").partition(":")
    if name == point and secs:
        time.sleep(float(secs))


def take_writer(data_dir):
    """The one right to write archive files: an open file to close when done, or None while another process has it.
    An OS lock, so it ends with its process: never stale, and nobody else can delete it away."""
    path = Path(data_dir) / "archive" / "write.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "ab")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def damaged(data_dir):
    """Damaged archive files set aside (or noted) and not yet looked at."""
    d = Path(data_dir) / "archive" / "damaged"
    return sorted(d.iterdir()) if d.is_dir() else []


def _aside(arch_root, archive_path):
    """A free name under damaged/ for this archive file."""
    keep = arch_root / "damaged"
    keep.mkdir(parents=True, exist_ok=True)
    return keep / f"{archive_path.replace('/', '__')}.{time.time_ns()}.damaged"


def _no_original(arch_root, archive_path):
    keep = arch_root / "damaged"
    keep.mkdir(parents=True, exist_ok=True)
    (keep / f"{archive_path.replace('/', '__')}.no-original").write_text(archive_path, encoding="utf-8")


def _whole_pieces(path, n):
    """True when the first n bytes of the file end where a zstd piece ends."""
    with open(path, "rb") as f:
        data = f.read(n)
    while data:
        d = zstandard.ZstdDecompressor().decompressobj()
        try:
            d.decompress(data)
        except zstandard.ZstdError:
            return False
        if not d.eof:
            return False
        data = d.unused_data
    return True


def _set_aside(conn, arch_root, row):
    """An archive file the index cannot follow: keep it, and rebuild from the original if that still exists."""
    if not Path(row["src_path"]).is_file():  # nothing to rebuild from: the file stays where readers find it
        _no_original(arch_root, row["archive_path"])
        return
    p = arch_root / row["archive_path"]
    if p.exists():
        os.replace(p, _aside(arch_root, row["archive_path"]))
    with conn:
        conn.execute("UPDATE file SET src_bytes_done=0, archive_bytes=0, mtime=0 WHERE src_path=?", (row["src_path"],))
    print(f"mozuk: damaged archive file set aside, rebuilding: {row['archive_path']}", file=sys.stderr)


def _recover(conn, arch_root, src_path=None):
    """Bring archive files back to the recorded size. A longer one is copied aside first and then cut; a shorter one,
    or one the cut would split, is set aside and rebuilt. Without its original a file is never touched."""
    for r in conn.execute("SELECT src_path, archive_path, archive_bytes FROM file WHERE ?1 IS NULL OR src_path=?1",
                          (src_path,)).fetchall():
        p = arch_root / r["archive_path"]
        tmp = p.with_name(p.name + ".rescrub")
        if tmp.exists():  # a rescrub stopped between the index update and the swap
            if tmp.stat().st_size == r["archive_bytes"]:
                os.replace(tmp, p)
            else:
                tmp.unlink()
        size = p.stat().st_size if p.exists() else 0
        if size > r["archive_bytes"]:
            src = Path(r["src_path"])
            if src.is_absolute() and not src.is_file():  # claude-ai, capture and imports have no file, only a name
                _no_original(arch_root, r["archive_path"])
            elif not _whole_pieces(p, r["archive_bytes"]):
                _set_aside(conn, arch_root, r)
            else:
                shutil.copy2(p, _aside(arch_root, r["archive_path"]))
                with open(p, "r+b") as f:
                    f.truncate(r["archive_bytes"])
        elif size < r["archive_bytes"]:
            _set_aside(conn, arch_root, r)


def _apath(base, version):
    return base + ".zst" if version == 1 else f"{base}.v{version}.zst"


def _month(conn, sid, main, first_src):
    row = conn.execute("SELECT ym FROM session_dir WHERE session_id=?", (sid,)).fetchone()
    if row:
        return row["ym"]
    ym = None
    if main:
        with open(main, "rb") as f:
            m = re.match(r"(\d{4})-(\d{2})", str(_first_timestamp(f.readline())))
        ym = f"{m[1]}/{m[2]}" if m else None
    ym = ym or datetime.fromtimestamp((main or first_src).stat().st_mtime).strftime("%Y/%m")
    with conn:
        conn.execute("INSERT INTO session_dir VALUES(?,?)", (sid, ym))
    return ym


def _first_timestamp(line):
    try:
        return json.loads(line).get("timestamp", "")
    except (ValueError, AttributeError):
        return ""


def _step(conn, arch_root, row, frame, src_done, head, mtime, also=None):
    """R13 order: write frame, flush+fsync, then one sqlite transaction."""
    p = arch_root / row["archive_path"]
    p.parent.mkdir(parents=True, exist_ok=True)
    _hook("before_write")
    if not row["archive_bytes"] and p.exists() and p.stat().st_size:  # a file the index does not know
        os.replace(p, _aside(arch_root, row["archive_path"]))
    with open(p, "ab") as f:
        if os.environ.get("MOZUK_CRASH_AT") == "mid_frame":
            f.write(frame[: len(frame) // 2])
            f.flush()
            raise CrashInjected("mid_frame")
        f.write(frame)
        f.flush()
        _hook("after_write")
        os.fsync(f.fileno())
    _hook("after_fsync")
    with conn:
        cur = conn.execute("UPDATE file SET src_bytes_done=?, archive_bytes=?, head_sha256=?, mtime=? "
                           "WHERE src_path=? AND archive_path=? AND archive_bytes=?",
                           (src_done, row["archive_bytes"] + len(frame), head, mtime, row["src_path"],
                            row["archive_path"], row["archive_bytes"]))
        if cur.rowcount != 1:  # raising rolls back; the next run cuts the uncounted bytes off
            raise ArchiveCorrupt(f"another run changed the index: {row['archive_path']}")
        if also:
            also(conn)  # same transaction as the offsets


def _head_hash(path, n):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read(min(HEAD_BYTES, n))).hexdigest()


def _same_stat(row, st):
    """No-change fast path: size and mtime match what the last run stored. Nothing is read."""
    return row is not None and row["src_bytes_done"] == st.st_size and row["mtime"] == st.st_mtime


def _remember_mtime(conn, row, st):
    with conn:
        conn.execute("UPDATE file SET mtime=? WHERE src_path=?", (st.st_mtime, row["src_path"]))


def _get(conn, src):
    return conn.execute("SELECT * FROM file WHERE src_path=?", (str(src),)).fetchone()


def _new_row(conn, src, sid, project, base, kind, head=""):
    with conn:
        conn.execute("INSERT OR REPLACE INTO file VALUES(?,?,?,?,?,0,0,?,?,1)",
                     (str(src), sid, project, _apath(base, 1), kind, head, src.stat().st_mtime))


def _bump(conn, row, base, head=""):
    v = row["version"] + 1
    with conn:
        conn.execute("UPDATE file SET archive_path=?, version=?, src_bytes_done=0, archive_bytes=0, head_sha256=? "
                     "WHERE src_path=?", (_apath(base, v), v, head, row["src_path"]))


def _jsonl(conn, arch_root, src, sid, project, base, transforms, zc, rep):
    row = _get(conn, src)
    existed, versioned = row is not None, False
    if row and row["src_bytes_done"] > 0:
        st = src.stat()
        if _same_stat(row, st):
            rep.files_unchanged += 1
            return
        if st.st_size < row["src_bytes_done"] or _head_hash(src, row["src_bytes_done"]) != row["head_sha256"]:
            _bump(conn, row, base)
            row, versioned = _get(conn, src), True
        elif st.st_size == row["src_bytes_done"]:  # touched but not grown: remember the mtime, read nothing
            _remember_mtime(conn, row, st)
            rep.files_unchanged += 1
            return
    pos = row["src_bytes_done"] if row else 0
    did = False
    with open(src, "rb") as f:
        f.seek(pos)
        while True:
            buf = f.read(BLOCK)
            while buf and b"\n" not in buf:
                more = f.read(BLOCK)
                if not more:
                    break
                buf += more
            end = buf.rfind(b"\n") + 1
            if not end:  # EOF or a half-written last line: waits for the next run
                break
            lines = buf[:end].split(b"\n")[:-1]
            out = []
            for ln in lines:
                s = ln.decode("utf-8", "surrogateescape")
                for t in transforms:
                    s = t(s)
                out.append(s.encode("utf-8", "surrogateescape") + b"\n")
            frame = zc.compress(b"".join(out))
            if row is None:
                _new_row(conn, src, sid, project, base, "jsonl")
                row = _get(conn, src)
            pos += end
            _step(conn, arch_root, row, frame, pos, _head_hash(src, pos), src.stat().st_mtime)
            row = _get(conn, src)
            rep.bytes_in += end
            rep.bytes_out += len(frame)
            f.seek(pos)
            did = True
    if not did:
        rep.files_unchanged += 1
    elif versioned:
        rep.files_versioned += 1
    elif existed:
        rep.files_appended += 1
    else:
        rep.files_new += 1


def _decode(data):
    """The text of a file, or None when it is binary. UTF-16 only with its BOM; else utf-8, cp1251, latin-1."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    if len(data) - len(data.translate(None, _CONTROL)) > len(data) // 200:
        return None
    for enc in ("utf-8", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def clean_whole(name, data, transforms):
    """(what to store, kind) for a non-JSONL file. Binary content is never stored: only its name, size and hash."""
    text = None if Path(name).suffix.lower() in BINARY_SUFFIXES else _decode(data)
    if text is None:
        note = {"mozuk": "binary", "name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        return json.dumps(note).encode("utf-8"), "binary"
    for t in transforms:
        text = t(text)
    return text.encode("utf-8", "replace"), "text"


def _whole(conn, arch_root, src, sid, project, base, transforms, zc, rep):
    row = _get(conn, src)
    st = src.stat()
    if _same_stat(row, st):
        rep.files_unchanged += 1
        return
    data = src.read_bytes()
    h = hashlib.sha256(data).hexdigest()
    if row and row["head_sha256"] == h and row["src_bytes_done"] == len(data):
        _remember_mtime(conn, row, st)
        rep.files_unchanged += 1
        return
    payload, kind = clean_whole(src.name, data, transforms)
    if row is None:
        _new_row(conn, src, sid, project, base, kind, h)
        rep.files_new += 1
    elif row["head_sha256"] != h:
        _bump(conn, row, base, h)
        rep.files_versioned += 1
    row = _get(conn, src)
    if kind == "binary":
        rep.skipped_binary.append(str(src))
    frame = zc.compress(payload)
    _step(conn, arch_root, row, frame, len(data), h, src.stat().st_mtime)
    rep.bytes_in += len(data)
    rep.bytes_out += len(frame)


def _sessions(projects_root):
    """Yield (project, sid, main_path_or_None, [other files])."""
    for pdir in sorted(p for p in Path(projects_root).iterdir() if p.is_dir()):
        sids = {}
        for c in sorted(pdir.iterdir()):
            if c.is_file() and c.suffix == ".jsonl":
                sids.setdefault(c.stem, [None, []])[0] = c
            elif c.is_dir():
                sids.setdefault(c.name, [None, []])[1] = sorted(p for p in c.rglob("*") if p.is_file())
        for sid, (main, others) in sids.items():
            yield pdir.name, sid, main, others


def archive_tree(projects_root, data_dir, *, line_transforms=None, zstd_level=3, file_filter=None, cfg=None):
    rep = ArchiveReport()
    scrubber = None
    if line_transforms is None:
        scrubber = Scrubber()
        line_transforms = [scrubber]
    arch_root = Path(data_dir) / "archive"
    from mozuk import scrub as _scrub_mod
    from mozuk import secrets as _secrets
    # secret pointers (0.3), off by default: only for the caller's own config and data folder, never a demo, bench or
    # test folder, so nothing lands in the real keyring that this folder's queue cannot sweep
    pointers = _secrets.collector_for(cfg, data_dir) if scrubber and cfg is not None else None
    cap = _scrub_mod.capture(pointers) if pointers else contextlib.nullcontext()
    writer = take_writer(data_dir)
    if writer is None:
        rep.busy = True
        return rep
    conn = open_index(data_dir)
    try:
        with cap:
            ensure_schema(conn)
            _recover(conn, arch_root)
            zc = zstandard.ZstdCompressor(level=zstd_level)
            for project, sid, main, others in _sessions(projects_root):
                files = ([main] if main else []) + others
                if file_filter:
                    files = [p for p in files if file_filter(p)]
                if not files:
                    continue
                # A folder with no session file (for example memory/) is not a session and its name
                # repeats in every project, so it is keyed by project to keep archive paths unique.
                key = sid if main else f"{project}__{sid}"
                ym = _month(conn, key, main, files[0])
                if pointers:
                    pointers.project = project
                for src in files:
                    rel = f"{sid}.jsonl" if src == main else src.relative_to(Path(projects_root) / project / sid).as_posix()
                    base = f"{ym}/{key}/{rel}"
                    fn = _jsonl if src.suffix == ".jsonl" else _whole
                    fn(conn, arch_root, src, key, project, base, line_transforms, zc, rep)
    finally:
        conn.close()
        writer.close()
    if pointers:  # after the scrub, outside every line budget: one keyring write per new value, never fatal (R3)
        rep.secrets_queued = pointers.flush(data_dir)
        try:
            _secrets.sweep(data_dir)
        except Exception as e:  # noqa: BLE001
            print(f"mozuk: secrets: expiry sweep warning: {type(e).__name__}", file=sys.stderr)
    if scrubber:
        rep.scrub_counts = dict(scrubber.counts)
    _log(arch_root, rep)
    return rep


def _log(arch_root, rep):
    lines = [f"{datetime.now().isoformat(timespec='seconds')} new={rep.files_new} appended={rep.files_appended} "
             f"versioned={rep.files_versioned} unchanged={rep.files_unchanged} bytes_in={rep.bytes_in} "
             f"bytes_out={rep.bytes_out} scrubbed={rep.scrub_counts}"]
    lines += [f"  binary, name size and hash only: {Path(p).name}" for p in rep.skipped_binary]
    arch_root.mkdir(parents=True, exist_ok=True)
    with open(arch_root / "archive.log", "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
