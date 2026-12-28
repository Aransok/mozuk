import json
import sqlite3
from datetime import date

import zstandard

from mozuk import cli
from mozuk.forge import report as R
from mozuk.forge import usage as U
from mozuk.forge.parse import SCHEMA, brain_path
from mozuk.index_db import open_index
from mozuk.delegation import ensure_schema

S1, S2 = "22222222-aaaa-bbbb-cccc-000000000001", "22222222-aaaa-bbbb-cccc-000000000002"
PROJECT = "C--work-zebraledger"
LIMIT = "You've hit your 5-hour limit - resets 3pm (Somewhere/City)"


def msg(mid, day, model, inp=0, out=0, read=0, w5=0, w1h=0, split=True, **extra):
    u = {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read,
         "cache_creation_input_tokens": w5 + w1h}
    if split:
        u["cache_creation"] = {"ephemeral_5m_input_tokens": w5, "ephemeral_1h_input_tokens": w1h}
    return {"type": "assistant", "timestamp": day + "T12:00:00.000Z",
            "message": {"id": mid, "model": model, "usage": u, "content": []}, **extra}


def hit(day, reset):
    o = msg("err-" + day + str(reset), day, "<synthetic>", isApiErrorMessage=True, quotaLimits={"resetsAt": reset})
    o["message"]["content"] = [{"type": "text", "text": LIMIT}]
    return o


def put(data, rel, objs, mode="ab"):
    p = data / "archive" / "2026" / "12" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, mode) as f:
        f.write(zstandard.ZstdCompressor().compress("".join(json.dumps(o) + "\n" for o in objs).encode()))
    return p


def make(tmp_path):
    data = tmp_path / "data"
    main = [msg("msg_1", "2026-12-01", "claude-opus-5-5", inp=10, out=1, read=100, w5=1000, w1h=2000),
            msg("msg_1", "2026-12-01", "claude-opus-5-5", inp=10, out=500, read=100, w5=1000, w1h=2000),
            msg("msg_2", "2026-12-01", "claude-haiku-4-5-20251001[1m]", inp=1000, out=100, w5=400, split=False),
            hit("2026-12-01", 111), hit("2026-12-01", 111), hit("2026-12-02", 222),
            {"type": "user", "message": {"content": LIMIT}}]
    put(data, f"{S1}/{S1}.jsonl.zst", main)
    put(data, f"{S1}/subagents/agent-a1.jsonl.zst",
        [main[0], msg("msg_3", "2026-12-04", "claude-new-9", inp=7, out=3, isSidechain=True)])
    put(data, f"{S2}/{S2}.jsonl.zst", [msg("msg_4", "2026-12-04", "claude-sonnet-5-5", inp=200, out=50, read=800)])
    conn = open_index(data)
    ensure_schema(conn)
    conn.execute("CREATE TABLE IF NOT EXISTS file(session_id TEXT, project TEXT)")
    with conn:
        conn.execute("INSERT INTO file(session_id, project) VALUES(?,?)", (S1, PROJECT))
        conn.execute("INSERT INTO delegation_link(session_id, tool_use_id, agent_type, child_archive_path)"
                     " VALUES(?,?,?,?)", (S1, "t1", "Explore", f"2026/12/{S1}/subagents/agent-a1.jsonl.zst"))
    conn.close()
    return data


def test_extract_dedupes_and_sums(tmp_path):
    data = make(tmp_path)
    assert U.extract(data) == 4
    rows, hits = U.load_data(data)
    t = U.total(rows)
    assert [t[c] for c in ("messages", *U.TOKENS)] == [4, 1217, 653, 900, 1400, 2000]
    assert {r["msg_id"]: r["agent"] for r in rows} == {"msg_1": "main", "msg_2": "main", "msg_3": "Explore",
                                                       "msg_4": "main"}
    assert len(hits) == 2  # same window once; the user line quoting the phrase never counts


