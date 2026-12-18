"""Forge G: big moments and the working guide (specs/forge-guide.md G1-G4). Local, no model, no network."""
import os
from pathlib import Path

import pytest
from conftest import text_reply, user, write_jsonl
from mozuk import hook
from mozuk.archive import archive_tree
from mozuk.forge import guide
from mozuk.forge.parse import parse_archive


# ---------------------------------------------------------------- G1 classify

@pytest.mark.parametrize("text,kind", [
    ("perfect, thanks", "delight"), ("dope", "delight"), ("перфектно", "delight"), ("tochno taka bro", "delight"),
    ("this is too colourful", "ui_reject"), ("не ми харесва", "ui_reject"), ("looks cheap", "ui_reject"),
    ("the 2nd one", "pick"), ("go with option b", "pick"),
    ("always use EUR for prices", "rule"), ("from now on write tests first", "rule"), ("винаги пиши тестове", "rule"),
    ("never use em dashes", "avoid_rule"), ("pls don't ever push without asking", "avoid_rule"),
])
def test_classify_finds_each_kind(text, kind):
    assert kind in [k for k, _ in guide.classify(text)]


@pytest.mark.parametrize("text", [
    "not perfect, the button is wrong", "it never works on windows when I run it", "fix the colour of the header",
    "can you make the page faster and also check that the tests pass and the build is green and the deploy works "
    "and the docs are updated and the changelog has an entry and the version is bumped, perfect would be great",
])
def test_classify_ignores_lookalikes(text):
    kinds = [k for k, _ in guide.classify(text)]
    assert "delight" not in kinds and "rule" not in kinds and "avoid_rule" not in kinds


# ---------------------------------------------------------------- fixtures: sessions in fake projects

def _sess(root, proj_dir, cwd, sid, turns):
    objs = []
    for who, text in turns:
        o = user(sid, text) if who == "u" else text_reply(sid, text)
        o["cwd"] = cwd
        objs.append(o)
    write_jsonl(root / proj_dir / f"{sid}.jsonl", objs)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    root, shop = tmp_path / "projects", tmp_path / "shop"
    shop.mkdir()
    (shop / "CLAUDE.md").write_text("# Shop\n- Prices are always in EUR in this shop.\n")
    cwd = str(shop)
    _sess(root, "shop", cwd, "s-1", [("u", "make the landing hero with a gradient"), ("a", "done"),
                                     ("u", "too colourful"), ("a", "toned down"),
                                     ("u", "build the pricing table with three plans"), ("a", "built"),
                                     ("u", "perfect")])
    _sess(root, "shop", cwd, "s-2", [("u", "redo the footer"), ("a", "done"), ("u", "still too colourful"),
                                     ("a", "fixed"), ("u", "build the pricing table with monthly plans"),
                                     ("a", "built"), ("u", "dope"), ("u", "never use em dashes in copy"),
                                     ("u", "always use EUR for prices")])
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    cfg = {"data_dir": data, "claude_home": tmp_path / "claude", "projects_root": root, "forge": {"guide": True}}
    return cfg, shop


def _draft(cfg):
    pend = Path(cfg["data_dir"]) / "forge" / "pending"
    return {p.stem: p.read_text() for p in pend.glob("guide-*.md")}


# ---------------------------------------------------------------- G2 drafts

def test_draft_has_evidence_limits_and_skips_claude_md_repeats(world):
    cfg, shop = world
    r = guide.draft_all(cfg)
    assert r["moments"] >= 6 and len(r["drafts"]) == 1
    text = _draft(cfg)[r["drafts"][0]]
    assert "Avoid in UI: too colourful" in text and "2 moments" in text
    assert "Worked well: build the pricing table" in text
    assert "never use em dashes in copy" in text and "said as a rule" in text
    assert "always use EUR for prices" not in text  # CLAUDE.md already says it
    project, lines = guide.parse_draft(text)
    assert Path(project) == shop and len(lines) <= guide.MAX_LINES and len(text.encode()) <= guide.MAX_BYTES
    assert guide.check(text) == []


def test_single_weak_moment_is_not_a_line(world):
    cfg, _ = world
    secs = guide.lines_for(cfg, "", [{"kind": "ui_reject", "span": "too dark", "ts": "", "context": ""}])
    assert secs.get("Avoid", []) == []


