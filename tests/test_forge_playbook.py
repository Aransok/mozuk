"""F29 playbook source: heading sections, incremental index by hash, search with a floor. Fake embedder, no network."""
import re
import zlib

import numpy as np
import pytest

from mozuk.forge import playbook
from mozuk.forge.embed import cached, register

DIM = 256


class FakeWords:
    """Bag of words hashed with crc32 (stable across processes). Counts backend calls."""
    name, digest, dim = "fake-words", "fw1", DIM

    def __init__(self):
        self.calls = 0

    def embed_docs(self, texts):
        self.calls += 1
        out = np.zeros((len(texts), DIM), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in re.findall(r"[a-z]{3,}", t.lower()):
                out[i, zlib.crc32(w.encode()) % DIM] += 1
        return out

    def embed_query(self, text):
        return self.embed_docs([text])[0]


RULES = {
    "docker.md": "# Docker rules\n\nIntro line.\n\n## Dockerfile\n\nUse a slim base image for the dockerfile.\n"
                 "```bash\n# not a heading\ndocker build .\n```\n\n## Compose\n\nCompose volumes and caddy.\n",
    "spec.md": "# Spec first\n\n## The rule\n\nWrite a spec before building a feature.\n",
    "empty.md": "# Only a title\n",
}


def make_playbook(root, files=RULES):
    rules = root / ".claude" / "rules"
    rules.mkdir(parents=True)
    for n, t in files.items():
        (rules / n).write_text(t, "utf-8")
    return rules


def setup(tmp_path):
    rules = make_playbook(tmp_path / "pb")
    fake = FakeWords()
    register("fake-words", lambda cfg: fake)
    cfg = {"data_dir": tmp_path / "data", "playbook_path": str(tmp_path / "pb"), "embedder": "fake-words",
           "rules_min_sim": 0.2}
    return cfg, rules, fake


def test_split_sections_headings_fences_and_lines():
    secs = playbook.split_sections(RULES["docker.md"])
    assert [s["heading"] for s in secs] == ["Docker rules", "Dockerfile", "Compose"]
    assert (secs[1]["line_start"], secs[1]["line_end"]) == (5, 12)
    assert "# not a heading" in secs[1]["text"]
    assert playbook.split_sections("preamble\n# H\nbody\n")[0] == {"heading": "", "line_start": 1, "line_end": 1,
                                                                  "text": "preamble"}
    assert playbook.split_sections(RULES["empty.md"]) == []


def test_index_incremental_edit_and_delete(tmp_path):
    cfg, rules, fake = setup(tmp_path)
    st = playbook.index(cfg, cached(cfg))
    assert st == {"files": 3, "sections": 4, "embedded": 4, "removed": 0}  # empty.md and the bare spec title add none
    calls = fake.calls

    assert playbook.index(cfg, cached(cfg)) == {"files": 3, "sections": 4, "embedded": 0, "removed": 0}
    assert fake.calls == calls  # second run: 0 backend calls

    (rules / "spec.md").write_text(RULES["spec.md"] + "\n## Checks\n\nEvery requirement has a check.\n", "utf-8")
    st = playbook.index(cfg, cached(cfg))
    assert st["embedded"] == 2 and st["sections"] == 5
    assert fake.calls == calls + 1  # only the edited file went to the backend (its new section)

    (rules / "docker.md").unlink()
    assert playbook.index(cfg, cached(cfg)) == {"files": 2, "sections": 2, "embedded": 0, "removed": 1}


def test_search_ranks_and_floor(tmp_path):
    cfg, _, _ = setup(tmp_path)
    emb = cached(cfg)
    playbook.index(cfg, emb)
    hits = playbook.search(cfg, "write a spec before building the feature", emb)
    assert hits[0]["name"] == "spec.md" and hits[0]["heading"] == "The rule"
    assert 1 <= len(hits) <= playbook.TOP_K and all(h["score"] >= 0.2 for h in hits)
    assert [h["score"] for h in hits] == sorted((h["score"] for h in hits), reverse=True)
    assert playbook.search(cfg, "zebra quantum violin", emb) == []
    assert playbook.format_hits([], cfg).startswith("No playbook rule clears")


def test_missing_rules_folder_is_clear_error(tmp_path):
    cfg = {"data_dir": tmp_path / "data", "playbook_path": str(tmp_path / "nope"), "embedder": "fake-words"}
    register("fake-words", lambda cfg: FakeWords())
    with pytest.raises(FileNotFoundError, match="playbook_path"):
        playbook.index(cfg)


EXTRA = {
    "plugins/p1/skills/deploy-helper/SKILL.md": "---\nname: deploy-helper\n---\n# Deploy helper\n\nShip the kubernetes cluster.\n",
    "plugins/p1/agents/fixer.md": "# Fixer agent\n\nFixes flaky pytest fixtures.\n",
    "plugins/toolbox/skills/toolbox/catalog.md": "# Catalog\n\n## Video\n\nffmpeg trims video clips.\n",
    "ideas/garden.md": "# Garden idea\n\nWater tomato plants daily.\n",
}


def make_full(root):
    rules = make_playbook(root)
    for rel, t in EXTRA.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(t, "utf-8")
    return rules


def test_kinds_indexed_and_filtered(tmp_path):
    make_full(tmp_path / "pb")
    register("fake-words", lambda cfg: FakeWords())
    cfg = {"data_dir": tmp_path / "data", "playbook_path": str(tmp_path / "pb"), "embedder": "fake-words",
           "rules_min_sim": 0.2}
    emb = cached(cfg)
    assert playbook.index(cfg, emb)["files"] == 7
    conn = playbook.connect(cfg["data_dir"])
    kinds = dict(conn.execute("SELECT path, kind FROM rule_file"))
    conn.close()
    assert kinds == {".claude/rules/docker.md": "rule", ".claude/rules/empty.md": "rule", ".claude/rules/spec.md": "rule",
                     "plugins/p1/skills/deploy-helper/SKILL.md": "skill", "plugins/p1/agents/fixer.md": "agent",
                     "plugins/toolbox/skills/toolbox/catalog.md": "catalog", "ideas/garden.md": "idea"}
    assert all(h["kind"] == "rule" for h in playbook.search(cfg, "ship the kubernetes cluster", emb))
    hits = playbook.search(cfg, "ship the kubernetes cluster", emb, kinds=["skill", "agent"])
    assert (hits[0]["kind"], hits[0]["path"], hits[0]["heading"]) == ("skill", "plugins/p1/skills/deploy-helper/SKILL.md",
                                                                       "Deploy helper")
    assert playbook.search(cfg, "trims video clips with ffmpeg", emb, kinds=["catalog"])[0]["heading"] == "Video"
    with pytest.raises(ValueError, match="unknown kinds"):
        playbook.search(cfg, "x", emb, kinds=["secrets"])


def test_first_layout_tables_are_rebuilt(tmp_path):
    import sqlite3
    from mozuk.forge.parse import brain_path
    brain_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(brain_path(tmp_path))
    old.executescript("CREATE TABLE rule_file (name TEXT PRIMARY KEY, hash TEXT NOT NULL);"
                      "CREATE TABLE rule_section (name TEXT, heading TEXT, line_start INT, line_end INT, text TEXT, vec BLOB);")
    old.close()
    conn = playbook.connect(tmp_path)
    assert "kind" in {r[1] for r in conn.execute("PRAGMA table_info(rule_section)")}
    conn.close()


def test_pick_relative_cutoff_min_hits_and_floor():
    sims = np.array([0.9, 0.5, 0.88, 0.86, 0.84, 0.83, 0.2], dtype=np.float32)
    assert playbook.pick(sims, 0.3, 0.05) == [0, 2, 3]  # top 3 kept, 0.84 is past the margin
    assert playbook.pick(sims, 0.3, 0.1) == [0, 2, 3, 4, 5]  # capped at TOP_K
    # requirement change 2026-12-04 (Doan): weak tails are cut, only the top hit is kept past the margin
    assert playbook.pick(np.array([0.9, 0.4, 0.35, 0.34]), 0.3, 0.05) == [0]
    assert playbook.pick(np.array([0.4, 0.36, 0.2]), 0.3, 0.05) == [0, 1]  # never below the floor
    assert playbook.pick(np.array([0.4, 0.34, 0.2]), 0.3, 0.05) == [0]  # past the margin
    assert playbook.pick(np.array([0.29, 0.1]), 0.3, 0.05) == []


def link_dir(target, link):
    """Directory junction on Windows (no admin needed), symlink elsewhere."""
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    except ImportError:
        import os
        os.symlink(target, link, target_is_directory=True)


def write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, "utf-8")


