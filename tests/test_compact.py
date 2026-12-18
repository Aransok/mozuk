"""F7: the PreCompact hook indexes the session, leaves a note and steers the summary; SessionStart after a compact
says so. No Ollama, no network."""
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from mozuk import compact, doctor, history_index, hook, report
from test_live import _cfg, _transcript

SID = "sess-f7-1"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return tmp_path


def _on(data):
    return {**_cfg(data), "f7": {"enabled": True}}


def _evt(path, **kw):
    return io.StringIO(json.dumps({"session_id": SID, "transcript_path": str(path), "cwd": "/w/proj",
                                   "hook_event_name": "PreCompact", "trigger": "auto", **kw}))


def _turns(env):
    return _transcript(env, ("user", "merge feat/f4 into next and run the wombat suite"),
                       ("assistant", "merged; wombat suite 1287 passed"),
                       ("user", "now push next and start the platypus importer"))


def test_off_by_default_prints_nothing_and_writes_nothing(env, capsys):
    data = env / "data"
    assert compact.pre_compact(_evt(_turns(env)), cfg=_cfg(data)) == 0
    assert capsys.readouterr().out == ""
    assert not (data / "f7").exists()
    assert not history_index.index_file(data).exists()


def test_indexes_the_session_now_and_keeps_the_last_request(env, capsys):
    data = env / "data"
    assert compact.pre_compact(_evt(_turns(env)), cfg=_on(data)) == 0
    assert capsys.readouterr().out.strip() == compact.KEEP
    hits = history_index.search(_cfg(data), "wombat", mode="keyword", include_old=True, skip=[])[0]
    assert hits, "turns before the compact must be searchable at once"
    note = json.loads(compact.note_path(data, SID).read_text())
    assert note["trigger"] == "auto" and note["indexed"] == 3
    assert "platypus importer" in note["last_task"]


def test_summary_line_is_short(env):
    assert len(compact.KEEP.encode()) < 300


def test_never_blocks_on_bad_input(env, capsys):
    data = env / "data"
    for raw in ("", "not json", "[1,2]", json.dumps({"session_id": "../../etc", "transcript_path": "/nope"})):
        assert compact.pre_compact(io.StringIO(raw), cfg=_on(data)) == 0
    out = capsys.readouterr().out
    assert out.count(compact.KEEP) == 4
    assert not (data / "f7").exists()  # no note for an invalid session id or a missing transcript


def test_archive_lock_skips_indexing_but_still_writes_note(env):
    data = env / "data"
    lock = hook.lock_path(data)
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{os.getpid()} {time.time()}")
    assert compact.pre_compact(_evt(_turns(env)), cfg=_on(data)) == 0
    assert json.loads(compact.note_path(data, SID).read_text())["indexed"] is None


def test_after_line_only_after_a_compact_of_this_session(env):
    data = env / "data"
    compact.pre_compact(_evt(_turns(env)), cfg=_on(data))
    line = compact.after_line(_on(data), {"source": "compact", "session_id": SID})
    assert line.startswith("mozuk: this session was compacted at") and "platypus importer" in line
    assert len(line) <= compact.MAX_LINE
    assert compact.after_line(_on(data), {"source": "startup", "session_id": SID}) is None
    assert compact.after_line(_on(data), {"source": "compact", "session_id": "other"}) is None
    assert compact.after_line(_cfg(data), {"source": "compact", "session_id": SID}) is None  # F7 off


def test_session_start_prints_the_after_line_framed(env, monkeypatch, capsys):
    data = env / "data"
    (env / "on.toml").write_text("[f7]\nenabled = true\n")
    monkeypatch.setenv("MOZUK_CONFIG", str(env / "on.toml"))
    from mozuk.config import load_config
    cfg = load_config()
    compact.pre_compact(_evt(_turns(env)), cfg=cfg)
    capsys.readouterr()
    monkeypatch.setattr(hook.subprocess, "Popen", lambda *a, **k: type("P", (), {"pid": os.getpid()})())
    assert hook.session_start(io.StringIO(json.dumps({"source": "compact", "session_id": SID}))) == 0
    out = capsys.readouterr().out
    assert "this session was compacted" in out and "mozuk-past-data" in out
    assert Path(cfg["data_dir"]) == data


def test_counted_in_report(env):
    data = env / "data"
    compact.pre_compact(_evt(_turns(env)), cfg=_on(data))
    kinds = [json.loads(x)["kind"] for x in report.events_path(data).read_text().splitlines()]
    assert "f7_compact" in kinds
    assert "f7_compact" in report.KINDS


def test_doctor_row(env):
    data = env / "data"
    row = doctor._check_f7(_cfg(data), time.time())
    assert row.ok and row.detail.startswith("off, last compact caught: none yet")
    compact.pre_compact(_evt(_turns(env)), cfg=_on(data))
    row = doctor._check_f7(_on(data), time.time())
    assert row.name == "F7 compact handoff" and row.detail.startswith("on, last compact caught: 20")
    assert doctor._check_f7 in doctor.CHECKS


def test_hooks_json_registers_pre_compact():
    hooks = json.loads((Path(__file__).parents[1] / "plugin" / "hooks" / "hooks.json").read_text())["hooks"]
    cmds = [h["command"] for e in hooks["PreCompact"] for h in e["hooks"]]
    assert cmds == ["mozuk hook pre-compact"]
    assert "compact" in [e.get("matcher") for e in hooks["SessionStart"]]


def test_cli_hook_is_fast_and_exits_zero(env):
    t = _turns(env)
    start = time.time()
    r = subprocess.run([sys.executable, "-m", "mozuk.cli", "hook", "pre-compact"], input=_evt(t).getvalue(),
                       capture_output=True, text=True, timeout=30, env={**os.environ, "MOZUK_NO_REPORT": "1"})
    assert r.returncode == 0 and r.stdout == ""  # F7 off by default: silent
    assert time.time() - start < 2
