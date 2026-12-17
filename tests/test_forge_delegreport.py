"""T15: delegation report and model-routing evidence (F32)."""
import sqlite3

from test_forge_mine import Fake, _zst, world  # noqa: F401  (world is a fixture)

from mozuk import cli
from mozuk.config import FORGE_WEIGHTS
from mozuk.forge import delegreport
from mozuk.forge.parse import brain_path
from mozuk.forge.score import score_delegations

SECRET = "AKIA" + "Q7RZ2MNB4XKD9TWE"  # built here so no key-shaped literal sits in the repo


def _add(cfg):
    """Delegations 8 to 11: a third low general-purpose run, a scout type with a long prompt holding a secret,
    a type with only an unknown report, and a row without a type."""
    data = cfg["data_dir"]
    prompts = {8: "g4 poke around", 9: f"g5 use key {SECRET} " + "long " * 200 + "TAILMARK",
               10: "g5 unknown report", 11: "g5 no type"}
    _zst(data / "archive" / "p" / "s2.jsonl.zst",
         [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": "Agent",
                                                         "input": {"prompt": p}}]}} for i, p in prompts.items()])
    conn = sqlite3.connect(brain_path(data))
    for line, (i, atype, use) in enumerate([(8, "general-purpose", "redone"), (9, "scout", "as_is"),
                                            (10, "ghost|type", "unknown"), (11, None, "as_is")], 1):
        conn.execute("INSERT INTO delegation(id, session_id, line, tool_use_id, agent_type, model, prompt_path, "
                     "report_use, tokens_in, tokens_out) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (i, "s2", line, f"t{i}", atype, "haiku", "p/s2.jsonl.zst", use, 1000, 234))
    conn.commit()
    conn.close()
    score_delegations(data, FORGE_WEIGHTS)


def _row(text, first):
    return next(ln for ln in text.splitlines() if ln.startswith(f"| {first} |"))


def test_f32_every_type_listed_with_counts(world):
    cfg, _ = world
    _add(cfg)
    r = delegreport.build(cfg, Fake())
    assert r["types"] == 4 and r["runs"] == 11
    assert r["path"].parent == cfg["data_dir"] / "reports" and r["path"].suffix == ".md"
    text = r["path"].read_text(encoding="utf-8")
    # runs, tokens, mean score, share of unknown reports
    assert _row(text, "general-purpose").split(" | ")[1:3] == ["8", "1234"]  # only run 8 has tokens
    assert _row(text, "scout") == "| scout | 1 | 1234 | 0.80 | 0% |"
    assert _row(text, "ghost\\|type") == "| ghost\\|type | 1 | 1234 | - | 100% |"
    assert _row(text, "unknown").startswith("| unknown | 1 |")


def test_f32_prompts_are_scrubbed_and_cut(world):
    cfg, _ = world
    _add(cfg)
    text = delegreport.build(cfg, Fake())["path"].read_text(encoding="utf-8")
    assert SECRET not in text and "[SECRET:" in text and "TAILMARK" not in text
    gp = text.split("### general-purpose")[1].split("###")[0]
    assert "- best (score 0.80" in gp and "- worst (score 0.20" in gp


def test_f32_routing_evidence_cluster_by_model(world):
    cfg, _ = world
    _add(cfg)
    text = delegreport.build(cfg, Fake())["path"].read_text(encoding="utf-8")
    sec = text.split("## Model-routing evidence")[1].split("## ")[0]
    rows = [[c.strip() for c in ln.strip("|").split(" | ")] for ln in sec.splitlines()
            if ln.startswith("| ") and not ln.startswith("| cluster")]
    assert sum(int(r[3]) for r in rows) == 10  # every scored run, the unknown report left out
    assert any(r[2] == "opus" and r[3:5] == ["3", "0.80"] for r in rows)


def test_f32_improvements_from_features(world):
    cfg, _ = world
    _add(cfg)
    r = delegreport.build(cfg, Fake())
    sec = r["path"].read_text(encoding="utf-8").split("## Prompt improvements")[1]
    # general-purpose: 5 high, 3 low; file paths, output format and constraints in 2 of 5 high, 0 of 3 low;
    # the low-score briefs are also the longer ones (median 18 against 4 characters)
    assert r["suggestions"] == 4 and sec.count("- general-purpose: ") == 4 and "scout" not in sec
    assert "Evidence (length): median 4 characters in 5 high-score prompts, 18 in 3 low-score ones." in sec
    items = [("a", "read src/app.py and report", 0.8)] * 3 + [("a", "report".ljust(26, "."), 0.2)] * 3
    lines = delegreport.improvements(items, 0.5)
    assert len(lines) == 1 and "Name the exact files" in lines[0]
    assert "100% of 3" in lines[0] and "0% of 3" in lines[0]
    assert delegreport.improvements(items[:5], 0.5) == []  # a side with 2 runs says nothing
    long_low = [("a", "x" * 100, 0.8)] * 3 + [("a", "x" * 200, 0.2)] * 3
    assert "Split the task" in delegreport.improvements(long_low, 0.5)[0]
    long_high = [("a", p, 1 - s) for _, p, s in long_low]
    assert "Give more context" in delegreport.improvements(long_high, 0.5)[0]


def test_f32_no_delegations(tmp_path):
    from mozuk.forge.parse import SCHEMA
    sqlite3.connect(brain_path(tmp_path)).executescript(SCHEMA)
    score_delegations(tmp_path, FORGE_WEIGHTS)
    r = delegreport.build({"data_dir": tmp_path}, Fake())
    assert r["types"] == 0 and r["runs"] == 0 and r["path"].is_file()


def test_f32_cli_prints_counts_only(world, monkeypatch, capsys):
    cfg, _ = world
    _add(cfg)
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(delegreport, "parse_with_config", lambda c: None)
    monkeypatch.setattr(delegreport, "cached", lambda c, emb=None: Fake())
    assert cli.main(["forge", "delegations"]) == 0
    out = capsys.readouterr().out
    assert "types=4 runs=11" in out and "reports" in out
    assert SECRET not in out and "poke around" not in out