def make_home(tmp_path):
    """claude_home with plain, junctioned, duplicate, hidden and escaping skill sources."""
    pb, home, ext = tmp_path / "pb", tmp_path / "claude", tmp_path / "ext"
    make_full(pb)
    write(home / "skills/motion/SKILL.md", "# Motion\n\nAnimate a promo video.\n")
    write(home / "skills/.trash/old/SKILL.md", "# Old\n\ntrashed skill\n")
    write(home / "skills/synced/bucket/inner/SKILL.md", "# Synced\n\nnested copy\n")
    write(ext / "linked/SKILL.md", "# Linked\n\nskill behind a junction\n")
    link_dir(ext / "linked", home / "skills/linked")
    link_dir(pb / "plugins/p1/skills/deploy-helper", home / "skills/dup")  # same files as the playbook skill
    good = home / "plugins/cache/m/good/1.0"
    write(good / "skills/hyper/SKILL.md", "# Hyper\n\nRender HTML to video.\n")
    write(good / "skills/deploy-helper/SKILL.md", EXTRA["plugins/p1/skills/deploy-helper/SKILL.md"])  # copy
    write(good / "agents/critic.md", "# Critic\n\nReviews pull requests.\n")
    write(good / "agents/.env", "TOKEN=decoy\n")
    write(ext / "evil/skills/bad/SKILL.md", "# Bad\n\noutside plugins\n")
    write(ext / "evil2/skills/bad2/SKILL.md", "# Bad2\n\nbehind a junction out of plugins\n")
    link_dir(ext / "evil2", home / "plugins/cache/junc")
    write(ext / "extra/foo/SKILL.md", "# Foo\n\nextra root skill\n")
    import json
    write(home / "plugins/installed_plugins.json", json.dumps({"version": 2, "plugins": {
        "good@m": [{"installPath": str(good)}], "evil@m": [{"installPath": str(ext / "evil")}],
        "junc@m": [{"installPath": str(home / "plugins/cache/junc")}]}}))
    register("fake-words", lambda cfg: FakeWords())
    return {"data_dir": tmp_path / "data", "playbook_path": str(pb), "embedder": "fake-words", "rules_min_sim": 0.2,
            "claude_home": home, "skill_roots": [str(ext / "extra")]}


