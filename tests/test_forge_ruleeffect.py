"""F44 rule effect: watch file from mined patterns, before/after matches per session, stale digest, too-few flag,
the Rule effect section of the numbers-only report and the CLI. Fake embedder, tmp data dirs, no Ollama."""
import json
import sqlite3

import numpy as np
import pytest

from mozuk import cli
from mozuk.forge import embed, report
from mozuk.forge import ruleeffect as RE
from mozuk.forge.mine import _TABLES as MINE_TABLES
from mozuk.forge.parse import SCHEMA, brain_path

# Pattern 7 is p1, p2, p3 (orthogonal): centroid (1,1,1,0)/sqrt(3), own cosines 1/sqrt(3) = 0.577, floored to 0.60.
VEC = {"p1": [1, 0, 0, 0], "p2": [0, 1, 0, 0], "p3": [0, 0, 1, 0],
       "hit": [1, 1, 1, 0],   # cosine 1.0: match
       "near": [1, 1, 0, 0],  # cosine 2/sqrt(6) = 0.816: match
       "off": [0, 0, 0, 1]}   # cosine 0: no match
# session -> (date, request texts). since 2026-11-10: s1..s3 before, s4 (on the day) to s8 after.
SESSIONS = {"s1": ("2026-11-01", ["p1", "hit", "near"]), "s2": ("2026-11-02", ["p2", "hit"]),
            "s3": ("2026-11-03", ["p3", "off"]), "s4": ("2026-11-10", ["off"]), "s5": ("2026-11-11", ["hit"]),
            "s6": ("2026-11-12", ["off"]), "s7": ("2026-11-13", ["off"]), "s8": ("2026-11-14", ["near", "off"])}


class Fake:
    name, digest, dim = "fake-re", "d1", 4

    def __init__(self):
        self.texts = []

    def embed_docs(self, texts):
        self.texts += texts
        return np.array([VEC.get(t, VEC["off"]) for t in texts], dtype=float)

    def embed_query(self, text):
        return self.embed_docs([text])[0]


