import json

from mozuk import cli
from mozuk.forge import tags
from mozuk.forge.tags import LIST_FIELDS, review_path, run_tags, tags_path

CATALOG = """# Toolbox catalog

## UI and design

### draw (me/draw) | Installed | MIT
Draws diagrams from text. Second sentence.
- Use it for: pictures.
- Tags: [quality] [cheaper]

## Feed batch 2026-10-28 (screenshots)

### kit (me/kit) | Recommended | MIT
A starter kit. Tags: scaffolding, templates
"""
BG = "рисуване"


def _put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def _skill(desc, name="draw", body="BODY-NEVER-SENT"):
    return f"---\nname: {name}\ndescription: {desc}\n---\n{body}\n"


def _setup(tmp_path):
    home = tmp_path / "home" / ".claude"
    root = home / "plugins" / "cache" / "kit"
    _put(root / ".claude-plugin" / "plugin.json", {"name": "kit", "description": "Kit plugin"})
    _put(root / ".mcp.json", {"mcpServers": {"magic": {"command": "SECRET-CMD", "env": {"K": "SECRET-ENV"},
                                                       "tools": [{"name": "spark", "description": "Makes sparks"}]}}})
    _put(root / "skills" / "paint" / "SKILL.md", _skill("Paints. password=hunter2hunter2", "paint"))
    _put(home / "skills" / "draw" / "SKILL.md", _skill("Draws things"))
    _put(home / "plugins" / "installed_plugins.json",
         {"plugins": {"kit@market": [{"installPath": str(root), "version": "1.0.0"}]}})
    _put(home.parent / ".claude.json",
         {"mcpServers": {"wolf": {"url": "https://SECRET-URL", "headers": {"A": "SECRET-HEAD"}}},
          "projects": {"p": {"mcpServers": {"proj-srv": {"command": "x"}}}}})
    _put(tmp_path / "playbook" / "plugins" / "toolbox" / "skills" / "toolbox" / "catalog.md", CATALOG)
    return {"claude_home": home, "data_dir": tmp_path / "data", "playbook_path": tmp_path / "playbook"}


class Fake:
    def __init__(self):
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return json.dumps({t["id"]: {f: [f"{f}-w", BG] if f in LIST_FIELDS else f"{f} from haiku" for f in t["ask"]}
                           for t in batch_of(prompt)})

    def asked(self, tool_id):
        """The ask lists sent for this tool, one per call that included it."""
        return [t["ask"] for p in self.prompts for t in batch_of(p) if t["id"] == tool_id]

    def ids(self):
        return {t["id"] for p in self.prompts for t in batch_of(p)}


def batch_of(prompt):
    return json.loads(prompt.split("Tools:\n", 1)[1])


def _rows(cfg):
    return json.loads(tags_path(cfg["data_dir"]).read_text("utf-8"))


IDS = {"skill:draw", "skill:paint", "plugin:kit", "mcp:wolf", "mcp:proj-srv", "mcp:plugin_kit_magic"}


def test_index_covers_install_tree_and_sends_only_allowed_input(tmp_path):
    cfg, fake = _setup(tmp_path), Fake()
    rep = run_tags(cfg, fake)
    rows = _rows(cfg)
    assert set(rows) == IDS and rep["found"] == {"skill": 2, "plugin": 1, "mcp": 3}
    assert all(r["hash"] and r["date"] and r["source"] == "haiku" for r in rows.values())
    assert rows["plugin:kit"]["version"] == "1.0.0"
    sent = "".join(fake.prompts)
    assert "Makes sparks" in sent and "name: paint" in sent
    for secret in ("SECRET-", "hunter2hunter2", "BODY-NEVER-SENT"):
        assert secret not in sent