def test_extra_skill_roots_dedupe_and_escape(tmp_path):
    cfg = make_home(tmp_path)
    st = playbook.index(cfg, cached(cfg))
    conn = playbook.connect(cfg["data_dir"])
    kinds = dict(conn.execute("SELECT path, kind FROM rule_file"))
    conn.close()
    extra = {k: v for k, v in kinds.items() if not k.startswith((".claude/", "plugins/", "ideas/"))}
    assert extra == {"~/.claude/skills/motion/SKILL.md": "skill", "~/.claude/skills/linked/SKILL.md": "skill",
                     "<plugin:good@m>/skills/hyper/SKILL.md": "skill", "<plugin:good@m>/agents/critic.md": "agent",
                     "<root:extra>/foo/SKILL.md": "skill"}
    assert st["files"] == 7 + 5
    assert not any(str(tmp_path) in k or ":" + chr(92) in k for k in kinds)  # labels, never the home dir
    hits = playbook.search(cfg, "render html to video", cached(cfg), kinds=["skill"])
    assert hits[0]["path"] == "<plugin:good@m>/skills/hyper/SKILL.md"
    first = playbook.format_hits(hits, cfg).split("\n", 1)[0]
    assert first.startswith(str(tmp_path / "claude/plugins/cache/m/good/1.0/skills/hyper/SKILL.md") + ":")


