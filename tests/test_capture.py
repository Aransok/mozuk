"""Capture extension host and ingest (specs/capture-extension.md C3 to C7, C10). Synthetic chats only; secrets are built
at runtime. Never the real config: MOZUK_CONFIG points at a temp file, MOZUK_DATA at a temp folder."""
import csv
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from mozuk import capture, history
from mozuk.capture import host, install, store
from mozuk.cli import main
from mozuk.config import load_config
from mozuk.forge.parse import _read
from mozuk.history_index import open_db

ROOT = Path(__file__).resolve().parents[1]
CHAT = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
OTHER = "99999999-8888-4777-8666-555555555555"
PRIVATE = "zebra private words"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    cfg_file = tmp_path / "c.toml"  # never the user's real config
    cfg_file.write_text("[history.sources]\ncode = false\ncommit = false\nrules = false\n", "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg_file))
    return load_config()


def cap(chat_id=CHAT, texts=("zebra question one", "zebra answer one"), title="Zebra garden planner", count=None,
        start=0, **chat):
    msgs = [{"index": start + i, "role": "user" if (start + i) % 2 == 0 else "assistant", "text": t, "time": None}
            for i, t in enumerate(texts)]
    return {"v": 1, "type": "capture", "chat": {"id": chat_id, "kind": "chat", "title": title, **chat},
            "count": count or start + len(texts), "messages": msgs}


def send(cfg, *msgs):
    """Frame the messages, run the host loop, return the replies."""
    stdin = io.BytesIO(b"".join(frame(m) for m in msgs))
    out = io.BytesIO()
    assert host.serve(cfg, stdin, out) == 0
    return replies(out.getvalue())


def frame(obj):
    data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    return struct.pack("<I", len(data)) + data


def replies(raw):
    out, buf = [], io.BytesIO(raw)
    while (head := buf.read(4)):
        (n,) = struct.unpack("<I", head)
        out.append(json.loads(buf.read(n)))
    return out


def archive_text(cfg, rel=capture.ARCHIVE_PATH):
    p = cfg["data_dir"] / "archive" / rel
    return "\n".join(_read(p)) if p.is_file() else ""


def review(cfg, rows):
    p = history.review_path(cfg["data_dir"])
    p.parent.mkdir(parents=True, exist_ok=True)
    cols = ["id", "title", "messages", "label", "names", "default", "override", "final"]
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows({c: r.get(c, "") for c in cols} for r in rows)


def chunks(cfg):
    return list(history.all_chunks(cfg))


def export_zip(tmp_path, chat_id, texts, updated, name="export.zip"):
    msgs = [{"uuid": f"m-{chat_id[:4]}-{i}", "sender": "human" if i % 2 == 0 else "assistant", "text": t,
             "content": [{"type": "text", "text": t}], "created_at": "2026-01-01T10:00:00Z"} for i, t in enumerate(texts)]
    conv = {"uuid": chat_id, "name": "Zebra garden planner", "created_at": "2026-01-01T09:00:00Z", "updated_at": updated,
            "chat_messages": msgs}
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("conversations.json", json.dumps([conv]))
    return str(path)


# ---- framing (Chrome native messaging: 4-byte little-endian length + UTF-8 JSON)

def test_frames_round_trip_and_ping(cfg):
    assert send(cfg, {"v": 1, "type": "ping"}, {"v": 1, "type": "ping"}) == [{"ok": True, "type": "ping"}] * 2
    out = io.BytesIO()
    host.write_frame(out, {"a": "ж"})
    raw = out.getvalue()
    assert struct.unpack("<I", raw[:4])[0] == len(raw) - 4 and json.loads(raw[4:]) == {"a": "ж"}


def test_truncated_input_ends_the_host(cfg):
    for raw in (b"\x05\x00", frame({"v": 1, "type": "ping"})[:-2]):
        out = io.BytesIO()
        assert host.serve(cfg, io.BytesIO(raw), out) == 1
        assert out.getvalue() == b""


def test_oversized_frame_is_skipped_unparsed_and_the_next_one_still_works(cfg, monkeypatch):
    big = json.dumps(cap(texts=[PRIVATE + " " + "z" * (host.MAX_FRAME + 10)])).encode()
    got = send(cfg, big, {"v": 1, "type": "ping"})
    assert got == [{"ok": False, "error": "oversize"}, {"ok": True, "type": "ping"}]
    assert not (cfg["data_dir"] / "archive" / capture.ARCHIVE_PATH).exists()
    log = (capture.state_dir(cfg["data_dir"]) / "host.log").read_text("utf-8")
    assert "rejected reason=oversize" in log and PRIVATE not in log


# ---- C10: only the exact message shape

def _bad():
    good = cap(texts=[PRIVATE])
    m = good["messages"][0]
    return {
        "json": b"{" + PRIVATE.encode(),
        "not-object": b"[1, 2]",
        "unknown-type": {"v": 1, "type": "exec", "code": PRIVATE},
        "keys": {**good, "extra": PRIVATE},
        "version-bool": {**good, "v": True},
        "version": {**good, "v": 2},
        "chat-id": {**good, "chat": {**good["chat"], "id": "../../" + PRIVATE}},
        "chat-keys": {**good, "chat": {**good["chat"], "url": PRIVATE}},
        "kind": {**good, "chat": {**good["chat"], "kind": "other"}},
        "title-long": {**good, "chat": {**good["chat"], "title": "t" * 301}},
        "count": {**good, "count": 0},
        "messages-empty": {**good, "messages": []},
        "message-keys": {**good, "messages": [{**m, "html": PRIVATE}]},
        "role": {**good, "messages": [{**m, "role": "system"}]},
        "index": {**good, "messages": [{**m, "index": 5}]},
        "text-empty": {**good, "messages": [{**m, "text": ""}]},
        "text-type": {**good, "messages": [{**m, "text": {"t": PRIVATE}}]},
        "time": {**good, "messages": [{**m, "time": PRIVATE}]},
        "forget-id": {"v": 1, "type": "forget", "chat_id": PRIVATE},
        "forget-keys": {"v": 1, "type": "forget", "chat_id": CHAT, "also": OTHER},
    }


@pytest.mark.parametrize("case", list(_bad()))
def test_malformed_message_is_rejected_and_logged_without_content(cfg, case):
    (reply,) = send(cfg, _bad()[case])
    assert reply["ok"] is False and reply["error"]
    assert not (cfg["data_dir"] / "archive" / capture.ARCHIVE_PATH).exists()
    assert not capture.blocked(cfg["data_dir"])
    log = (capture.state_dir(cfg["data_dir"]) / "host.log").read_text("utf-8")
    assert "rejected reason=" in log and PRIVATE not in log and "../" not in log


def test_text_over_the_cap_is_rejected(cfg, monkeypatch):
    monkeypatch.setattr(host, "MAX_TEXT", 10)
    assert send(cfg, cap(texts=["z" * 11]))[0] == {"ok": False, "error": "text"}


def test_page_text_is_never_run(cfg):
    """Text that looks like code or a command is stored as text and nothing else happens."""
    marker = cfg["data_dir"].parent / "ran"
    evil = f"__import__('pathlib').Path({str(marker)!r}).touch() $(touch {marker}) {{{{7*7}}}}"
    review(cfg, [{"id": CHAT, "label": "dev"}])
    assert send(cfg, cap(texts=[evil]))[0]["ok"] is True
    assert not marker.exists()
    assert any(evil in c.text for c in chunks(cfg))


# ---- C3 and C4: archive like an export, scrubbed first, then the chat review

def test_capture_writes_the_archive_and_is_idempotent(cfg):
    (r,) = send(cfg, cap(texts=["a1", "a2", "a3"]))
    assert r["ok"] and r["saved"] == 3
    text = archive_text(cfg)
    recs = [json.loads(x) for x in text.splitlines() if x]
    assert [x["message"]["text"] for x in recs] == ["a1", "a2", "a3"]
    assert {x["source"] for x in recs} == {"claude-ai"} and {x["origin"] for x in recs} == {"capture"}
    assert send(cfg, cap(texts=["a1", "a2", "a3"]))[0]["saved"] == 0
    assert archive_text(cfg) == text


def test_secrets_are_scrubbed_before_the_archive_write(cfg, tmp_path, plant_secrets):
    dummy = SimpleNamespace(sid="s", main=tmp_path / "dummy.jsonl")
    secrets = [v for _, v, _ in plant_secrets(dummy, 5, files=[dummy.main])]
    (r,) = send(cfg, cap(texts=["key " + s for s in secrets[:4]], title="title " + secrets[4]))
    assert r["ok"] and r["saved"] == 4
    assert "[SECRET:" in archive_text(cfg)
    for p in cfg["data_dir"].rglob("*"):
        if p.is_file():
            assert not any(s.encode() in p.read_bytes() for s in secrets), p.name


def test_unreviewed_captured_chat_stays_out_even_without_a_review_file(cfg):
    send(cfg, cap())
    assert history.read_review(cfg["data_dir"]) is None
    assert chunks(cfg) == []
    assert [t[2:] for t in history.titles(cfg["data_dir"], [])] == [("exclude", "unclassified")]


@pytest.mark.parametrize("label,kept", [("personal", False), ("health", False), ("unclassified", False),
                                        ("dev", True), ("work", True)])
def test_captured_chat_follows_the_chat_review(cfg, label, kept):
    send(cfg, cap())
    review(cfg, [{"id": CHAT, "title": "Zebra garden planner", "label": label}])
    got = chunks(cfg)
    assert bool(got) == kept
    if kept:
        assert {(c.source, c.doc_id, c.archive_path) for c in got} == {("claude-ai", CHAT, capture.ARCHIVE_PATH)}


def test_title_pattern_and_override_apply_to_captured_chats(cfg):
    send(cfg, cap(title="December money plan"))
    review(cfg, [{"id": CHAT, "title": "December money plan", "label": "dev"}])
    assert chunks(cfg) == []  # *money* is a default exclude pattern
    review(cfg, [{"id": CHAT, "title": "December money plan", "label": "personal", "override": "include"}])
    assert chunks(cfg)


def test_classify_adds_a_row_for_a_captured_chat(cfg):
    send(cfg, cap())
    reply = json.dumps([{"i": 1, "label": "personal", "names": []}])
    rows = history.classify(cfg, runner=lambda prompt: reply)
    assert [(r["id"], r["label"], r["final"]) for r in rows] == [(CHAT, "personal", "exclude")]
    assert chunks(cfg) == []


def test_host_indexes_a_reviewed_chat_at_once_and_keeps_an_unreviewed_one_out(cfg):
    open_db(cfg["data_dir"]).close()  # an index exists, as after the first sync
    review(cfg, [{"id": CHAT, "label": "dev"}, {"id": OTHER, "label": "personal"}])
    assert send(cfg, cap())[0]["indexed"] == 2
    assert send(cfg, cap(OTHER, texts=[PRIVATE]))[0]["indexed"] == 0
    conn = open_db(cfg["data_dir"])
    try:
        rows = conn.execute("SELECT doc_id, text FROM chunk").fetchall()
        assert {r["doc_id"] for r in rows} == {CHAT}
        assert conn.execute("SELECT COUNT(*) FROM chunk_fts WHERE chunk_fts MATCH 'zebra'").fetchone()[0] == 2
    finally:
        conn.close()
    # the same ids and hashes the daily sync gives: a sync changes nothing
    from mozuk.history_index import sync
    sync(cfg, min_free=1 << 62, free=lambda: 0)
    conn = open_db(cfg["data_dir"])
    try:
        assert sorted(r[0] for r in conn.execute("SELECT text FROM chunk")) == ["zebra answer one", "zebra question one"]
    finally:
        conn.close()


def test_edited_and_shortened_chat_keeps_the_newest_text(cfg):
    review(cfg, [{"id": CHAT, "label": "dev"}])
    send(cfg, cap(texts=["q1", "a1", "q2", "a2"]))
    send(cfg, cap(texts=["a1 edited"], start=1, count=2))  # the chat now shows two messages, the second edited
    assert sorted(c.text for c in chunks(cfg)) == ["a1 edited", "q1"]


# ---- C5: a later export of the same chat is the same document, newest wins

def test_capture_then_newer_export_gives_one_document_with_the_export_text(cfg, tmp_path):
    review(cfg, [{"id": CHAT, "label": "dev"}])
    send(cfg, cap(texts=["old captured question", "old captured answer"]))
    assert main(["import-claude-ai", export_zip(tmp_path, CHAT, ["exported question", "exported answer", "more"],
                                                "2099-01-01T00:00:00Z")]) == 0
    got = chunks(cfg)
    assert {(c.source, c.doc_id) for c in got} == {("claude-ai", CHAT)}
    assert sorted(c.text for c in got) == ["exported answer", "exported question", "more"]
    assert len(history.conv_index(cfg["data_dir"])) == 1


def test_older_export_then_newer_capture_keeps_the_capture(cfg, tmp_path):
    review(cfg, [{"id": CHAT, "label": "dev"}])
    assert main(["import-claude-ai", export_zip(tmp_path, CHAT, ["exported question"], "2026-01-01T09:00:00Z")]) == 0
    send(cfg, cap(texts=["captured question", "captured answer"]))
    got = chunks(cfg)
    assert {c.doc_id for c in got} == {CHAT}
    assert sorted(c.text for c in got) == ["captured answer", "captured question"]


# ---- C7: don't save

def test_dont_save_removes_the_chat_everywhere_and_blocks_it(cfg, tmp_path):
    open_db(cfg["data_dir"]).close()
    review(cfg, [{"id": CHAT, "label": "dev"}, {"id": OTHER, "label": "dev"}])
    send(cfg, cap(texts=[PRIVATE, "zebra answer"]), cap(OTHER, texts=["kept question"]))
    assert main(["import-claude-ai", export_zip(tmp_path, CHAT, [PRIVATE + " exported"], "2026-01-01T00:00:00Z")]) == 0
    assert PRIVATE in archive_text(cfg) and PRIVATE in archive_text(cfg, "claude-ai/records.jsonl.zst")

    (r,) = send(cfg, {"v": 1, "type": "forget", "chat_id": CHAT})
    assert r["ok"] and r["removed"] == 3 and r["index_rows"] == 2
    assert PRIVATE not in archive_text(cfg) and PRIVATE not in archive_text(cfg, "claude-ai/records.jsonl.zst")
    assert "kept question" in archive_text(cfg)
    assert CHAT in capture.blocked(cfg["data_dir"])
    assert [c.text for c in chunks(cfg)] == ["kept question"]
    conn = open_db(cfg["data_dir"])
    try:
        assert conn.execute("SELECT COUNT(*) FROM chunk WHERE doc_id=?", (CHAT,)).fetchone()[0] == 0
    finally:
        conn.close()

    assert send(cfg, cap(texts=[PRIVATE]))[0] == {"ok": False, "error": "blocked", "type": "capture"}
    assert main(["import-claude-ai", export_zip(tmp_path, CHAT, [PRIVATE + " again"], "2099-01-01T00:00:00Z", "b.zip")]) == 0
    assert PRIVATE not in archive_text(cfg, "claude-ai/records.jsonl.zst")
    assert CHAT not in history.conv_index(cfg["data_dir"])
    # the archive stays readable by the normal tools: every line is still JSON, line numbers kept
    assert all(json.loads(x) for x in archive_text(cfg).splitlines() if x)


def test_forget_with_a_stopped_swap_is_finished_by_recovery(cfg, monkeypatch):
    review(cfg, [{"id": CHAT, "label": "dev"}])
    send(cfg, cap(texts=[PRIVATE]), cap(OTHER, texts=["kept"]))
    monkeypatch.setenv("MOZUK_CRASH_AT", "forget_before_replace")
    from mozuk.archive import CrashInjected
    with pytest.raises(CrashInjected):
        store.forget(cfg, CHAT)
    monkeypatch.delenv("MOZUK_CRASH_AT")
    assert send(cfg, cap(OTHER, texts=["kept", "more"]))[0]["ok"]  # its _recover finishes the swap first
    assert PRIVATE not in archive_text(cfg) and "more" in archive_text(cfg)


def test_busy_archive_lock_answers_busy(cfg, monkeypatch):
    lock = cfg["data_dir"] / "archive" / "archive.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{os.getpid()} {time.time()}")  # a live lock, as an archive run holds it
    monkeypatch.setattr(store, "LOCK_TRIES", 1)
    assert send(cfg, cap())[0] == {"ok": False, "error": "busy", "type": "capture"}
    assert lock.exists()


