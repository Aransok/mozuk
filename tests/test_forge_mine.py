"""T9: request embeddings, HDBSCAN patterns, covered-by, ranking, delegation prompt features (F15 to F19)."""
import json
import sqlite3
import zlib
from fractions import Fraction

import numpy as np
import pytest
import zstandard

from mozuk import cli
from mozuk.forge import mine
from mozuk.forge.embed import register
from mozuk.forge.parse import SCHEMA, brain_path
from mozuk.config import FORGE_WEIGHTS
from mozuk.forge.score import score_delegations, score_sessions

DIM = 8


def _vec(text):
    """'g<k> ...' -> near axis k; 'u ...' -> exactly axis 7; anything else -> a spread-out noise vector."""
    rng = np.random.default_rng(zlib.crc32(text.encode()))
    head = text.split()[0]
    if head.startswith("g"):
        v = np.zeros(DIM)
        v[int(head[1:])] = 1.0
        return v + rng.normal(0, 0.02, DIM)
    if head == "u":
        return np.eye(DIM)[7]
    return rng.choice([-1.0, 1.0], DIM)


class Fake:
    name, digest, dim = "fake-mine", "d1", DIM

    def __init__(self):
        self.calls, self.texts = 0, []

    def embed_docs(self, texts):
        self.calls += 1
        self.texts += list(texts)
        return np.stack([_vec(t) for t in texts]).astype(np.float32)

    def embed_query(self, text):
        return self.embed_docs([text])[0]