def test_incremental_reads_only_new_bytes(tmp_path, monkeypatch):
    data = make(tmp_path)
    U.extract(data)
    before = U.load_data(data)
    read = []
    real = U._new_lines
    monkeypatch.setattr(U, "_new_lines", lambda p, off: read.append(off) or real(p, off))
    assert U.extract(data) == 0 and read == [] and U.load_data(data) == before
    p = data / "archive" / "2026" / "12" / S2 / f"{S2}.jsonl.zst"
    size = p.stat().st_size
    put(data, f"{S2}/{S2}.jsonl.zst", [msg("msg_5", "2026-12-04", "claude-sonnet-5-5", inp=1)])
    whole = p.stat().st_size
    with open(p, "ab") as f:
        f.write(zstandard.ZstdCompressor().compress(b"{}\n")[:5])  # a frame still being written
    assert U.extract(data) == 1 and read == [size]
    assert U.extract(data) == 0 and read == [size, whole]


def test_aggregates(tmp_path):
    data = make(tmp_path)
    U.extract(data)
    rows, _ = U.load_data(data)
    out = lambda by: {k: v["output"] for k, v in U.aggregate(rows, by).items()}  # noqa: E731
    assert out("session_id") == {S1: 603, S2: 50}
    assert out("day") == {"2026-12-01": 600, "2026-12-04": 53}
    assert out("project") == {PROJECT: 603, "-": 50}
    assert out("agent") == {"Explore": 3, "main": 650}
    assert out("model") == {"claude-haiku-4-5-20251001[1m]": 100, "claude-new-9": 3, "claude-opus-5-5": 500,
                            "claude-sonnet-5-5": 50}


def test_cost_and_unknown_model(tmp_path):
    data = make(tmp_path)
    U.extract(data)
    by = U.aggregate(U.load_data(data)[0], "model")
    # opus 5.5: 10*4 + 1000*5 + 2000*8 + 100*0.2 + 500*20 = 31060; haiku 4.5 (no split): 1000 + 400*1.25 + 100*5 = 2000
    assert round(by["claude-opus-5-5"]["usd"], 8) == 0.03106
    assert round(by["claude-haiku-4-5-20251001[1m]"]["usd"], 8) == 0.002
    assert U.eur(by["claude-opus-5-5"], {"usd_per_eur": 2}) == "0.02"
    assert U.eur(by["claude-new-9"]) == "?"
    assert U.eur(U.total(U.load_data(data)[0]), {"usd_per_eur": 0.01}).endswith("+?")
    assert U.model_key("claude-opus-99-9") is None and U.model_key("claude-opus-4-20250514") == "claude-opus-4"
    assert U.model_key("claude-opus-5-6") == "claude-opus-5-6"
    assert U.PRICES["claude-opus-5-6"]["usd"] == [4, 5, 8, 0.20, 20]  # in, write 5m, write 1h, read, out


def test_sonnet_56_price_matches_claude_code():
    # a real Claude Code 2.1.355 call, 2026-12-24: its own total_cost_usd was 0.0138529
    row = dict(model="claude-sonnet-5-6", input=2, output=4, cache_read=649, cache_w5m=0, cache_w1h=3436)
    assert U.PRICES["claude-sonnet-5-6"]["usd"] == [2, 2.50, 4, 0.10, 10]  # in, write 5m, write 1h, read, out
    assert round(U.cost_usd(row), 7) == 0.0138529


def test_haiku_55_is_priced_per_request():
    row = dict(model="claude-haiku-5-5", input=100000, output=0, cache_read=0, cache_w5m=0, cache_w1h=0)
    assert round(U.cost_usd(row), 8) == 0.01
    assert round(U.cost_usd({**row, "cache_read": 1}), 8) == round((100000 * 0.5 + 0.05) / 1e6, 8)
    assert round(U.total([row, row])["usd"], 8) == 0.02  # two short requests never become one long one


def test_savings(tmp_path):
    data = make(tmp_path)
    U.extract(data)
    rows, hits = U.load_data(data)
    # first main message: S1 msg_1 (or msg_2, same ts) on 12-01, S2 msg_4 (200 + 800) on 12-04
    assert U.start_context(rows) == {d: ((3110, 1), (1000, 1)) for d in U.SAVINGS_DATES}
    assert U.cache_read_share(U.total(rows)) == round(900 / (1217 + 900 + 3400), 3)
    assert U.hits_per_week(hits) == {"2026-W49": 2}