# ---- install: writes files, prints the registry command, never writes the registry

def test_install_writes_manifest_and_prints_steps(cfg, capsys):
    assert main(["capture", "install"]) == 0
    out = capsys.readouterr().out
    m = json.loads((capture.state_dir(cfg["data_dir"]) / "com.mozuk.capture.json").read_text("utf-8"))
    assert m["name"] == "com.mozuk.capture" and m["type"] == "stdio"
    assert m["allowed_origins"] == [f"chrome-extension://{install.EXTENSION_ID}/"]
    assert Path(m["path"]).is_file() and "capture-host" in Path(m["path"]).read_text("utf-8")
    assert "Load unpacked" in out and str(install.extension_dir()) in out


def test_install_prints_the_windows_registry_command(tmp_path):
    manifest, launcher = install.write_files(tmp_path, windows=True)
    assert launcher.name.endswith(".cmd") and "%*" in launcher.read_text("utf-8")
    text = install.steps(manifest, windows=True)
    assert (f'reg add "HKCU\\Software\\Google\\Chrome\\NativeMessagingHosts\\com.mozuk.capture" /ve /t REG_SZ '
            f'/d "{manifest}" /f') in text


def test_install_code_never_touches_the_registry():
    src = (ROOT / "src" / "mozuk" / "capture" / "install.py").read_text("utf-8")
    assert "winreg" not in src and "subprocess" not in src and "os.system" not in src


