"""`mozuk mcp` starts the same stdio server as the `mozuk-mcp` command, and server.json (official MCP Registry)
matches the package: schema-valid, same name as the README marker, same version, launched as `uvx mozuk mcp`."""
import json
import re
import tomllib
import urllib.request
from pathlib import Path

import pytest

from mozuk import cli, mcp_server

ROOT = Path(__file__).resolve().parent.parent
SERVER = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))


def test_mcp_help_works(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["mcp", "--help"])
    assert e.value.code == 0
    assert "MCP server" in capsys.readouterr().out


def test_mcp_subcommand_calls_the_same_entry_as_mozuk_mcp(monkeypatch):
    calls = []
    monkeypatch.setattr(mcp_server, "main", lambda: calls.append("main"))
    assert cli.main(["mcp"]) == 0
    assert calls == ["main"]
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts["mozuk-mcp"] == "mozuk.mcp_server:main"  # still there, same function


def test_server_json_matches_the_package():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    pkg = SERVER["packages"][0]
    assert SERVER["version"] == pkg["version"] == project["version"]
    assert pkg["identifier"] == project["name"] == "mozuk"
    assert (pkg["registryType"], pkg["runtimeHint"], pkg["transport"]) == ("pypi", "uvx", {"type": "stdio"})
    assert pkg["packageArguments"] == [{"type": "positional", "value": "mcp"}]
    assert re.search(rf"mcp-name: {re.escape(SERVER['name'])}(?=\s|-->)", (ROOT / "README.md").read_text(encoding="utf-8"))


@pytest.mark.needs_network
def test_server_json_is_valid_against_the_published_schema():
    jsonschema = pytest.importorskip("jsonschema")
    with urllib.request.urlopen(SERVER["$schema"], timeout=30) as r:
        schema = json.load(r)
    jsonschema.validate(SERVER, schema)
