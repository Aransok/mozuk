"""Keyed secret markers and mozuk migrate-markers (0.1 security fix). Fake keyring, temp data dirs only."""
import hashlib
import json
import sqlite3
import sys
import time

import pytest
import zstandard

from mozuk import markers
from mozuk.scrub import scrub_text

MK = "[SEC" + "RET"  # split: a secret scanner reads the literal as a key
FAKE = "sk-" + "ant-api03-" + "Q" * 40


class FakeKeyring:
    def __init__(self, broken=False):
        self.store, self.broken = {}, broken

    def get_password(self, s, n):
        if self.broken:
            raise RuntimeError("no backend")
        return self.store.get((s, n))

    def set_password(self, s, n, v):
        if self.broken:
            raise RuntimeError("no backend")
        self.store[(s, n)] = v

    def delete_password(self, s, n):
        self.store.pop((s, n), None)


@pytest.fixture
def fake_keyring(monkeypatch):
    kr = FakeKeyring()
    monkeypatch.setitem(sys.modules, "keyring", kr)
    return kr


def real_key(monkeypatch, tmp_path):
    """Undo the suite-wide fixed key: markers read the (fake) keyring and the temp data dir."""
    monkeypatch.setattr(markers, "current_key", markers.current_key.__wrapped__ if hasattr(markers.current_key, "__wrapped__") else markers.current_key)
    monkeypatch.setattr(markers, "_data_dir", lambda: tmp_path)


def test_same_value_same_marker_and_never_the_plain_hash():
    a, b = scrub_text(f"key {FAKE}")[0], scrub_text(f"again {FAKE}")[0]
    ma, mb = a.split()[-1], b.split()[-1]
    assert ma == mb and ma.startswith(MK + ":")
    plain = hashlib.sha256(FAKE.encode()).hexdigest()[:8]
    assert plain not in ma
    assert ma.endswith(markers.keyed(b"\x01" * 32, FAKE) + "]")


