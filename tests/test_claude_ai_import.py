"""R17: claude.ai export import. Synthetic zips only; secrets are built at runtime."""
import io
import json
import zipfile
from types import SimpleNamespace

import pytest
import zstandard

from mozuk import claude_ai
from mozuk.archive import CrashInjected, archive_tree
from mozuk.cli import main
from mozuk.hook import lock_path

PRIVATE = ("Zebra title", "zebra body", "zebra-person", "zebra-file")


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    monkeypatch.setenv("MOZUK_DATA", str(d))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    return d


@pytest.fixture
def secrets(tmp_path, plant_secrets):
    dummy = SimpleNamespace(sid="s", main=tmp_path / "dummy.jsonl")
    return [v for _, v, _ in plant_secrets(dummy, 10, files=[dummy.main])]


def msg(i, text="zebra body", day="2026-02-01", **extra):
    return {"uuid": f"msg-{i}", "sender": "human", "text": text, "content": [{"type": "text", "text": text}],
            "created_at": f"{day}T10:00:00Z", "attachments": [], "files": [], **extra}


def conv(i, messages, **extra):
    return {"uuid": f"conv-{i}", "name": "Zebra title", "created_at": "2026-02-01T09:00:00Z",
            "updated_at": "2026-02-01T09:00:00Z", "account": {"full_name": "zebra-person"},
            "chat_messages": messages, **extra}


def make_zip(path, members):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, obj in members.items():
            z.writestr(name, obj if isinstance(obj, (str, bytes)) else json.dumps(obj))
    return str(path)


def export(tmp_path, convs, name="export.zip"):
    return make_zip(tmp_path / name, {"conversations.json": convs, "users.json": [{"uuid": "u"}]})


def archive_file(data):
    return data / "archive" / "claude-ai" / "records.jsonl.zst"


def records(data):
    raw = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(archive_file(data).read_bytes()),
                                                     read_across_frames=True).read()
    return [json.loads(x) for x in raw.decode("utf-8").splitlines()]


def two_convs():
    return [conv(1, [msg(1, day="2026-02-03"), msg(2)]), conv(2, [msg(3, day="2026-03-09")])]


def test_no_planted_secret_survives_in_any_field(data, tmp_path, secrets, capsys):
    s = secrets
    c = conv(1, [msg(1, "text " + s[0], attachments=[{"file_name": s[1] + " zebra-file", "extracted_content": "line\n" + s[2]}],
                     files=[{"file_name": s[3]}], content=[{"type": "tool_use", "input": {"deep": [s[4]]}}]),
                 msg(2, "zebra body", unknown_field={s[5]: s[6]})],
             name="Zebra title " + s[7], summary=s[8], mystery={"x": s[9]})
    assert main(["import-claude-ai", export(tmp_path, [c])]) == 0
    recs = records(data)
    text = json.dumps(recs, ensure_ascii=False)
    for v in s:
        assert v not in text and json.dumps(v)[1:-1] not in text
    assert "[SECRET:" in text
    for p in data.rglob("*"):
        if p.is_file():
            assert not any(v.encode() in p.read_bytes() for v in s)
    assert recs and all(r["source"] == "claude-ai" for r in recs)
    assert "unknown_field" in recs[1]["message"] and "mystery" in recs[0]["conversation"]
    out = "".join(capsys.readouterr())
    assert not any(x in out for x in (*PRIVATE, *s))


def test_key_named_secret_in_unknown_field(data, tmp_path):
    value = "Q7" * 12
    assert main(["import-claude-ai", export(tmp_path, [conv(1, [msg(1, api_token=value)])])]) == 0
    assert value not in json.dumps(records(data))


def test_counts_dates_and_no_content_printed(data, tmp_path, capsys):
    assert main(["import-claude-ai", export(tmp_path, two_convs())]) == 0
    out, err = capsys.readouterr()
    assert "conversations=2 messages=3 new=3 dates=2026-02-01..2026-03-09" in out
    assert not any(x in out + err for x in PRIVATE)
    assert not lock_path(data).exists()


def test_same_zip_twice_changes_nothing_then_one_extra_message_adds_one(data, tmp_path, capsys):
    convs = two_convs()
    path = export(tmp_path, convs)
    assert main(["import-claude-ai", path]) == 0
    before = archive_file(data).read_bytes()
    capsys.readouterr()
    assert main(["import-claude-ai", path]) == 0
    assert "new=0" in capsys.readouterr().out
    assert archive_file(data).read_bytes() == before

    convs[0]["chat_messages"].append(msg(4))
    convs[0]["updated_at"] = "2026-04-01T00:00:00Z"
    assert main(["import-claude-ai", export(tmp_path, convs, "newer.zip")]) == 0
    assert "new=1" in capsys.readouterr().out
    assert archive_file(data).read_bytes().startswith(before)  # append-only
    recs = records(data)
    assert len(recs) == 4 and recs[-1]["message"]["uuid"] == "msg-4"