def test_extra_roots_never_written_and_no_stray_reads(tmp_path, monkeypatch):
    import builtins
    import hashlib
    import io
    import os
    from pathlib import Path
    cfg = make_home(tmp_path)
    tree = [p for p in tmp_path.rglob("*") if p.is_file() and "data" not in p.parts]
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tree}
    opened, real_open = [], builtins.open

    def spy(file, mode="r", *a, **k):
        opened.append((Path(os.fsdecode(file)).resolve(), mode))
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", spy)
    monkeypatch.setattr(io, "open", spy)
    playbook.index(cfg, cached(cfg))
    monkeypatch.undo()
    data = (tmp_path / "data").resolve()
    assert all(p.is_relative_to(data) for p, m in opened if any(c in m for c in "wax+"))
    assert not {p.name for p, _ in opened} & {".env", "notes.txt"}
    read = {p for p, _ in opened if not p.is_relative_to(data)}
    for bad in ("evil", "evil2", ".trash", "synced"):
        assert not any(bad in p.parts for p in read), bad
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tree} == before


def test_rrf_math():
    assert playbook.rrf(1, 1) == pytest.approx(2 / 61)
    assert playbook.rrf(None, 3) == pytest.approx(1 / 63)
    assert playbook.rrf(2, None, 0.5, 1.0) == pytest.approx(0.5 / 62)
    assert playbook.rrf(4, 9, 2.0, 0.5) == pytest.approx(2.0 / 64 + 0.5 / 69)
    assert playbook.rrf(None, None) == 0.0


def test_fts_query_sanitizer_never_breaks_match():
    import sqlite3
    assert playbook.fts_query('foo-bar: "baz" foo') == '"foo" OR "bar" OR "baz"'
    assert playbook.fts_query("") == "" and playbook.fts_query("--- : * ()") == ""
    assert playbook.fts_query("\u041d\u0430\u043f\u0438\u0448\u0438 \u0421\u041f\u0415\u0426\u0418\u0424\u0418\u041a\u0410\u0426\u0418\u042f") == '"\u043d\u0430\u043f\u0438\u0448\u0438" OR "\u0441\u043f\u0435\u0446\u0438\u0444\u0438\u043a\u0430\u0446\u0438\u044f"'
    assert playbook.fts_query(" ".join(f"w{i}" for i in range(100))).count(" OR ") == playbook.MAX_TERMS - 1
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='unicode61 remove_diacritics 2')")
    conn.execute("INSERT INTO t VALUES ('near and or not col val')")
    for q in ['say "hi" -x: col:val NEAR(a b) AND OR NOT *', "'; DROP TABLE t; --", 'a"b"c', "x^y {col}: + -",
              "\u041f\u0440\u0430\u0432\u0438\u043b\u043e: \"\u043a\u0430\u0432\u0438\u0447\u043a\u0438\" - \u0442\u0438\u0440\u0435", "caf\u00e9 na\u00efve"]:
        if playbook.fts_query(q):  # search skips MATCH for an empty query
            conn.execute("SELECT rowid FROM t WHERE t MATCH ?", (playbook.fts_query(q),)).fetchall()


def fts_rows(cfg):
    conn = playbook.connect(cfg["data_dir"])
    try:
        return conn.execute("SELECT label, line FROM fts.rule_fts ORDER BY label, line").fetchall()
    finally:
        conn.close()


def test_fts_in_sync_on_edit_and_delete(tmp_path):
    cfg, rules, _ = setup(tmp_path)
    playbook.index(cfg, cached(cfg))
    assert fts_rows(cfg) == [(".claude/rules/docker.md", 1), (".claude/rules/docker.md", 5),
                             (".claude/rules/docker.md", 13), (".claude/rules/spec.md", 3)]
    (rules / "spec.md").write_text(RULES["spec.md"] + "\n## Checks\n\nEvery requirement has a check.\n", "utf-8")
    (rules / "docker.md").unlink()
    playbook.index(cfg, cached(cfg))
    assert fts_rows(cfg) == [(".claude/rules/spec.md", 3), (".claude/rules/spec.md", 7)]