def test_unchanged_makes_no_call_and_version_bump_makes_one(tmp_path):
    cfg, fake = _setup(tmp_path), Fake()
    run_tags(cfg, fake)
    assert len(fake.prompts) == 1 and fake.ids() == IDS  # one batch
    for new_only in (False, True):
        again = Fake()
        run_tags(cfg, again, new_only=new_only)
        assert again.prompts == []
    path = cfg["claude_home"] / "plugins" / "installed_plugins.json"
    path.write_text(path.read_text("utf-8").replace("1.0.0", "1.1.0"), encoding="utf-8")
    bumped = Fake()
    run_tags(cfg, bumped, new_only=True)
    assert len(bumped.prompts) == 1 and bumped.ids() == {"plugin:kit"}


def test_catalog_fields_are_not_asked(tmp_path):
    cfg, fake = _setup(tmp_path), Fake()
    run_tags(cfg, fake)
    (draw,), (kit,) = fake.asked("skill:draw"), fake.asked("plugin:kit")
    assert "purpose" not in draw and "domain" not in draw
    assert "keywords_en" in draw and "keywords_bg" in draw  # [quality] [cheaper] are not keywords
    assert "purpose" not in kit and "keywords_en" not in kit
    assert "domain" in kit  # a dated batch heading is not a domain
    rows = _rows(cfg)
    assert rows["skill:draw"]["tags"]["purpose"] == "Draws diagrams from text."
    assert rows["skill:draw"]["tags"]["domain"] == "UI and design"
    assert rows["plugin:kit"]["tags"]["keywords_en"] == ["scaffolding", "templates"]
    assert rows["plugin:kit"]["tags"]["keywords_bg"] == ["keywords_bg-w", BG]


def test_edit_wins_survives_retag_until_cleared(tmp_path):
    cfg = _setup(tmp_path)
    run_tags(cfg, Fake())
    md = review_path(cfg["data_dir"])
    text = md.read_text("utf-8")
    assert all(f"## {i}\n" in text for i in IDS)
    md.write_text(text.replace("purpose: A starter kit.", "purpose: my own words"), encoding="utf-8")  # beats catalog
    edited = "plugin:kit"
    path = cfg["claude_home"] / "plugins" / "installed_plugins.json"
    path.write_text(path.read_text("utf-8").replace("1.0.0", "2.0.0"), encoding="utf-8")
    for _ in range(2):
        fake = Fake()
        run_tags(cfg, fake)
        row = _rows(cfg)[edited]
        assert row["source"] == "doan" and row["tags"]["purpose"] == "my own words"
        assert not fake.asked(edited)
        assert "purpose: my own words" in md.read_text("utf-8")
    block = f"## {edited}\nsource: "
    md.write_text(md.read_text("utf-8").replace(block + "doan", block + "clear"), encoding="utf-8")
    run_tags(cfg, Fake())
    row = _rows(cfg)[edited]
    assert row["source"] != "doan" and "my own words" not in md.read_text("utf-8")


def test_bad_reply_is_retried_and_failures_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(tags, "BATCH", 1)
    cfg = _setup(tmp_path)
    calls = []
    rep = run_tags(cfg, lambda p: calls.append(p) or "Sure! {}")
    assert len(calls) == tags.MAX_FAILS and rep["failed"] == 3 and rep["left"] == len(IDS) - 3
    fake = Fake()
    run_tags(cfg, fake, new_only=True)
    assert len(fake.prompts) == len(IDS) and fake.ids() == IDS