def test_no_keyring_and_no_key_file_gives_no_hash_never_plain(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "keyring", FakeKeyring(broken=True))
    monkeypatch.setattr(markers, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(markers, "current_key", lambda: markers._get(markers.KEY_NAME, tmp_path))
    out = scrub_text(f"key {FAKE}")[0]
    assert FAKE not in out and out.endswith(":00000000]")
    assert hashlib.sha256(FAKE.encode()).hexdigest()[:8] not in out


def test_key_file_fallback_is_user_only(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "keyring", FakeKeyring(broken=True))
    calls = []
    monkeypatch.setattr(markers.subprocess, "run", lambda *a, **k: calls.append(a[0]))
    assert markers._put(markers.KEY_NAME, b"\x02" * 32, tmp_path) == "key file"
    assert markers._get(markers.KEY_NAME, tmp_path) == b"\x02" * 32
    if sys.platform == "win32":
        assert calls and calls[0][0] == "icacls" and "/inheritance:r" in calls[0]
    else:
        assert (markers.key_file(tmp_path).stat().st_mode & 0o777) == 0o600


def old(value):
    return f"{MK}:openai:{hashlib.sha256(value.encode()).hexdigest()[:8]}]"


@pytest.fixture
def data(tmp_path):
    """A data dir with old markers in an archive file, the history index (chunk + contentless FTS), a JSON file and a
    00000000 marker that must stay."""
    d = tmp_path / "data"
    (d / "archive" / "2026" / "01").mkdir(parents=True)
    from mozuk.archive import ensure_schema
    from mozuk.index_db import open_index
    conn = open_index(d)
    ensure_schema(conn)
    rel = "2026/01/s.jsonl.zst"
    body = (json.dumps({"t": "a " + old("v1")}) + "\n" + json.dumps({"t": f"none {MK}:generic:00000000]"}) + "\n").encode()
    frame = zstandard.ZstdCompressor().compress(body)
    (d / "archive" / rel).write_bytes(frame)
    conn.execute("INSERT INTO file VALUES(?,?,?,?,?,0,0,'',0,1)", ("src", "s", "p", rel, "code"))
    conn.execute("UPDATE file SET archive_bytes=? WHERE archive_path=?", (len(frame), rel))
    conn.commit()
    conn.close()
    (d / "history").mkdir()
    h = sqlite3.connect(d / "history" / "index.sqlite")
    h.executescript("CREATE TABLE chunk(id TEXT, text TEXT, project TEXT);"
                    "CREATE VIRTUAL TABLE chunk_fts USING fts5(text, project, content='', tokenize='unicode61');")
    h.execute("INSERT INTO chunk(rowid, id, text, project) VALUES(1, 'c1', ?, 'p')", ("use " + old("v2"),))
    h.execute("INSERT INTO chunk_fts(rowid, text, project) VALUES(1, ?, 'p')", ("use " + old("v2"),))
    h.commit()
    h.close()
    (d / "eval").mkdir()
    (d / "eval" / "x.json").write_text(json.dumps({"q": old("v3")}), encoding="utf-8")
    return d


def test_dry_run_counts_and_writes_nothing(data, fake_keyring):
    before = {p: p.read_bytes() for p in data.rglob("*") if p.is_file()}
    rep = markers.migrate({"data_dir": data}, apply=False)
    assert (rep["markers"], rep["by_kind"]["zst"], rep["by_kind"]["db"], rep["by_kind"]["file"]) == (3, [1, 1], [1, 1], [1, 1])
    assert {p: p.read_bytes() for p in data.rglob("*") if p.is_file()} == before
    assert fake_keyring.store == {}


def test_apply_snapshots_first_rewrites_everything_and_is_idempotent(data, fake_keyring):
    order = []
    rep = markers.migrate({"data_dir": data}, apply=True, snapshot=lambda: order.append("snap") or 0)
    assert order == ["snap"] and rep["markers"] == 3 and rep["changed"] == 3
    key = bytes.fromhex(fake_keyring.store[("mozuk", "marker-key")])
    assert ("mozuk", "marker-key-pending") not in fake_keyring.store
    from mozuk.rescrub import _read
    arch = _read(data / "archive" / "2026" / "01" / "s.jsonl.zst")
    old_hash = hashlib.sha256(b"v1").hexdigest()[:8]
    assert old_hash.encode() not in arch and markers.keyed(key, old_hash).encode() in arch
    assert f"{MK}:generic:00000000]".encode() in arch  # written without a key: left alone
    h = sqlite3.connect(data / "history" / "index.sqlite")
    v2 = hashlib.sha256(b"v2").hexdigest()[:8]
    assert h.execute("SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH ?", (f'"{v2}"',)).fetchone()[0] == 0
    assert h.execute("SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH ?",
                     (f'"{markers.keyed(key, v2)}"',)).fetchone()[0] == 1
    assert v2.encode() not in (data / "history" / "index.sqlite").read_bytes()  # secure_delete + optimize + vacuum
    assert hashlib.sha256(b"v3").hexdigest()[:8] not in (data / "eval" / "x.json").read_text()
    from mozuk.index_db import open_index
    c = open_index(data)
    assert c.execute("SELECT archive_bytes FROM file").fetchone()[0] == (data / "archive" / "2026" / "01" / "s.jsonl.zst").stat().st_size
    c.close()
    again = markers.migrate({"data_dir": data}, apply=True, snapshot=lambda: pytest.fail("second snapshot"))
    assert again["done_before"] and again["changed"] == 0


def test_failed_snapshot_changes_nothing(data, fake_keyring):
    before = {p: p.read_bytes() for p in data.rglob("*") if p.is_file()}
    with pytest.raises(RuntimeError, match="snapshot failed"):
        markers.migrate({"data_dir": data}, apply=True, snapshot=lambda: 1)
    assert {p: p.read_bytes() for p in data.rglob("*") if p.is_file()} == before


def test_a_stopped_run_resumes_with_the_same_key(data, fake_keyring, monkeypatch):
    real = markers._file
    monkeypatch.setattr(markers, "_file", lambda *a: (_ for _ in ()).throw(OSError("stop")))
    with pytest.raises(OSError):
        markers.migrate({"data_dir": data}, apply=True, snapshot=lambda: 0)
    pending = fake_keyring.store[("mozuk", "marker-key-pending")]
    assert ("mozuk", "marker-key") not in fake_keyring.store  # not active until the end
    monkeypatch.setattr(markers, "_file", real)
    rep = markers.migrate({"data_dir": data}, apply=True, snapshot=lambda: 0)
    assert fake_keyring.store[("mozuk", "marker-key")] == pending and rep["changed"] == 2  # the JSON file and the index
    from mozuk.rescrub import _read
    old_hash = hashlib.sha256(b"v1").hexdigest()[:8]  # the archive was done in the first run: rewritten once, not twice
    assert markers.keyed(bytes.fromhex(pending), old_hash).encode() in _read(data / "archive" / "2026" / "01" / "s.jsonl.zst")


def test_fresh_install_gets_an_active_key_old_data_does_not(tmp_path, fake_keyring, data):
    fresh = tmp_path / "fresh"
    assert markers.ensure_fresh_key(fresh) == "keyring"
    fake_keyring.store.clear()
    assert markers.ensure_fresh_key(data) is None and fake_keyring.store == {}


def test_cli_dry_run_output(data, fake_keyring, monkeypatch, capsys):
    monkeypatch.setenv("MOZUK_DATA", str(data))
    from mozuk.cli import main
    assert main(["migrate-markers"]) == 0
    out = capsys.readouterr().out
    assert "dry run, nothing written" in out and "3 markers to rewrite" in out and "never pruned" in out


def test_apply_holds_the_archive_lock_and_refuses_when_it_is_held(data, fake_keyring):
    from mozuk.hook import _take_lock, lock_path
    seen = []
    orig = markers._zst

    def spy(*a):
        seen.append(lock_path(data).exists())  # the lock file is there while the files are rewritten
        return orig(*a)
    markers._zst, held = spy, lock_path(data)
    try:
        markers.migrate({"data_dir": data}, apply=True, snapshot=lambda: 0)
    finally:
        markers._zst = orig
    assert seen == [True] and not held.exists()  # taken for the run, released after
    assert _take_lock(held) is True
    held.write_text(f"{__import__('os').getpid()} {__import__('time').time()}")
    # a second run on a fresh copy of the state would be refused while another process holds the lock
    st = data / markers.STATE
    st.unlink()
    with pytest.raises(RuntimeError, match="archive run is in progress"):
        markers.migrate({"data_dir": data}, apply=True, snapshot=lambda: 0)


def test_verify_reports_state_key_query_doctor_and_snapshot(data, fake_keyring, monkeypatch, capsys):
    cfg = {"data_dir": data, "backup_repo": str(data.parent / "repo")}
    markers.migrate(cfg, apply=True, snapshot=lambda: 0)
    st = json.loads((data / markers.STATE).read_text())
    assert st["changed_files"] == 3 and st["markers"] == 3  # the archive file, the index and the JSON file
    from mozuk import backup, history_index
    monkeypatch.setattr(history_index, "search", lambda cfg, q, k=3: ([{"id": "x"}], ""))
    monkeypatch.setattr(backup, "find_restic", lambda: "restic")
    monkeypatch.setattr(markers, "current_key", lambda: b"k" * 32)
    done = type("P", (), {"returncode": 0, "stdout": json.dumps([{"short_id": "ab12cd34", "time": "2026-12-15T10:00:00Z"}])})
    monkeypatch.setattr("subprocess.run", lambda *a, **k: done)
    assert markers.run_verify(cfg) == 0
    out = capsys.readouterr().out
    assert "3 files migrated" in out and "1 hits" in out and "doctor, markers:    OK" in out and "ab12cd34" in out
    assert out.strip().endswith("all OK")


def test_a_keyring_that_never_answers_falls_back_to_the_key_file(tmp_path, monkeypatch):
    """A locked macOS Keychain waits for a click that never comes; Mozuk must not wait with it (macOS CI hang, 2026-12-18)."""
    import threading
    stuck = threading.Event()

    class Stuck:
        def get_password(self, *a):
            stuck.wait(30)

        set_password = delete_password = get_password

    monkeypatch.setitem(sys.modules, "keyring", Stuck())
    monkeypatch.setattr(markers, "KEYRING_WAIT", 0.2)
    t0 = time.monotonic()
    assert markers.ensure_fresh_key(tmp_path) == "key file"
    assert markers._get(markers.KEY_NAME, tmp_path) is not None
    assert time.monotonic() - t0 < 5
    stuck.set()
