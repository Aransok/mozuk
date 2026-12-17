"""F29 round 4: rules search eval on a tiny synthetic query set. Fake embedder, no network."""
import json

from mozuk.forge import ruleseval
from mozuk.forge.embed import cached, register
from test_forge_playbook import FakeWords, make_playbook

SKILLS = {
    "video-maker": "---\nname: video-maker\ndescription: Render promo videos and motion graphics.\n---\n# Video\n\nTimeline.\n",
    "code-review": "---\nname: code-review\ndescription: Review a pull request diff for bugs.\n---\n# Review\n\nRead the diff.\n",
    "doc-writer": "---\nname: doc-writer\ndescription: Write readme docs and guides.\n---\n# Docs\n\nPlain words.\n",
}
QUERIES = [
    {"task": "render a promo video", "expected": ["video-maker"]},
    {"task": "review this pull request for bugs", "expected": ["code-review"]},
    {"task": "write the readme docs", "expected": ["doc-writer"]},
    {"task": "motion graphics videos", "expected": ["video-maker"]},
    {"task": "bugs in my diff", "expected": ["code-review", "doc-writer"]},
]


def build(tmp_path):
    make_playbook(tmp_path / "pb", {"r.md": "# Rule\n\nA rule.\n"})
    for name, text in SKILLS.items():
        d = tmp_path / "pb" / "plugins" / "p" / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(text, "utf-8")
    register("fake-words", lambda cfg: FakeWords())
    return {"data_dir": tmp_path / "data", "playbook_path": str(tmp_path / "pb"), "embedder": "fake-words",
            "rules_min_sim": 0.1}


def test_hit_name_and_split():
    assert ruleseval.hit_name("<plugin:x@m>/skills/video-maker/SKILL.md") == "video-maker"
    assert ruleseval.hit_name("plugins/p/agents/reviewer.md") == "reviewer"
    tune, held = ruleseval.split(list(range(10)))
    assert (len(tune), len(held)) == (6, 4) and sorted(tune + held) == list(range(10))
    assert ruleseval.split(list(range(10))) == (tune, held)  # seeded: the same split every time


def test_evaluate_and_grid(tmp_path):
    cfg = build(tmp_path)
    emb = cached(cfg)
    ruleseval.playbook.index(cfg, emb)
    m = ruleseval.evaluate(cfg, QUERIES, emb)
    assert m == {"n": 5, "hit1": 5, "hit3": 5, "mrr": 1.0}
    miss = ruleseval.evaluate(cfg, [{"task": "render a promo video", "expected": ["nope"]}], emb)
    assert miss == {"n": 1, "hit1": 0, "hit3": 0, "mrr": 0.0}
    rows = ruleseval.grid(cfg, QUERIES[:3], QUERIES[3:], emb, weights=(0.0, 1.0))
    assert [r["w_fts"] for r in rows] == [0.0, 1.0] and rows[0]["held"]["n"] == 2
    assert ruleseval.best(rows)["w_fts"] == 0.0  # equal scores: the lower weight wins


def test_cli(tmp_path, monkeypatch, capsys):
    cfg = build(tmp_path)
    qs = tmp_path / "qs.json"
    qs.write_text(json.dumps(QUERIES), "utf-8")
    toml = tmp_path / "config.toml"
    toml.write_text(f'playbook_path = "{(tmp_path / "pb").as_posix()}"\nembedder = "fake-words"\nrules_min_sim = 0.1\n'
                    f'claude_home = "{(tmp_path / "claude").as_posix()}"\n', "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(toml))
    rows = ruleseval.main(["--queryset", str(qs), "--data-dir", str(cfg["data_dir"])])
    out = capsys.readouterr().out
    assert len(rows) == len(ruleseval.GRID) and "best on tune: w_fts =" in out
    assert "promo" not in out  # metrics only, never task text