def test_dry_run_cli_calls_and_writes_nothing(tmp_path, monkeypatch, capsys):
    cfg = _setup(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(tags, "claude_runner", lambda *a: (_ for _ in ()).throw(AssertionError("called")))
    assert cli.main(["forge", "tags", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would tag skill:draw: task_types, keywords_en, keywords_bg" in out
    assert "catalog_covered=2 tools=6 calls=1" in out
    assert not cfg["data_dir"].exists()


def test_default_runner_cuts_setting_sources(monkeypatch):
    seen = []
    monkeypatch.setattr(tags, "claude_runner", lambda prompt, extra=(): seen.append(extra) or "")
    tags.haiku_runner("x")
    assert seen == [("--setting-sources", "")]


def test_tools_are_sent_in_batches(tmp_path, monkeypatch):
    monkeypatch.setattr(tags, "BATCH", 4)
    cfg, fake = _setup(tmp_path), Fake()
    rep = run_tags(cfg, fake)
    assert [len(batch_of(p)) for p in fake.prompts] == [4, 2] and rep["tagged"] == 6 and rep["calls"] == 2


def test_default_batch_size():
    assert 15 <= tags.BATCH <= 20


def test_a_partial_reply_keeps_the_good_tools_only(tmp_path):
    cfg, fake = _setup(tmp_path), Fake()

    def partial(prompt):
        reply = json.loads(fake(prompt))
        reply.pop("mcp:wolf")
        reply["skill:draw"] = {"keywords_en": "not a list"}
        reply["unknown:tool"] = {}
        return json.dumps(reply)
    rep = run_tags(cfg, partial)
    assert rep["tagged"] == 4 and rep["failed"] == 2 and "unknown:tool" not in _rows(cfg)
    again = Fake()
    run_tags(cfg, again, new_only=True)
    assert again.ids() == {"mcp:wolf", "skill:draw"}


def test_exported_mcp_descriptions_are_read_and_add_missing_servers(tmp_path):
    cfg, fake = _setup(tmp_path), Fake()
    _put(cfg["data_dir"] / "forge" / "mcp-tools.json",
         {"mcp:wolf": {"description": "Math engine. password=hunter2hunter2",
                       "tools": [{"name": "solve", "description": "Solves"}]},
          "mcp:claude_ai_Mail": {"name": "claude.ai Mail", "tools": [{"name": "send"}]}})
    run_tags(cfg, fake)
    sent = {t["id"]: t for p in fake.prompts for t in batch_of(p)}
    assert sent["mcp:wolf"]["mcp_tools"] == [{"name": "solve", "description": "Solves"}]
    assert "Math engine" in sent["mcp:wolf"]["description"] and "hunter2hunter2" not in "".join(fake.prompts)
    assert sent["mcp:claude_ai_Mail"]["mcp_tools"] == [{"name": "send"}]
    assert "Makes sparks" in json.dumps(sent["mcp:plugin_kit_magic"])  # the config's own list stays


# ---- agents are tools too (Doan 2026-12-04)

def test_agents_of_plugins_the_user_and_exported_builtins_are_tagged(tmp_path):
    cfg, fake = _setup(tmp_path), Fake()
    home = cfg["claude_home"]
    mine = home / "agents" / "helper.md"
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_text("---\nname: helper\ndescription: Helps with chores\n---\nbody\n", encoding="utf-8")
    inst = home / "plugins" / "cache" / "crew"
    (inst / "agents").mkdir(parents=True)
    (inst / "agents" / "scout.md").write_text("---\nname: scout\ndescription: Finds code\n---\n", encoding="utf-8")
    reg = home / "plugins" / "installed_plugins.json"
    d = json.loads(reg.read_text("utf-8")) if reg.is_file() else {"plugins": {}}
    d["plugins"]["crew@market"] = [{"installPath": str(inst), "version": "1"}]
    reg.write_text(json.dumps(d), encoding="utf-8")
    _put(cfg["data_dir"] / "forge" / "mcp-tools.json",
         {"agent:fork": {"description": "Forks the session with its whole context"}})
    run_tags(cfg, fake)
    sent = {t["id"]: t for p in fake.prompts for t in batch_of(p)}
    assert sent["agent:helper"]["description"] == "Helps with chores"
    assert sent["agent:crew:scout"]["description"] == "Finds code"
    assert "whole context" in sent["agent:fork"]["description"]
    assert _rows(cfg)["agent:crew:scout"]["kind"] == "agent"
