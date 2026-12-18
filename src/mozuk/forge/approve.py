# SPDX-License-Identifier: AGPL-3.0-or-later
"""F28 approval of pending Forge drafts into claude-playbook: show, approve, reject, and the one-time setup text.

approve writes only into the playbook's plugins/forge/ (skills, agents) or .claude/rules/ (rules plus one row in
00-map.md) or vault/snippets/ (vault drafts), commits exactly the paths it wrote, never pushes, and undoes every
write (and its commit) when a later step fails. Nothing here installs a plugin or registers a marketplace: `setup_lines` prints those commands.
"""
import json
import shutil
import subprocess
from pathlib import Path

from mozuk.forge import vaultprop
from mozuk.forge.draft import NAME, check_agent, check_rule, ledger, ledger_add, validate_skill
from mozuk.forge.lifecycle import _plugin_installed_at
from mozuk.forge.playbook import playbook_root
from mozuk.hook import pending_drafts

MARKETPLACE = "claude-playbook"
PLUGIN = f"forge@{MARKETPLACE}"
REFRESH = (["plugin", "marketplace", "update", MARKETPLACE], ["plugin", "update", PLUGIN])
SKELETON = {"name": "forge", "version": "0.0.0",
            "description": "Skills and agents approved from Mozuk Forge drafts.", "author": {"name": "Aransok"}}
MARKET_ENTRY = {"name": "forge", "source": "./plugins/forge",
                "description": "Skills and agents approved from Mozuk Forge drafts"}


class Refused(Exception):
    pass


def find(data_dir, name):
    """(name, kind, path) of one pending draft; `x` and `forge-x` both name forge-x, vault drafts are vault-x."""
    if not vaultprop.NAME.match(name):
        name = name if name.startswith("forge-") else f"forge-{name}"
        if not NAME.match(name):
            raise Refused(f"not a forge name: {name}")
    for n, kind, p in pending_drafts(Path(data_dir)):
        if n == name:
            return n, kind, p
    raise Refused(f"no pending draft {name}")


def problems(kind, path):
    if kind == "skill":
        return validate_skill(path)
    text = path.read_text(encoding="utf-8")
    if kind == "vault":
        return vaultprop.check_pending(text)
    if kind == "guide":
        from mozuk.forge import guide
        return guide.check(text)
    return check_rule(text) if kind == "rule" else check_agent(text)


def show(data_dir):
    """[(name, kind, path, number of problems)] of every pending draft."""
    return [(n, kind, p, len(problems(kind, p))) for n, kind, p in pending_drafts(Path(data_dir))]


def _git(root, *args):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if r.returncode:
        raise Refused(f"git {args[0]} failed")
    return r.stdout.strip()


def _claude(*args):
    r = subprocess.run([shutil.which("claude") or "claude", *args], stdin=subprocess.DEVNULL, capture_output=True,
                       text=True)
    if r.returncode:
        raise Refused(f"claude {' '.join(args)} failed")


def _bump(manifest):
    """New plugin.json bytes with the patch version raised, in the file's own line endings."""
    old = manifest.read_bytes() if manifest.exists() else None
    data = json.loads(old) if old else dict(SKELETON)
    a, b, c = (int(x) for x in data["version"].split("."))
    data["version"] = f"{a}.{b}.{c + 1}"
    nl = "\r\n" if old and b"\r\n" in old else "\n"
    return (json.dumps(data, indent=2) + "\n").replace("\n", nl).encode(), data["version"]


def _map_row(map_path, name, when):
    """00-map.md bytes with one table row added after the last table line."""
    raw = map_path.read_bytes()
    nl = "\r\n" if b"\r\n" in raw else "\n"
    lines = raw.decode("utf-8").split(nl)
    last = max(i for i, ln in enumerate(lines) if ln.startswith("|"))
    lines.insert(last + 1, f"| {name}.md | {when.replace('|', '/')} |")
    return nl.join(lines).encode("utf-8")


def _write_all(root, writes, message, after=()):
    """Write {path: bytes}, commit exactly those paths, then run `after`. On any failure restore every path, drop
    the directories this created, undo the commit, and re-raise."""
    old = {p: p.read_bytes() if p.exists() else None for p in writes}
    new_dirs = sorted({d for p in writes for d in p.parents if d.is_relative_to(root) and not d.exists()},
                      key=lambda d: -len(d.parts))
    rel = [p.relative_to(root).as_posix() for p in writes]
    committed = False
    try:
        for p, data in writes.items():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        _git(root, "add", "--", *rel)
        _git(root, "commit", "-q", "-m", message, "--", *rel)
        committed = True
        for step in after:
            step()
        return _git(root, "rev-parse", "--short", "HEAD")
    except Exception:
        if committed:
            subprocess.run(["git", "-C", str(root), "reset", "-q", "--soft", "HEAD~1"], capture_output=True)
        subprocess.run(["git", "-C", str(root), "reset", "-q", "--", *rel], capture_output=True)
        for p, data in old.items():
            if data is None:
                p.unlink(missing_ok=True)
            else:
                p.write_bytes(data)
        for d in new_dirs:
            try:
                d.rmdir()
            except OSError:
                pass
        raise