def test_older_export_never_removes(data, tmp_path):
    assert main(["import-claude-ai", export(tmp_path, two_convs())]) == 0
    assert main(["import-claude-ai", export(tmp_path, [conv(1, [msg(1)])], "small.zip")]) == 0
    assert len(records(data)) == 3


def test_several_parts_any_json_name_and_empty_conversation(data, tmp_path, capsys):
    a = make_zip(tmp_path / "conversations-000.zip", {"part/x.json": [conv(1, [msg(1)])], "img.png": b"\x89"})
    b = make_zip(tmp_path / "conversations-001.zip", {"one.json": conv(2, [])})
    assert main(["import-claude-ai", a, b]) == 0
    assert "conversations=2 messages=1 new=2" in capsys.readouterr().out
    assert [r["type"] for r in records(data)] == ["message", "conversation"]


@pytest.mark.parametrize("kind", ["not-zip", "truncated", "bad-crc", "bad-json", "missing", "bad-second-part"])
def test_corrupt_input_refused_and_nothing_archived(data, tmp_path, capsys, kind):
    good = export(tmp_path, two_convs(), "good.zip")
    bad = tmp_path / "bad.zip"
    paths = [str(bad)]
    if kind == "not-zip":
        bad.write_text("zebra body, not a zip")
    elif kind == "truncated":
        bad.write_bytes(open(good, "rb").read()[:-30])
    elif kind == "bad-crc":
        with zipfile.ZipFile(bad, "w") as z:  # stored, so a flipped byte only breaks the checksum
            z.writestr("conversations.json", json.dumps(two_convs()))
        bad.write_bytes(bad.read_bytes().replace(b"zebra body", b"zebra bodz", 1))
    elif kind == "bad-json":
        make_zip(bad, {"conversations.json": '[{"name": "Zebra title"'})
    elif kind == "bad-second-part":
        bad.write_text("x")
        paths = [good, str(bad)]
    assert main(["import-claude-ai", *paths]) == 1
    assert not list(data.rglob("*.zst"))
    out, err = capsys.readouterr()
    assert "nothing archived" in err and not any(x in out + err for x in PRIVATE)


def test_unknown_layout_lists_key_names_only(data, tmp_path, capsys):
    path = make_zip(tmp_path / "e.zip", {"zebra-file.json": {"threads": ["zebra body"], "owner": "zebra-person"}})
    assert main(["import-claude-ai", path]) == 1
    out, err = capsys.readouterr()
    assert "'owner', 'threads'" in err and not any(x in out + err for x in PRIVATE)
    assert not list(data.rglob("*.zst"))


@pytest.mark.parametrize("cap", ["MAX_MEMBER", "MAX_TOTAL", "MAX_MEMBERS"])
def test_size_caps(data, tmp_path, monkeypatch, capsys, cap):
    monkeypatch.setattr(claude_ai, cap, 1)
    assert main(["import-claude-ai", export(tmp_path, two_convs())]) == 1
    assert "too large" in capsys.readouterr().err and not list(data.rglob("*.zst"))


def test_traversal_member_names_write_nothing_outside(data, tmp_path):
    path = make_zip(tmp_path / "e.zip", {"../../escape.json": [conv(1, [msg(1)])]})
    assert main(["import-claude-ai", path]) == 0
    assert not list(tmp_path.parent.rglob("escape.json"))
    assert len(records(data)) == 1


def test_live_archive_lock_refuses(data, tmp_path):
    import os
    import time
    lock = lock_path(data)
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{os.getpid()} {time.time()}")
    assert main(["import-claude-ai", export(tmp_path, two_convs())]) == 1
    assert lock.exists() and not archive_file(data).exists()


@pytest.mark.parametrize("point", ["mid_frame", "after_write", "after_fsync"])
def test_crash_then_rerun_has_each_record_once(data, tmp_path, monkeypatch, point):
    assert main(["import-claude-ai", export(tmp_path, [conv(1, [msg(1)])], "first.zip")]) == 0
    path = export(tmp_path, two_convs())
    monkeypatch.setenv("MOZUK_CRASH_AT", point)
    with pytest.raises(CrashInjected):
        main(["import-claude-ai", path])
    monkeypatch.delenv("MOZUK_CRASH_AT")
    assert main(["import-claude-ai", path]) == 0
    assert sorted(r["message"]["uuid"] for r in records(data)) == ["msg-1", "msg-2", "msg-3"]


def test_transcript_archive_still_runs_after_import(data, tmp_path, projects_tree):
    assert main(["import-claude-ai", export(tmp_path, two_convs())]) == 0
    before = archive_file(data).read_bytes()
    assert archive_tree(projects_tree.root, data).files_new == len(projects_tree.files)
    assert archive_file(data).read_bytes() == before
