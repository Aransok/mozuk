"""The local search trace: one JSON line per call, counts and path only, never the query; rotation; off switch."""
import json

from test_history_decisions import Q, _cfg
from test_history_index import Fake
from mozuk import history_index, mcp_server, search_trace


def _lines(cfg):
    return [json.loads(x) for x in search_trace.trace_path(cfg["data_dir"]).read_text("utf-8").splitlines()]


def test_each_call_appends_one_line_without_the_query(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "cached", lambda c: Fake())
    mcp_server.mozuk_history(Q)
    mcp_server.mozuk_history("router hook settings json", project="chat")
    mcp_server.mozuk_decisions("router hook")
    rows = _lines(cfg)
    assert [r["tool"] for r in rows] == ["mozuk_history", "mozuk_history", "mozuk_decisions"]
    assert rows[0]["path"] == "stance" and rows[0]["results"] > 0 and rows[0]["contradiction"] is True
    assert rows[1]["path"] == "search" and rows[1]["filters"] == ["project"] and rows[1]["budget"] == 1500
    assert rows[2]["path"] == "history_fallback"
    assert all(r["secs"] >= 0 and r["tokens"] > 0 and "ts" in r for r in rows)
    raw = search_trace.trace_path(cfg["data_dir"]).read_text("utf-8")
    assert "router" not in raw and "settings" not in raw and "approved" not in raw  # no query or result text


def test_rotation_keeps_three_old_files(tmp_path, monkeypatch):
    cfg = {"data_dir": tmp_path}
    monkeypatch.setattr(search_trace, "MAX_BYTES", 50)
    for i in range(30):
        search_trace.record(cfg, tool="t", n=i)
    p = search_trace.trace_path(tmp_path)
    assert sorted(x.name for x in p.parent.iterdir()) == ["search-trace.jsonl", "search-trace.jsonl.1",
                                                          "search-trace.jsonl.2", "search-trace.jsonl.3"]
    assert json.loads(p.read_text("utf-8").splitlines()[-1])["n"] == 29


def test_off_switch_and_a_broken_log_never_break_a_search(tmp_path):
    search_trace.record({"data_dir": tmp_path, "history": {"trace": False}}, tool="t")
    assert not search_trace.trace_path(tmp_path).exists()
    (tmp_path / "logs").write_text("a file where the folder should be")
    search_trace.record({"data_dir": tmp_path}, tool="t")  # cannot write: no error
