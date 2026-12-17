"""R6: definition snapshots. The fake secret is built at runtime from split literals."""
import random
import string

import zstandard

from mozuk.definitions import collect, definitions_for_session, link_session, snapshot_definitions

AL = string.ascii_letters + string.digits


def make_home(tmp_path):
    home = tmp_path / "home"
    (home / "agents").mkdir(parents=True)
    (home / "agents" / "a.md").write_text("agent one")
    (home / "skills" / "s1").mkdir(parents=True)
    (home / "skills" / "s1" / "SKILL.md").write_text("skill one")
    (home / "plugins" / "p" / "skills" / "ps").mkdir(parents=True)
    (home / "plugins" / "p" / "skills" / "ps" / "SKILL.md").write_text("plugin skill")
    (home / "plugins" / "p" / "agents").mkdir()
    (home / "plugins" / "p" / "agents" / "pa.md").write_text("plugin agent")
    (home / "plugins" / "node_modules" / "skills" / "x").mkdir(parents=True)
    (home / "plugins" / "node_modules" / "skills" / "x" / "SKILL.md").write_text("ignored")
    (home / "CLAUDE.md").write_text("global rules")
    proj = tmp_path / "proj"
    (proj / ".claude" / "agents").mkdir(parents=True)
    (proj / ".claude" / "agents" / "pj.md").write_text("project agent")
    (proj / "CLAUDE.md").write_text("project rules")
    return home, proj


def stored(data):
    return sorted((data / "archive" / "definitions").rglob("*.md.zst"))


def test_collect_kinds(tmp_path):
    home, proj = make_home(tmp_path)
    got = collect(home, [proj], skipped=[])
    kinds = sorted(k for k, _ in got.values())
    assert kinds == ["agent", "agent", "agent", "claude_md", "claude_md", "skill", "skill"]
    assert not any("node_modules" in p for p in got)
    assert collect(tmp_path / "nope", [tmp_path / "nope2"]) == {}


def test_change_creates_new_snapshot_and_old_survives(tmp_path):
    home, proj = make_home(tmp_path)
    data = tmp_path / "data"
    s1 = snapshot_definitions(data, home, [proj])
    link_session(data, "early", s1)
    old_files = stored(data)
    (home / "skills" / "s1" / "SKILL.md").write_text("skill two")
    s2 = snapshot_definitions(data, home, [proj])
    assert s2 != s1
    link_session(data, "late")
    link_session(data, "early", s2)  # first link wins
    assert len(stored(data)) == len(old_files) + 1
    assert all(f.exists() for f in old_files)
    early = dict(definitions_for_session(data, "early"))
    late = dict(definitions_for_session(data, "late"))
    path = str(home / "skills" / "s1" / "SKILL.md")
    assert early[path] != late[path]


def test_unchanged_sweep_is_idempotent(tmp_path):
    home, proj = make_home(tmp_path)
    data = tmp_path / "data"
    s1 = snapshot_definitions(data, home, [proj])
    files = stored(data)
    assert snapshot_definitions(data, home, [proj]) == s1
    assert stored(data) == files


def test_secret_not_stored(tmp_path):
    home, proj = make_home(tmp_path)
    secret = "gh" + "p_" + "".join(random.SystemRandom().choice(AL) for _ in range(36))
    (home / "skills" / "s1" / "SKILL.md").write_text(f"token {secret} end")
    data = tmp_path / "data"
    snapshot_definitions(data, home, [proj])
    dctx = zstandard.ZstdDecompressor()
    for f in stored(data):
        assert secret not in dctx.decompress(f.read_bytes()).decode()


def test_oversized_skipped(tmp_path):
    home, proj = make_home(tmp_path)
    (home / "agents" / "big.md").write_bytes(b"x" * 1_000_001)
    skipped = []
    got = collect(home, [proj], skipped)
    assert str(home / "agents" / "big.md") not in got
    assert any("big.md" in s for s in skipped)
    assert str(home / "agents" / "a.md") in got
