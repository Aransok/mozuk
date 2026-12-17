"""Honest mode: the public rules pack installs, uninstalls, and holds nothing personal."""
import re

from mozuk import cli, rules_pack
from mozuk.private import personal_needles

# The private playbook's personal terms: owner and account names, own projects, money, local language and habits.
# Kept generic on purpose (no real values beyond what the private versions already show in this lab repo).
PERSONAL = ["doan", "aransok", "broffice", "pitstop", "adicars", "ember", "reelbound", "mozuk-lab", "claude-playbook",
            "eur", "€", "bulgarian", "cyrillic", "latin-letter", "caveman", "tailscale", "playbook", "my folder",
            "gmail", "swarm", "haiku", "opus", "sonnet"]


def test_pack_has_the_five_rules():
    assert [f.stem for f in rules_pack.files()] == ["confidence-labels", "history-first", "honest-partner",
                                                     "receipts", "verification"]


def test_public_pack_contains_no_personal_terms():
    needles = personal_needles()
    for f in rules_pack.files():
        text = f.read_text("utf-8")
        low = text.lower()
        for term in PERSONAL:
            assert not re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", low), (f.name, term)
        for n in needles:
            assert n not in low, (f.name, "machine-personal value")
        assert text.isascii(), f.name  # plain ASCII: no smart quotes or dashes


def test_install_writes_prefixed_files_and_no_honest_removes_only_them(tmp_path, monkeypatch, capsys):
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "mine.md").write_text("the user's own rule", "utf-8")
    monkeypatch.setattr(cli, "load_config", lambda: {"claude_home": tmp_path})
    monkeypatch.setattr(cli, "run_install_import", lambda *a: 0)  # the history import has its own test
    assert cli.main(["install"]) == 0
    assert sorted(p.name for p in rules.iterdir()) == ["mine.md"] + sorted(
        "mozuk-" + f.name for f in rules_pack.files())
    assert "honest mode on: 5 rule files" in capsys.readouterr().out
    assert cli.main(["install", "--no-honest"]) == 0
    assert [p.name for p in rules.iterdir()] == ["mine.md"]


def test_session_start_section_follows_the_handoff_switch(tmp_path, monkeypatch):
    text = next(f for f in rules_pack.files() if f.stem == "history-first").read_text("utf-8")
    assert "## Session start" in text and "mozuk_history" in text.split("## Session start")[1]
    assert "start of a session" in text
    target = tmp_path / "rules" / "mozuk-history-first.md"
    rules_pack.install(tmp_path, handoff=True)
    assert "## Session start" in target.read_text("utf-8")
    rules_pack.install(tmp_path, handoff=False)  # a rerun with it off removes the old section
    off = target.read_text("utf-8")
    assert "## Session start" not in off
    assert off.startswith("# History first") and "Why: code and specs" in off
    cfg = tmp_path / "config.toml"
    cfg.write_text("[handoff]\nenabled = false\n", "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg))
    rules_pack.install(tmp_path)  # no argument: the config decides
    assert "## Session start" not in target.read_text("utf-8")
    cfg.write_text("[handoff]\nenabled = true\n", "utf-8")
    rules_pack.install(tmp_path)
    assert "## Session start" in target.read_text("utf-8")