def test_global_guide_needs_three_projects(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    root = tmp_path / "projects"
    for i in range(3):
        d = tmp_path / f"p{i}"
        d.mkdir()
        _sess(root, f"p{i}", str(d), f"g-{i}", [("u", "never push without asking me first")])
    data = tmp_path / "data"
    archive_tree(root, data)
    parse_archive(data)
    r = guide.draft_all({"data_dir": data, "claude_home": tmp_path / "c", "forge": {"guide": True}})
    assert "guide-global" in r["drafts"]
    assert "seen in 3 projects" in _draft({"data_dir": data})["guide-global"]


def test_draft_text_is_scrubbed(world):
    cfg, _ = world
    key = "sk_" + "live_" + "GuideCanary1234567xyz"
    secs = {"Conventions": [(f"always use {key} for the shop", "1 moment")]}
    text = guide.render("", secs, cfg["data_dir"])
    assert key not in text and "[SECRET:" in text


# ---------------------------------------------------------------- G3 approve / reject

def _approve(cfg, name, answers, tty=True):
    it, out = iter(answers), []
    rc = guide.approve(cfg, name, ask=lambda _p: next(it), out=out.append, tty=tty)
    return rc, "\n".join(out)


def test_approve_needs_terminal(world):
    cfg, _ = world
    name = guide.draft_all(cfg)["drafts"][0]
    assert _approve(cfg, name, [], tty=False)[0] == 2
    assert name in _draft(cfg)


def test_approve_line_by_line_writes_block_once(world):
    cfg, shop = world
    name = guide.draft_all(cfg)["drafts"][0]
    n = len(guide.parse_draft(_draft(cfg)[name])[1])
    answers = ["y", "n", "e", "Keep hero gradients subtle"] + ["y"] * n
    rc, out = _approve(cfg, name, answers)
    assert rc == 0 and name not in _draft(cfg)
    md = (shop / "CLAUDE.md").read_text()
    assert md.startswith("# Shop\n- Prices are always in EUR") and md.count(guide.BEGIN) == 1
    assert "Keep hero gradients subtle" in md and "<!--" not in md.split(guide.BEGIN)[1].split(guide.END)[0]
    block_before = md
    guide.draft_all(cfg)  # dropped and kept lines are not proposed again
    assert _draft(cfg) == {}
    assert (shop / "CLAUDE.md").read_text() == block_before


def test_quit_keeps_the_rest_pending(world):
    cfg, shop = world
    name = guide.draft_all(cfg)["drafts"][0]
    _approve(cfg, name, ["y", "q"])
    assert name in _draft(cfg) and (shop / "CLAUDE.md").read_text().count("- ") >= 2


def test_reject_drops_all_lines_for_good(world, capsys):
    cfg, _ = world
    name = guide.draft_all(cfg)["drafts"][0]
    assert guide.reject(cfg, name) == 0
    assert guide.draft_all(cfg)["drafts"] == []


def test_bad_names_refused(world):
    cfg, _ = world
    assert _approve(cfg, "guide-../../x", [])[0] == 2
    assert guide.reject(cfg, "guide-nope") == 2


def test_pending_list_and_notice_include_guides(world):
    cfg, _ = world
    name = guide.draft_all(cfg)["drafts"][0]
    assert (name, "guide") in [(n, k) for n, k, _ in hook.pending_drafts(Path(cfg["data_dir"]))]
    assert name in hook.pending_notice(Path(cfg["data_dir"]))
    from mozuk.forge import approve
    assert [r for r in approve.show(cfg["data_dir"]) if r[0] == name][0][3] == 0


# ---------------------------------------------------------------- G4 weekly

def test_weekly_off_by_default_and_due_once_a_week(world, tmp_path):
    cfg, _ = world
    assert not guide.weekly_due({**cfg, "forge": {}})
    assert guide.weekly_due(cfg)
    assert guide.weekly(cfg) == 0
    assert not guide.weekly_due(cfg)
    s = guide.stamp(cfg["data_dir"])
    old = s.stat().st_mtime - guide.WEEK - 1
    os.utime(s, (old, old))
    assert guide.weekly_due(cfg)


def test_session_start_spawns_weekly_when_due(tmp_path, monkeypatch):
    (tmp_path / "on.toml").write_text("[forge]\nguide = true\n")
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "on.toml"))
    calls = []
    monkeypatch.setattr(hook, "_spawn", lambda d, args=("archive",): calls.append(args) or type("P", (), {"pid": 1})())
    from mozuk import ram
    monkeypatch.setattr(ram, "free_ram", lambda: 16 * 1024 ** 3)
    hook.session_start()
    assert calls == [("forge", "weekly")]
    hook.lock_path(tmp_path / "data").unlink()
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    hook.session_start()
    assert calls[-1] == ("archive",)


def _errfix(data, rows):
    import sqlite3
    from mozuk import errfix
    (data / "errfix").mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(data / "errfix" / "errfix.sqlite")
    c.executescript(errfix.SCHEMA)
    c.executemany("INSERT INTO errfix(id, sig, generic, project, ts, excerpt, fix) VALUES(?,?,?,?,?,?,?)", rows)
    c.commit()
    c.close()


def test_traps_need_a_recurring_real_error(tmp_path):
    """From Doan's first real draft (15 Dec): guardrail text, bare test counts and one-off errors were proposed."""
    data, p = tmp_path / "data", "c:/my folder/addon"
    real = "error: route human_northshire_1_10: step 19: x must be 0..100"
    _errfix(data, [
        ("1", "s1", 0, p, "2026-11-27", real, "changed command: added sed fix"),
        ("2", "s1", 0, p, "2026-12-01", real, "changed command: added sed fix"),
        ("3", "s2", 0, p, "2026-11-27", "Do not try to work around this rule with a different command; ask the user",
         "no edits or commands recorded"),
        ("4", "s2", 0, p, "2026-11-28", "Do not try to work around this rule with a different command; ask the user",
         "changed command"),
        ("5", "s3", 0, p, "2026-11-27", "0 passed, 1 failed", "changed command: added python tests/run.py"),
        ("6", "s3", 0, p, "2026-11-28", "0 passed, 1 failed", "changed command: added python tests/run.py"),
        ("7", "s4", 0, p, "2026-11-27", "unexpected EOF while looking for matching quote", "changed command: quoting"),
        ("8", "s5", 1, p, "2026-11-27", "generic short error text here", "changed command: x"),
        ("9", "s5", 1, p, "2026-11-28", "generic short error text here", "changed command: x"),
    ])
    traps = guide._traps({"data_dir": data}, p)
    assert len(traps) == 1 and "human_northshire" in traps[0][0] and "seen 2 times" in traps[0][1]