def _zst(path, objs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(zstandard.ZstdCompressor().compress("\n".join(json.dumps(o) for o in objs).encode()))


# (session, day of month, group head, how many requests)
REQUESTS = [
    ("s1", 1, "g0", 2), ("s2", 5, "g0", 2), ("s3", 12, "g0", 2),   # pattern, covered by skill "near"
    ("s1", 2, "g3", 2), ("s2", 6, "g3", 2), ("s4", 10, "g3", 2),   # pattern, not covered
    ("s5", 3, "g1", 6),                                           # one session only: cluster, no pattern
    ("s1", 1, "g2", 2), ("s2", 2, "g2", 2), ("s3", 3, "g2", 2),   # 3 sessions over 2 days: no pattern
]


@pytest.fixture
def world(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(brain_path(data))
    conn.executescript(SCHEMA)
    n_req = {}
    for sid, _, _, n in REQUESTS:
        n_req[sid] = n_req.get(sid, 0) + n
    for sid, n in n_req.items():
        conn.execute("INSERT INTO session(session_id, archive_path, n_requests) VALUES(?,?,?)", (sid, f"p/{sid}.jsonl.zst", n))
    texts = []
    for sid, day, head, n in REQUESTS:
        for i in range(n):
            t = f"{head} secret request {sid} {i}"
            texts.append(t)
            conn.execute("INSERT INTO request(session_id, archive_path, ts, text) VALUES(?,?,?,?)",
                         (sid, f"p/{sid}.jsonl.zst", f"2026-11-{day:02d}T10:0{i}:00.000Z", t))
    conn.execute("INSERT INTO outcome_signal(session_id, kind) VALUES('s1', 'commit')")
    # delegations: group g4 (2 high, 2 low) and g5 (3 high), prompts live in s1's transcript
    prompts = [("g4 fix src/app.py only, return a list. Do not touch tests.", "sonnet", "as_is"),
               ("g4 look at C:\\x\\y.md and report back. Never edit.", "haiku", "as_is"),
               ("g4 have a go at it", "haiku", "redone"),
               ("g4 see what you think", None, "corrected"),
               ("g5 a", "opus", "as_is"), ("g5 b", "opus", "as_is"), ("g5 c", "opus", "as_is")]
    lines = []
    for i, (p, model, use) in enumerate(prompts, 1):
        lines.append({"type": "assistant", "message": {"id": f"m{i}", "usage": {"input_tokens": 100, "output_tokens": 20},
                                                       "content": [{"type": "tool_use", "id": f"t{i}", "name": "Agent",
                                                                    "input": {"prompt": p}}]}})
        conn.execute("INSERT INTO delegation(id, session_id, line, tool_use_id, agent_type, model, prompt_path, report_use) "
                     "VALUES(?,?,?,?,?,?,?,?)", (i, "s1", i, f"t{i}", "general-purpose", model, "p/s1.jsonl.zst", use))
    conn.commit()
    conn.close()
    _zst(data / "archive" / "p" / "s1.jsonl.zst", lines)  # s1: 7 x 120 = 840 tokens over 6 requests
    score_sessions(data, FORGE_WEIGHTS)
    score_delegations(data, FORGE_WEIGHTS)  # as_is 0.8, redone 0.2, corrected 0.3
    pb = tmp_path / "pb"
    for name, desc in (("near", "g0 deploy the thing"), ("other", "u bake a cake")):
        d = pb / "plugins" / "x" / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\nbody\n", "utf-8")
    cfg = {"data_dir": data, "playbook_path": str(pb), "claude_home": tmp_path / "home"}
    return cfg, texts


def test_f15_every_request_embedded_and_rerun_is_cached(world):
    cfg, texts = world
    f = Fake()
    mine.run_mine(cfg, f)
    assert set(texts) <= set(f.texts)
    f2 = Fake()
    mine.run_mine(cfg, f2)
    assert f2.calls == 0


def test_f16_synthetic_groups_found_and_noise_left_out():
    rng = np.random.default_rng(1)
    groups = [5 * np.eye(DIM)[k] + rng.normal(0, 0.05, (8, DIM)) for k in range(3)]
    noise = rng.uniform(-20, 20, (5, DIM))  # far from the groups and from each other
    vecs = np.vstack(groups + [noise])
    labels = mine.cluster(vecs, 3)
    found = [set(labels[i * 8:(i + 1) * 8].tolist()) for i in range(3)]
    assert all(len(s) == 1 and -1 not in s for s in found)
    assert len({next(iter(s)) for s in found}) == 3
    assert (labels[24:] == -1).all()
    assert (mine.cluster(vecs, 3) == labels).all()  # same data and config, same clusters


def test_f16_pattern_needs_sessions_and_days(world):
    cfg, _ = world
    r1 = mine.run_mine(cfg, Fake())
    r2 = mine.run_mine(cfg, Fake())
    assert r1["clusters"] == 4 and r1["patterns"] == 2
    assert [t["cluster_id"] for t in r1["table"]] == [t["cluster_id"] for t in r2["table"]]
    conn = sqlite3.connect(brain_path(cfg["data_dir"]))
    heads = {lab: {t.split()[0] for (t,) in conn.execute(
        "SELECT r.text FROM pattern_request p JOIN request r ON r.id = p.request_id WHERE p.cluster_id=?", (lab,))}
        for (lab,) in conn.execute("SELECT cluster_id FROM pattern")}
    conn.close()
    assert sorted(heads.values(), key=str) == [{"g0"}, {"g3"}]


def test_f16_min_days_and_sessions_from_config():
    meta = {1: ("a", "2026-11-01T00:00:00Z"), 2: ("b", "2026-11-04T00:00:00Z"), 3: ("c", "2026-11-08T00:00:00Z")}
    mc = dict(mine.MINE)
    assert list(mine.patterns([0, 0, 0], [1, 2, 3], meta, mc)) == [0]
    assert mine.patterns([0, 0, 0], [1, 2, 3], meta, {**mc, "min_days": 8}) == {}
    assert mine.patterns([0, 0, 0], [1, 2, 3], meta, {**mc, "min_sessions": 4}) == {}
    assert mine.patterns([-1, -1, -1], [1, 2, 3], meta, mc) == {}


def test_f17_near_duplicate_covered_unrelated_not(world):
    cfg, _ = world
    r = mine.run_mine(cfg, Fake())
    cov = {t["covered_by"] for t in r["table"]}
    assert cov == {"near", None} and r["covered"] == 1
    skills = [("near", "x"), ("other", "y")]
    sv = mine._unit(np.stack([_vec("g0 d"), _vec("u c")]))
    assert mine.covered_by(mine._unit(_vec("g0 q")), skills, sv, 0.80)[0] == "near"
    assert mine.covered_by(mine._unit(_vec("g3 q")), skills, sv, 0.80)[0] is None


def test_f18_rank_matches_exact_hand_calculation():
    rows = [{"cluster_id": 0, "frequency": 4, "mean_outcome": Fraction(1, 2), "tokens": Fraction(900)},     # 1800
            {"cluster_id": 1, "frequency": 10, "mean_outcome": Fraction(3, 10), "tokens": Fraction(601)},  # 1803
            {"cluster_id": 2, "frequency": 3, "mean_outcome": Fraction(7, 10), "tokens": Fraction(1000)},  # 2100
            {"cluster_id": 3, "frequency": 6, "mean_outcome": Fraction(3, 5), "tokens": Fraction(500)}]    # 1800
    out = mine.rank(rows)
    assert [r["cluster_id"] for r in out] == [2, 1, 0, 3]
    assert [r["value"] for r in out] == [2100, 1803, 1800, 1800]


def test_f18_tokens_and_outcome_in_table(world):
    cfg, _ = world
    r = mine.run_mine(cfg, Fake())
    g0 = next(t for t in r["table"] if t["covered_by"] == "near")
    # s1 transcript: 840 tokens over 6 requests; g0 has 2 requests in s1, s2/s3 have no transcript
    assert g0["tokens"] == pytest.approx(280.0)
    assert g0["mean_outcome"] == pytest.approx((0.7 + 0.5 + 0.5) / 3)
    assert g0["value"] == pytest.approx(g0["frequency"] * g0["mean_outcome"] * g0["tokens"])


def test_f19_feature_extractor_finds_each_feature():
    none = mine.prompt_features("have a go at it", None)
    assert none == {"file_paths": False, "output_format": False, "scope_stated": False, "constraints": False,
                    "model": "unknown"}
    assert mine.prompt_features("read src/mozuk/cli.py", "x")["file_paths"]
    assert mine.prompt_features("check C:\\data", "x")["file_paths"]
    assert mine.prompt_features("look at config.toml", "x")["file_paths"]
    assert mine.prompt_features("Return a table of hits", "x")["output_format"]
    assert mine.prompt_features("focus on the parser", "x")["scope_stated"]
    assert mine.prompt_features("Do not edit tests", "x")["constraints"]
    assert mine.prompt_features("x", "haiku")["model"] == "haiku"


def test_f19_delegation_table_per_cluster(world):
    cfg, _ = world
    r = mine.run_mine(cfg, Fake())
    assert r["delegations"] == 7 and r["delegation_clusters"] == 2
    t = list(r["delegation_table"].values())
    g4 = next(x for x in t if x["low"]["n"])
    assert g4["high"] == {"n": 2, "file_paths": 1.0, "output_format": 1.0, "scope_stated": 0.5, "constraints": 1.0,
                          "models": {"haiku": 1, "sonnet": 1}}
    assert g4["low"] == {"n": 2, "file_paths": 0.0, "output_format": 0.0, "scope_stated": 0.0, "constraints": 0.0,
                         "models": {"haiku": 1, "unknown": 1}}


def test_cli_mine_prints_counts_only(world, monkeypatch, capsys):
    cfg, texts = world
    f = Fake()
    register("fake-mine", lambda c: f)
    monkeypatch.setattr(cli, "load_config", lambda: {**cfg, "embedder": "fake-mine"})
    monkeypatch.setattr(cli, "parse_with_config", lambda c: None)  # keep the fixture brain
    assert cli.main(["forge", "mine"]) == 0
    out = capsys.readouterr().out
    assert "patterns=2 covered=1" in out and "delegations=7 clusters=2" in out
    assert "secret" not in out and not any(t in out for t in texts)
    assert "src/app.py" not in out and "g4" not in out


def test_f20_patterns_prints_top_with_cut_examples_from_different_sessions(world, monkeypatch, capsys):
    cfg, texts = world
    f = Fake()
    register("fake-mine", lambda c: f)
    cfg = {**cfg, "embedder": "fake-mine"}
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(cli, "parse_with_config", lambda c: None)
    assert cli.main(["forge", "patterns"]) == 1  # nothing mined yet
    assert cli.main(["forge", "mine"]) == 0
    capsys.readouterr()
    found = mine.top_patterns(cfg["data_dir"], cut=10)
    assert [p["value"] for p, _ in found] == sorted((p["value"] for p, _ in found), reverse=True)
    assert len(found) == 2 and all(1 <= len(ex) <= 3 and all(len(e) <= 10 for e in ex) for _, ex in found)
    assert len(mine.top_patterns(cfg["data_dir"], top=1)) == 1
    assert cli.main(["forge", "patterns"]) == 0
    out = capsys.readouterr().out
    assert out.count("pattern ") == 2 and "covered_by=" in out and "  - " in out


def test_f20_patterns_survives_a_cp1252_redirect(monkeypatch):
    import io
    row = {"cluster_id": 1, "value": 1.0, "frequency": 3, "sessions": 3, "mean_outcome": 0.5, "tokens": 1.0,
           "covered_by": None}
    monkeypatch.setattr(cli, "top_patterns", lambda d: [(row, ["пробвай"])])
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr("sys.stdout", out)
    assert cli.run_patterns_cli({"data_dir": "x"}) == 0
    out.flush()
    assert b"  - ???????" in raw.getvalue()