# ---- the extension's own tests (node) and a real round trip through the host process

NODE = shutil.which("node")
EXT_TESTS = sorted(str(p) for p in (ROOT / "tests" / "extension").glob("*.test.mjs"))


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_extension_node_tests_pass():
    r = subprocess.run([NODE, "--test", *EXT_TESTS], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_round_trip_fake_page_to_host_process_to_archive(cfg, tmp_path):
    """C3: the parser and capturer turn the saved fixture page into payloads; the real `mozuk capture-host` process
    (as Chrome starts it, with its extra arguments) writes them to the archive and answers OK."""
    r = subprocess.run([NODE, str(ROOT / "tests" / "extension" / "emit_payloads.mjs"), "chat-saved.html", "chat"],
                       capture_output=True, text=True, timeout=60)
    payloads = json.loads(r.stdout)
    assert [len(p["messages"]) for p in payloads] == [4]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.run([sys.executable, "-m", "mozuk", "capture-host", f"chrome-extension://{install.EXTENSION_ID}/",
                           "--parent-window=0"], input=b"".join(frame(p) for p in payloads), capture_output=True,
                          env=env, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode()[-2000:]
    assert replies(proc.stdout) == [{"ok": True, "saved": 4, "unchanged": 0, "too_slow": 0, "indexed": 0, "type": "capture"}]
    recs = [json.loads(x) for x in archive_text(cfg).splitlines() if x]
    assert [x["message"]["sender"] for x in recs] == ["human", "assistant", "human", "assistant"]
    assert recs[0]["message"]["created_at"] == "2026-11-30T09:15:00Z"
    assert recs[1]["message"]["text"].endswith("So 48 zebra plants in total.")