def test_status_and_tables(tmp_path, monkeypatch, capsys):
    data = make(tmp_path)
    U.extract(data)
    lines = U.status_lines(data, today=date(2026, 12, 8))
    assert lines[0].startswith("tokens last 7 days: input 207, output 53, cache read 800")
    assert U.ESTIMATE in lines[1] and lines[2] == "limit hits last 7 days: 1"
    cfg = {"data_dir": data, "projects_root": tmp_path / "p", "claude_home": tmp_path / "h"}
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    for by in ("day", "model", "project", "agent"):
        assert cli.main(["usage", "--by", by]) == 0
    out = capsys.readouterr().out
    assert PROJECT in out and U.ESTIMATE in out and "limit hits per week: 2026-W49=2" in out
    assert cli.main(["usage", "--since", "2026-12-04"]) == 0
    out = capsys.readouterr().out
    assert "2026-12-01  " not in out and "2026-12-04" in out
    assert cli.main(["forge", "status"]) == 0
    assert "API-equivalent last 7 days: EUR" in capsys.readouterr().out


def test_report_section_is_numbers_only_and_passes_the_deny_list(tmp_path):
    data = make(tmp_path)
    U.extract(data)
    c = sqlite3.connect(brain_path(data))
    c.executescript(SCHEMA)
    c.execute("INSERT INTO session(session_id, archive_path, project, started) VALUES(?,?,?,?)",
              (S1, "x", PROJECT, "2026-12-01T12:00:00Z"))
    c.execute("INSERT INTO request(session_id, text) VALUES(?,?)",
              (S1, "estimate the cache tokens of opus haiku sonnet before the limit, quokka"))
    c.execute("UPDATE usage SET agent='quokka-agent' WHERE msg_id='msg_3'")
    c.commit()
    c.close()
    text, why = R.build_report(data, "2026-12")
    assert why == []
    assert "## Usage" in text and "model unknown: messages 1" in text and "agent custom: messages 1" in text
    assert "limit hits per week: 2026-W49=2" in text and "split at 2026-12-04" in text
    assert all(U.ESTIMATE in ln for ln in text.splitlines() if "EUR " in ln)
    for canary in (PROJECT, "zebraledger", "quokka", "claude-new-9", "Somewhere", S1, S2):
        assert canary.lower() not in text.lower()


def test_claude_ai_archive_is_skipped(tmp_path):
    """Found on the real archive: claude-ai/records.jsonl.zst is not a transcript tree."""
    import zstandard
    from mozuk.forge import usage
    d = tmp_path / "data" / "archive" / "claude-ai"
    d.mkdir(parents=True)
    (d / "records.jsonl.zst").write_bytes(zstandard.ZstdCompressor().compress(b'{"source": "claude-ai"}\n'))
    assert usage.extract(tmp_path / "data") == 0


def test_model_mix_shares_per_week():
    """Doan 2026-12-04: share of work (output tokens) and cost by model per week, in the monthly report."""
    from mozuk.forge import report, usage
    base = {**dict.fromkeys(usage.TOKENS, 0), "session_id": "s", "sub": 0, "agent": "main"}
    rows = [{**base, "day": "2026-12-01", "ts": "2026-12-01", "model": "claude-opus-5-5", "output": 1_000_000},
            {**base, "day": "2026-12-02", "ts": "2026-12-02", "model": "claude-haiku-5-5", "output": 3_000_000},
            {**base, "day": "2026-12-08", "ts": "2026-12-08", "model": "claude-haiku-5-5", "output": 10}]
    lines = report.model_mix([{**r, "model": usage.model_key(r["model"])} for r in rows])
    w1 = [ln for ln in lines if usage._week("2026-12-01") in ln]
    # opus output 1M x $20 = $20, haiku 3M x $0.50 = $1.50: work 0.25 / 0.75, cost 20/21.5 and 1.5/21.5
    assert any("opus-5-5: work share 0.25, cost share 0.93" in ln for ln in w1)
    assert any("haiku-5-5: work share 0.75, cost share 0.07" in ln for ln in w1)
    assert any(usage._week("2026-12-08") in ln and "work share 1.0, cost share 1.0" in ln for ln in lines)
