"""F30 mozuk_rules MCP tool and F33 safety. Fake embedder only, no network, no real Ollama."""
import builtins
import hashlib
import io
import os
import sqlite3
import sys
from pathlib import Path

import anyio
import pytest
from mcp import Client, StdioServerParameters

from mozuk import mcp_server
from mozuk.forge.embed import EmbedError, register
from test_forge_playbook import RULES, FakeWords, make_playbook

TESTS = Path(__file__).parent


@pytest.fixture
def env(tmp_path, monkeypatch):
    rules = make_playbook(tmp_path / "pb")
    (rules / ".env").write_text("API_KEY=decoy-not-a-secret\n", "utf-8")
    (rules / "notes.txt").write_text("not markdown\n", "utf-8")
    (tmp_path / "pb" / "CLAUDE.md").write_text("# outside the rules folder\n\nbody\n", "utf-8")
    toml = tmp_path / "config.toml"
    toml.write_text(f'playbook_path = "{(tmp_path / "pb").as_posix()}"\nembedder = "fake-words"\n'
                    f"rules_min_sim = 0.2\n"
                    f'claude_home = "{(tmp_path / "claude").as_posix()}"\n', "utf-8")  # hermetic: not the real ~/.claude
    monkeypatch.setenv("MOZUK_CONFIG", str(toml))
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    register("fake-words", lambda cfg: FakeWords())
    return tmp_path


def test_tool_in_process_shape_and_cap(env):
    out = mcp_server.mozuk_rules("write a spec before building a feature")
    first = out.split("\n", 1)[0]
    assert first.startswith(str(env / "pb" / ".claude" / "rules" / "spec.md") + ":")
    assert "| The rule | score " in first
    assert 1 <= out.count(" | score ") <= 5
    assert len(out) <= 4000
    assert mcp_server.mozuk_rules("zebra quantum violin").startswith("No playbook rule clears")


def test_tool_reports_ollama_down_as_text(env):
    class Down(FakeWords):
        def embed_docs(self, texts):
            raise EmbedError("Ollama not reachable at http://127.0.0.1:11434. Fix: start it with `ollama serve`")

    register("fake-words", lambda cfg: Down())
    out = mcp_server.mozuk_rules("anything")
    assert out.startswith("mozuk_rules error: Ollama not reachable")


def test_stdio_round_trip(env):
    code = (f"import sys; sys.path.insert(0, {str(TESTS)!r}); from test_forge_playbook import FakeWords; "
            "from mozuk.forge.embed import register; register('fake-words', lambda cfg: FakeWords()); "
            "from mozuk.mcp_server import main; main()")
    params = StdioServerParameters(command=sys.executable, args=["-c", code],
                                   env={k: os.environ[k] for k in ("MOZUK_CONFIG", "MOZUK_DATA")})

    async def run():
        async with Client(params, read_timeout_seconds=60) as c:
            tools = await c.list_tools()
            assert sorted(t.name for t in tools.tools) == ["mozuk_decisions", "mozuk_get", "mozuk_history",
                                                               "mozuk_recall", "mozuk_rules"]
            res = await c.call_tool("mozuk_rules", {"task": "dockerfile slim base image"})
            return res

    res = anyio.run(run)
    assert not res.is_error
    text = res.content[0].text
    assert "docker.md:5-12 | Dockerfile | score " in text.split("\n", 1)[0]


def test_writes_only_in_data_dir_and_reads_only_rule_md(env, monkeypatch):
    pb, data = env / "pb", env / "data"
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in pb.rglob("*") if p.is_file()}
    opened = []  # (path, mode)
    real_open, real_connect = builtins.open, sqlite3.connect

    def spy_open(file, mode="r", *a, **k):
        opened.append((Path(os.fsdecode(file)).resolve(), mode))
        return real_open(file, mode, *a, **k)

    def spy_connect(db, *a, **k):
        opened.append((Path(os.fsdecode(db)).resolve(), "sqlite"))
        return real_connect(db, *a, **k)

    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_open)
    monkeypatch.setattr(sqlite3, "connect", spy_connect)
    mcp_server.mozuk_rules("write a spec before building a feature")  # first index plus a query
    first = list(opened)
    spec = pb / ".claude" / "rules" / "spec.md"
    spec.write_text(RULES["spec.md"] + "\n## More\n\nmore text\n", "utf-8")  # the test's own edit, not recorded
    before[spec] = hashlib.sha256(spec.read_bytes()).hexdigest()
    opened[:] = first
    mcp_server.mozuk_rules("dockerfile")  # re-index after the edit plus a query
    monkeypatch.undo()

    assert any(p == spec.resolve() for p, _ in opened) and any(m == "sqlite" for _, m in opened)
    rules = (pb / ".claude" / "rules").resolve()
    for p, mode in opened:
        if mode == "sqlite" or any(c in mode for c in "wax+"):
            assert p.is_relative_to(data.resolve()), (p, mode)
        elif p.is_relative_to(pb.resolve()):
            assert p.parent == rules and p.suffix == ".md", p
    assert not any(p.name == ".env" for p, _ in opened)
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in pb.rglob("*") if p.is_file()} == before


def test_tool_kinds_parameter(env):
    from test_forge_playbook import EXTRA
    for rel, t in EXTRA.items():
        (env / "pb" / rel).parent.mkdir(parents=True, exist_ok=True)
        (env / "pb" / rel).write_text(t, "utf-8")
    assert "fixer.md" not in mcp_server.mozuk_rules("fixes flaky pytest fixtures")
    out = mcp_server.mozuk_rules("fixes flaky pytest fixtures", kinds=["agent"])
    assert out.split("\n", 1)[0].startswith(str(env / "pb" / "plugins" / "p1" / "agents" / "fixer.md") + ":")
    assert mcp_server.mozuk_rules("x", kinds=["secrets"]).startswith("mozuk_rules error: unknown kinds")


def test_reads_only_the_kind_globs(env, monkeypatch):
    from test_forge_playbook import EXTRA
    pb = env / "pb"
    for rel, t in EXTRA.items():
        (pb / rel).parent.mkdir(parents=True, exist_ok=True)
        (pb / rel).write_text(t, "utf-8")
    decoys = ["plugins/p1/.env", "plugins/p1/notes.txt", "plugins/p1/README.md", "plugins/p1/skills/deploy-helper/extra.md",
              "plugins/p1/agents/sub/deep.md", "ideas/sub/nested.md", "plugins/p1/skills/SKILL.md"]
    for rel in decoys:
        (pb / rel).parent.mkdir(parents=True, exist_ok=True)
        (pb / rel).write_text("SECRET_TOKEN=decoy\n", "utf-8")
    allowed = {(pb / rel).resolve() for rel in list(EXTRA) + [f".claude/rules/{n}" for n in RULES]}
    read = set()
    real_open = builtins.open

    def spy_open(file, mode="r", *a, **k):
        p = Path(os.fsdecode(file)).resolve()
        if p.is_relative_to(pb.resolve()):
            assert not any(c in mode for c in "wax+"), (p, mode)
            read.add(p)
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_open)
    for kinds in (None, ["rule", "skill", "agent", "catalog", "idea"]):
        mcp_server.mozuk_rules("anything at all", kinds=kinds)
    monkeypatch.undo()
    assert read == allowed