def test_fts_rebuilt_for_existing_index(tmp_path):
    cfg, _, _ = setup(tmp_path)
    playbook.index(cfg, cached(cfg))
    (tmp_path / "data" / "forge" / "rules_fts.sqlite").unlink()  # an index built before FTS existed
    assert len(fts_rows(cfg)) == 4


def test_one_hit_per_file(tmp_path):
    cfg, _, _ = setup(tmp_path)
    emb = cached(cfg)
    playbook.index(cfg, emb)
    # this test is about dedupe, so the relative cutoff is switched off (Doan, 2026-12-04)
    hits = playbook.search(dict(cfg, rules_min_sim=0.0, rules_margin=1.0),
                           "docker dockerfile compose caddy slim image spec", emb)
    paths = [h["path"] for h in hits]
    assert len(paths) == len(set(paths)) == 2


def test_floor_gates_fts_only_junk(tmp_path):
    cfg, rules, _ = setup(tmp_path)
    (rules / "junk.md").write_text("# Junk\n\nzebra " + " ".join(f"filler{c}word" for c in "abcdefghijklmnop") + "\n",
                                   "utf-8")
    emb = cached(cfg)
    playbook.index(cfg, emb)
    conn = playbook.connect(cfg["data_dir"])
    found = conn.execute("SELECT label FROM fts.rule_fts WHERE rule_fts MATCH ?", (playbook.fts_query("zebra"),)).fetchall()
    conn.close()
    assert found == [(".claude/rules/junk.md",)]  # FTS finds it ...
    assert playbook.search(dict(cfg, rules_min_sim=0.5), "zebra", emb) == []  # ... the cosine gate keeps it out
    assert playbook.search(dict(cfg, rules_min_sim=0.0), "zebra", emb)[0]["path"] == ".claude/rules/junk.md"


def test_ties_break_by_path_and_repeat_identically(tmp_path):
    rules = make_playbook(tmp_path / "pb", {"b.md": "# T\n\nalpha beta gamma\n", "a.md": "# T\n\ngamma beta alpha\n"})
    register("fake-words", lambda cfg: FakeWords())
    cfg = {"data_dir": tmp_path / "data", "playbook_path": str(tmp_path / "pb"), "embedder": "fake-words"}
    emb = cached(cfg)
    playbook.index(cfg, emb)
    first = playbook.search(cfg, "alpha beta gamma", emb)
    assert [h["path"] for h in first] == [".claude/rules/a.md", ".claude/rules/b.md"]
    assert first[0]["score"] == first[1]["score"] and rules.is_dir()  # same words: equal cosine, path decides
    assert all(playbook.search(cfg, "alpha beta gamma", emb) == first for _ in range(3))


def test_cyrillic_fts_match(tmp_path):
    cfg, rules, _ = setup(tmp_path)
    (rules / "bg.md").write_text("# \u041f\u0440\u0430\u0432\u0438\u043b\u043e\n\n\u041d\u0430\u043f\u0438\u0448\u0438 \u0441\u043f\u0435\u0446\u0438\u0444\u0438\u043a\u0430\u0446\u0438\u044f\u0442\u0430 \u043f\u0440\u0435\u0434\u0438 \u043a\u043e\u0434\u0430.\n", "utf-8")
    emb = cached(cfg)
    playbook.index(cfg, emb)
    conn = playbook.connect(cfg["data_dir"])
    found = conn.execute("SELECT label FROM fts.rule_fts WHERE rule_fts MATCH ?",
                         (playbook.fts_query("\u0421\u041f\u0415\u0426\u0418\u0424\u0418\u041a\u0410\u0426\u0418\u042f\u0422\u0410 \u043f\u0440\u0435\u0434\u0438"),)).fetchall()
    conn.close()
    assert found == [(".claude/rules/bg.md",)]
    # the fake embedder sees no Cyrillic words (cosine 0), so with the gate off FTS alone puts the file first
    hits = playbook.search(dict(cfg, rules_min_sim=-1.0), "\u0441\u043f\u0435\u0446\u0438\u0444\u0438\u043a\u0430\u0446\u0438\u044f\u0442\u0430", emb)
    assert hits[0]["path"] == ".claude/rules/bg.md" and hits[0]["fused"] > hits[1]["fused"]