@pytest.fixture
def world(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(brain_path(data))
    conn.executescript(SCHEMA + MINE_TABLES)
    for sid, (day, texts) in SESSIONS.items():
        for i, t in enumerate(texts):
            rid = conn.execute("INSERT INTO request(session_id, line, ts, text) VALUES(?,?,?,?)",
                               (sid, i, f"{day}T12:00:00Z", t)).lastrowid
            if t.startswith("p"):
                conn.execute("INSERT INTO pattern_request VALUES(7,?)", (rid,))
    conn.commit()
    conn.close()
    fake = Fake()
    monkeypatch.setitem(embed._REGISTRY, "fake-re", lambda cfg: fake)
    return {"data_dir": data, "embedder": "fake-re", "fake": fake}


def test_watch_stores_unit_centroid_floored_min_sim_and_digest(world):
    w = RE.add_watch(world, "forge-alpha", "2026-11-10", [7])
    stored = json.loads(RE.watch_path(world["data_dir"]).read_text(encoding="utf-8"))["forge-alpha"]
    assert stored == w and w["since"] == "2026-11-10" and (w["embedder"], w["digest"]) == ("fake-re", "d1")
    (p,) = w["patterns"]
    assert p["label"] == "pattern 7" and p["min_sim"] == 0.60  # own lowest cosine 0.577 is under the floor
    assert np.allclose(p["centroid"], [3 ** -0.5] * 3 + [0])


def test_watch_refuses_unknown_pattern_bad_date_and_bad_name(world):
    with pytest.raises(ValueError, match="no pattern 99"):
        RE.add_watch(world, "forge-alpha", "2026-11-10", [99])
    with pytest.raises(ValueError):
        RE.add_watch(world, "forge-alpha", "2026-13-01", [7])
    with pytest.raises(ValueError, match="kebab-case"):
        RE.add_watch(world, "My Rule", "2026-11-10", [7])
    assert not RE.watch_path(world["data_dir"]).exists()


def test_counts_and_rates_split_by_request_date(world):
    RE.add_watch(world, "forge-alpha", "2026-11-10", [7])
    (r,) = RE.measure(world)
    # before: s1 (hit, near) + s2 (hit) + s3 (none) = 3 matches in 3 sessions; after: s5 (hit) + s8 (near) in 5
    assert r["before"] == {"sessions": 3, "matches": 3, "rate": 1.0}
    assert r["after"] == {"sessions": 5, "matches": 2, "rate": 0.4}
    assert r["change"] == -0.6 and r["too_few"] is False
    assert RE.lines([r]) == ["rule forge-alpha: since 2026-11-10, before 3 sessions 3 matches rate 1, "
                             "after 5 sessions 2 matches rate 0.4, change -0.6"]


def test_fewer_than_five_sessions_after_is_flagged(world):
    RE.add_watch(world, "forge-alpha", "2026-11-12", [7])
    (r,) = RE.measure(world)
    # before: s1..s5 with 2 + 1 + 0 + 0 + 1 = 4 matches; after: s6, s7, s8 with 1 match
    assert r["before"] == {"sessions": 5, "matches": 4, "rate": 0.8}
    assert r["after"] == {"sessions": 3, "matches": 1, "rate": 0.333}
    assert r["change"] == -0.467 and r["too_few"] is True
    assert RE.lines([r])[0].endswith(", too few sessions yet")


def test_changed_digest_is_stale_and_never_compared(world):
    RE.add_watch(world, "forge-alpha", "2026-11-10", [7])
    world["fake"].digest = "d2"
    world["fake"].texts.clear()
    assert RE.measure(world) == [{"rule": "forge-alpha", "stale": True}]
    assert world["fake"].texts == []  # no request was embedded for a stale rule
    assert RE.lines(RE.measure(world)) == ["rule forge-alpha: stale (embedder changed)"]


def test_no_watch_file_means_no_rows(world):
    assert RE.measure(world) == []


def test_report_section_has_rule_names_and_numbers_only(world):
    conn = sqlite3.connect(brain_path(world["data_dir"]))
    conn.execute("INSERT INTO request(session_id, line, ts, text) VALUES('s3', 9, '2026-11-03T13:00:00Z', "
                 "'alpha quokka release')")  # a request sharing a word with the rule name does not block it
    conn.commit()
    conn.close()
    RE.add_watch(world, "forge-alpha", "2026-11-10", [7])
    text, why = report.build_report(world["data_dir"], "2026-11", {"embedder": "fake-re"})
    assert why == []
    section = text.split("## Rule effect")[1].split("## Versions")[0]
    assert "rule forge-alpha: since 2026-11-10, before 3 sessions 4 matches" not in section  # quokka is no match
    assert "rule forge-alpha: since 2026-11-10, before 3 sessions 3 matches rate 1" in section
    assert "quokka" not in text and "release" not in text and "hit" not in section.split()


def test_report_without_watched_rules_has_no_section(world):
    text, why = report.build_report(world["data_dir"], "2026-11", {"embedder": "fake-re"})
    assert why == [] and "Rule effect" not in text


def test_report_says_unreachable_when_the_embedder_fails(world, monkeypatch):
    RE.add_watch(world, "forge-alpha", "2026-11-10", [7])

    def down(cfg):
        raise embed.EmbedError("ollama down")
    monkeypatch.setitem(embed._REGISTRY, "fake-re", down)
    text, why = report.build_report(world["data_dir"], "2026-11", {"embedder": "fake-re"})
    assert why == [] and "rule forge-alpha: embedder not reachable" in text


def test_cli_watch_and_rule_effect(world, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: {"data_dir": world["data_dir"], "embedder": "fake-re"})
    assert cli.main(["forge", "watch", "forge-alpha", "--since", "2026-11-10", "7"]) == 0
    assert "mozuk forge watch: forge-alpha since 2026-11-10 patterns=1 min_sim=0.600" in capsys.readouterr().out
    assert cli.main(["forge", "rule-effect"]) == 0
    out = capsys.readouterr().out
    assert "rules=1" in out and "after 5 sessions 2 matches rate 0.4, change -0.6" in out
    assert cli.main(["forge", "watch", "forge-alpha", "--since", "2026-11-10", "99"]) == 1
    assert "refused: no pattern 99" in capsys.readouterr().err
