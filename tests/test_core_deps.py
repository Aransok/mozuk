"""A plain install (no extras) must be able to start the CLI and the MCP server."""
import re
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _name(req):
    return re.split(r"[\s<>=!~;\[]", req, maxsplit=1)[0].lower().replace("_", "-")


def _extras(req):
    m = re.search(r"\[([^\]]+)\]", req.split(";")[0])
    return {e.strip() for e in m.group(1).split(",")} if m else set()


def _closure(reqs):
    """Distributions a plain install of reqs brings in, following requested extras."""
    seen, todo = set(), [(_name(r), _extras(r)) for r in reqs]
    while todo:
        n, extras = todo.pop()
        if (n, frozenset(extras)) in seen:
            continue
        seen.add((n, frozenset(extras)))
        try:
            sub = metadata.requires(n) or []
        except metadata.PackageNotFoundError:
            continue
        for r in sub:
            extra = re.search(r"""extra\s*==\s*["']([^"']+)""", r)
            if extra is None or extra.group(1) in extras:
                todo.append((_name(r), _extras(r)))
    return {n for n, _ in seen}


def _loaded(code):
    out = subprocess.run([sys.executable, "-c", code + "; print(' '.join({m.split('.')[0] for m in sys.modules}))"],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-800:]
    return set(out.stdout.split())


def test_cli_and_mcp_server_import_only_core_dependencies():
    allowed = _closure(tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"])
    # modules a site .pth preloads at startup (setuptools' _distutils_hack) are not ours
    mods = _loaded("import sys, mozuk.cli, mozuk.mcp_server") - _loaded("import sys")
    dists = metadata.packages_distributions()
    used = {d.lower().replace("_", "-") for m in mods if m not in sys.stdlib_module_names and m != "mozuk"
            for d in dists.get(m, [])}
    assert used - allowed == set(), f"imported at load time but not core dependencies: {sorted(used - allowed)}"
