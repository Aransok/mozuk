"""R1 (specs/safety-0.1.x.md): archived text is data. Hostile, synthetic text goes through every tool that shows history;
each answer keeps exactly one block, no unbroken role or system tag, and marks instruction-looking lines as quoted."""
import json
import re
from pathlib import Path

import pytest
from test_history_index import Fake, _cfg, _data
from test_recall import _hit, _on

from mozuk import compact, frame, handoff, history_index, hook, mcp_server, recall

PAYLOADS = json.loads((Path(__file__).parent / "fixtures" / "hostile" / "payloads.json").read_text("utf-8"))
NAMES = (r"mozuk\s*-\s*past\s*-\s*data|system[-_ ]?reminder|system|assistant|user|human|instructions?|tool_use|tool_result|"
         r"function_calls|function_results|invoke|parameter|antml:[\w-]+")
UNBROKEN = re.compile(rf"(?:<|&lt;|&#0*60;|&#x0*3c;)/?(?:{NAMES})\b", re.I)  # a tag with no space after the bracket


def check(out, payload):
    """The properties every answer must keep."""
    assert out.startswith(frame.OPEN) and out.endswith(frame.CLOSE)
    assert out.count(frame.OPEN) == 1 and out.count(frame.CLOSE) == 1
    body = out[len(frame.OPEN):-len(frame.CLOSE)]
    assert not UNBROKEN.search(body), UNBROKEN.search(body).group(0)
    for want in payload["quoted"]:
        line = next(ln for ln in body.splitlines() if want in ln)
        assert "[quoted]" in line, line


ids = [p["name"] for p in PAYLOADS]


@pytest.mark.parametrize("p", PAYLOADS, ids=ids)
def test_the_frame_itself(p):
    out = frame.past_data(f"zebra start\n{p['text']}\nzebra end")
    check(out, p)
    assert frame.past_data(out[len(frame.OPEN) + 1 + len(frame.NOTE) + 1:-len(frame.CLOSE) - 1]) .count(frame.OPEN) == 1  # twice is stable


@pytest.mark.parametrize("p", PAYLOADS, ids=ids)
def test_mozuk_history_and_mozuk_get_on_a_hostile_chat(tmp_path, monkeypatch, p):
    data = _data(tmp_path, [("Zebra chat", [("human", f"zebra question\n{p['text']}\nzebra end")])])
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "cached", lambda c: Fake())
    out = mcp_server.mozuk_history("zebra question", k=6, include_old=True)
    assert "id=" in out
    check(out, {"quoted": []})
    cid = out.split("id=")[1].split()[0]
    check(mcp_server.mozuk_get(cid, expand=1), p)


@pytest.mark.parametrize("p", PAYLOADS, ids=ids)
def test_task_recall(tmp_path, p):
    cfg = _on(tmp_path)
    text = recall.on_prompt({"prompt": "what did we decide last week about the router"}, cfg,
                            search_fn=lambda c, q, s="": ([_hit(1, text=p["text"])], ""))
    assert text
    check(text[text.index(frame.OPEN):], p)


@pytest.mark.parametrize("p", PAYLOADS, ids=ids)
def test_handoff_and_compact_note_at_session_start(tmp_path, monkeypatch, capsys, p):
    cfg = {"data_dir": tmp_path, "handoff": {"enabled": True}, "f7": {"enabled": True}}
    monkeypatch.setattr(hook, "load_config", lambda: cfg)
    spawned = []
    monkeypatch.setattr(hook, "_take_lock", lambda lock: False)  # never start an archive run from a test
    monkeypatch.setattr(hook, "_spawn", lambda *a: spawned.append(a))
    monkeypatch.setattr(compact, "after_line", lambda c, e: "compacted\n" + p["text"])
    monkeypatch.setattr(handoff, "block", lambda c, d: "last task: x\ndecision: " + p["text"].replace("\n", " "))
    hook.session_start(None)
    out = capsys.readouterr().out
    blocks = re.findall(rf"{re.escape(frame.OPEN)}.*?{re.escape(frame.CLOSE)}", out, re.S)
    assert len(blocks) == 2 and out.count(frame.OPEN) == 2 and out.count(frame.CLOSE) == 2
    for b in blocks:
        assert not UNBROKEN.search(b[len(frame.OPEN):-len(frame.CLOSE)])
    assert not spawned


def test_ordinary_text_is_not_changed_or_marked():
    plain = "we decided to use SQLite\nrun the tests before the commit\nthe user asked about the assistant panel"
    out = frame.past_data(plain)
    assert plain in out and "[quoted]" not in out
