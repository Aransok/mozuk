"""Automatic vs manual model switches; costs are hand-checked against prices.toml."""
import json
import sqlite3
from datetime import date

from mozuk.forge import report as R
from mozuk.forge import switches as S
from mozuk.forge import usage as U
from mozuk.forge.parse import SCHEMA, brain_path
from test_usage import msg, put

SID = "33333333-aaaa-bbbb-cccc-000000000001"
CMD = "<command-name>/model</command-name>\n<command-message>model</command-message>"
OPUS, SONNET, HAIKU = "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-4-5"


def at(minute, obj):
    return {**obj, "timestamp": f"2026-12-01T12:{minute:02d}:00.000Z"}


def user(minute, content, **extra):
    return at(minute, {"type": "user", "uuid": f"u{minute}", "message": {"content": content}, **extra})


def make(tmp_path):
    data = tmp_path / "data"
    main = [at(1, msg("a", "x", OPUS, out=1000)),
            at(2, msg("synth", "x", "<synthetic>")),  # between two opus messages: no switch
            at(3, msg("b", "x", OPUS, out=1000)),
            user(4, [{"type": "tool_result", "content": CMD}]),  # quoting the tag is not a command
            at(5, msg("c", "x", HAIKU, out=1000, w5=1000)),  # automatic
            user(6, CMD),
            at(7, msg("d", "x", SONNET, out=1000, w1h=1000))]  # manual
    put(data, f"{SID}/{SID}.jsonl.zst", main)
    put(data, f"{SID}/subagents/agent-a.jsonl.zst",
        [at(4, msg("sub", "x", "claude-fable-5", out=9, isSidechain=True)), user(2, CMD, isSidechain=True)])
    home = tmp_path / "home"
    home.mkdir()
    (home / "settings.json").write_text(json.dumps(
        {"model": "opus", "enabledPlugins": {"mission-control@claude-playbook": True}}))
    return data, {"data_dir": data, "claude_home": home, "usd_per_eur": 0.001}


def test_manual_automatic_and_cost(tmp_path):
    data, cfg = make(tmp_path)
    U.extract(data, cfg)
    rows, cmds = S.load_inputs(data)
    assert cmds == [(SID, "2026-12-01T12:06:00.000Z")]
    assert S.settings(cfg) == (["mission-control"], "claude-opus-5-6")
    t = S.totals(S.mark(rows, cmds), OPUS)
    assert (t["turns"], t["sessions"], t["automatic"], t["manual"]) == (4, 1, 1, 1)
    assert t["models"] == {OPUS: 2, HAIKU: 1, SONNET: 1}
    p = {m: U.PRICES[m]["usd"] for m in (OPUS, HAIKU, SONNET)}  # [input, w5m, w1h, read, output]
    actual = (2000 * p[OPUS][4] + 1000 * (p[HAIKU][4] + p[HAIKU][1] + p[SONNET][4] + p[SONNET][2])) / 1e6
    default = 1000 * (4 * p[OPUS][4] + p[OPUS][1] + p[OPUS][2]) / 1e6
    assert round(default, 8) == 0.093  # 4 x 1000 x $20 + 1000 x $5 + 1000 x $8, per million
    assert round(t["actual"], 8) == round(actual, 8)
    assert round(t["default"], 8) == 0.093
    assert round(t["rebuild"], 8) == round(1000 * (p[HAIKU][1] + p[SONNET][2]) / 1e6, 8)
    line = S.status_line(data, cfg, today=date(2026, 12, 30))
    assert "sessions 1, automatic 1, manual 1" in line and "all on default EUR 93.00" in line
    assert U.ESTIMATE in line and "inferred, not logged: mission-control" in line
    assert "sessions 0, automatic 0" in S.status_line(data, cfg, today=date(2026, 12, 31))


def test_older_brain_is_rescanned_and_keeps_rows(tmp_path):
    data, cfg = make(tmp_path)
    U.extract(data, cfg)
    c = sqlite3.connect(brain_path(data))
    c.executescript("DROP TABLE model_cmd; INSERT INTO usage(msg_id, session_id) VALUES('old', 'gone');")
    c.close()
    assert U.extract(data, cfg) == 0
    rows, cmds = S.load_inputs(data)
    assert len(cmds) == 1 and len(rows) == 6 and "old" in {r["msg_id"] for r in rows}


def test_report_section_passes_the_deny_list(tmp_path):
    data, cfg = make(tmp_path)
    U.extract(data, cfg)
    c = sqlite3.connect(brain_path(data))
    c.executescript(SCHEMA)
    c.execute("INSERT INTO request(session_id, text) VALUES(?,?)",
              (SID, "mission control: is the default router saving optimistic cache rebuild switches, quokka"))
    c.commit()
    c.close()
    text, why = R.build_report(data, "2026-12", cfg)
    assert why == []
    assert "## Automatic model switches" in text and "not logged: mission-control" in text
    assert "switches 2026-W49: sessions with switches 1, automatic 1, manual 1" in text
    assert all(U.ESTIMATE in ln for ln in text.splitlines() if "EUR " in ln)
    assert "quokka" not in text and SID not in text