def approve(cfg, name):
    """-> dict(name, kind, dest, commit, version, refreshed). Raises Refused with a short reason."""
    data_dir, root = Path(cfg["data_dir"]), playbook_root(cfg)
    name, kind, src = find(data_dir, name)
    errs = problems(kind, src)
    if errs:
        raise Refused(f"{name} is not valid: {len(errs)} problems")
    if not (root / ".git").exists():
        raise Refused(f"playbook is not a git repo: {root}")
    out = {"name": name, "kind": kind, "version": None, "refreshed": False}
    if kind == "vault":
        try:
            dest, data = vaultprop.destination(cfg, name, src)
        except vaultprop.VaultError as e:
            raise Refused(str(e)) from e
        out["commit"] = _write_all(root, {dest: data}, f"vault: add {dest.parent.name}/{dest.stem}")
    elif kind == "rule":
        dest, map_path = root / ".claude" / "rules" / f"{name}.md", root / ".claude" / "rules" / "00-map.md"
        if not map_path.is_file():
            raise Refused(f"rule map not found: {map_path}")
        if dest.exists() or f"| {name}.md |" in map_path.read_text(encoding="utf-8"):
            raise Refused(f"{name} already exists in {dest.parent}")
        text = src.read_bytes()
        when = next(ln.split(":", 1)[1].strip() for ln in text.decode("utf-8").splitlines()
                    if ln.startswith("Context:"))  # validated above, so the Context line exists
        out["commit"] = _write_all(root, {dest: text, map_path: _map_row(map_path, name, when)},
                                   f"forge: add rule {name} v1")
    else:
        plugin = root / "plugins" / "forge"
        if (plugin / "skills" / name).exists() or (plugin / "agents" / f"{name}.md").exists():
            raise Refused(f"{name} already exists in {plugin}")
        if kind == "skill":
            dest = plugin / "skills" / name
            writes = {dest / f.name: f.read_bytes() for f in sorted(src.iterdir()) if f.is_file()}
        else:
            dest = plugin / "agents" / f"{name}.md"
            writes = {dest: src.read_bytes()}
        manifest = plugin / ".claude-plugin" / "plugin.json"
        writes[manifest], out["version"] = _bump(manifest)
        # Refresh only once the plugin is installed: until then `mozuk forge setup` prints the one-time commands.
        out["refreshed"] = PLUGIN in _plugin_installed_at(cfg["claude_home"])
        after = [lambda a=a: _claude(*a) for a in REFRESH] if out["refreshed"] else []
        out["commit"] = _write_all(root, writes, f"forge: add {name} v1", after)
    ledger_add(data_dir, "approve", None, name, type=kind)  # counted by the monthly report (F34)
    shutil.rmtree(src) if src.is_dir() else src.unlink()
    out["dest"] = dest
    return out


def reject(cfg, name, reason):
    """Store the reason in the ledger (with the pattern's content key when the draft came from a pattern) and
    remove the pending draft."""
    data_dir = Path(cfg["data_dir"])
    name, kind, src = find(data_dir, name)
    if not reason.strip():
        raise Refused("a reason is required")
    row = next((r for r in reversed(ledger(data_dir)) if r["kind"] == "draft" and r["name"] == name), {})
    extra = {"key": row.get("key", [])} if kind == "vault" else {}  # a vault draft's key is its code hash
    ledger_add(data_dir, "reject", row.get("cluster_id"), name, reason=reason.strip(), type=kind, **extra)
    shutil.rmtree(src) if src.is_dir() else src.unlink()
    return kind


def setup_lines(cfg):
    """The one-time forge plugin install, printed for Doan to run himself. Nothing is executed."""
    root = playbook_root(cfg)
    return [
        "mozuk forge setup: one-time steps; this command runs nothing.",
        "1. Approve the first draft (creates plugins/forge/ with its plugin.json and commits it):",
        "   mozuk forge approve <name>",
        f'2. Add this entry to the "plugins" list in {root / ".claude-plugin" / "marketplace.json"}:',
        "   " + json.dumps(MARKET_ENTRY),
        "3. Commit it with an explicit path:",
        f'   git -C "{root}" commit -m "forge: marketplace entry" -- .claude-plugin/marketplace.json',
        "4. Refresh the marketplace and install the plugin:",
        f"   claude plugin marketplace update {MARKETPLACE}",
        f"   claude plugin install {PLUGIN}",
        "After this, approve refreshes and updates the plugin by itself.",
    ]