def make_nested_home(tmp_path):
    """Plugins whose skills sit outside skills/*/, plus decoys that must never count."""
    import json
    home, cache = tmp_path / "claude", tmp_path / "claude/plugins/cache"
    custom, single, plain = cache / "m/custom/1", cache / "m/single/1", cache / "m/plain/1"
    write(custom / ".claude-plugin/plugin.json", json.dumps({"name": "custom", "skills": "./.claude/skills/"}))
    write(custom / ".claude/skills/alpha/SKILL.md", "# Alpha\n\nCustom path skill.\n")
    write(custom / "cli/assets/skills/alpha/SKILL.md", "# Alpha copy\n\nbundled copy\n")
    write(single / ".claude-plugin/plugin.json", json.dumps({"name": "single", "skills": ["./", "../../../../../../out"]}))
    write(single / "SKILL.md", "# Solo\n\nSingle skill plugin.\n")
    write(tmp_path / "out/leak/SKILL.md", "# Leak\n\noutside the plugin\n")
    write(plain / "skills/beta/SKILL.md", "# Beta\n\nDefault skill.\n")
    for decoy in ("examples", "tests", "node_modules/pkg", "extensions/x/skills/gamma"):
        write(plain / decoy / "SKILL.md", "# Decoy\n\nmust not count\n")
    write(home / "plugins/installed_plugins.json", json.dumps({"version": 2, "plugins": {
        f"{n}@m": [{"installPath": str(cache / "m" / n / "1")}] for n in ("custom", "single", "plain")}}))
    register("fake-words", lambda cfg: FakeWords())
    return {"data_dir": tmp_path / "data", "playbook_path": str(tmp_path / "pb"), "embedder": "fake-words",
            "claude_home": home}


def test_plugin_skills_follow_manifest_default_and_root(tmp_path):
    from mozuk.forge.lifecycle import _installed_skills
    cfg = make_nested_home(tmp_path)
    make_full(tmp_path / "pb")
    labels = {k for k in playbook.all_files(cfg) if k.startswith("<plugin:")}
    assert labels == {"<plugin:custom@m>/.claude/skills/alpha/SKILL.md", "<plugin:single@m>/SKILL.md",
                      "<plugin:plain@m>/skills/beta/SKILL.md"}
    assert not any(str(tmp_path) in k for k in labels)
    found = {(s["plugin"], s["skill"]) for s in _installed_skills(cfg)}
    assert found == {("custom@m", "alpha"), ("single@m", "single"), ("plain@m", "beta")}


@pytest.mark.parametrize("query,expect", [
    ("alpaca barley cobalt dynamo", ["wool.md"]),                     # the unrelated second is cut
    ("ember falcon garnet harbor", ["ships.md", "boats.md"]),         # the close second survives
])
def test_search_cuts_an_unrelated_second_and_keeps_a_close_one(tmp_path, query, expect):
    cfg, rules, _ = setup(tmp_path)
    for name, body in (("wool.md", "# Wool\n\nalpaca barley cobalt dynamo\n"),
                       ("far.md", "# Far\n\nalpaca quartz raven saddle tundra violin walnut yonder\n"),
                       ("ships.md", "# Ships\n\nember falcon garnet harbor\n"),
                       ("boats.md", "# Boats\n\nember falcon garnet harbor\n")):
        (rules / name).write_text(body, "utf-8")
    emb = cached(cfg)
    playbook.index(cfg, emb)
    hits = playbook.search(dict(cfg, rules_min_sim=0.1), query, emb)
    assert sorted(h["path"].rsplit("/", 1)[1] for h in hits) == sorted(expect)
