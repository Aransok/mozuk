# SPDX-License-Identifier: AGPL-3.0-or-later
"""mozuk uninstall: remove what Mozuk added to Claude Code. The data folder stays unless --purge, which asks first."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import rules_pack

CLAUDE_STEPS = (
    (["plugin", "uninstall", "mozuk@mozuk", "--scope", "user"], "plugin mozuk@mozuk and its hooks"),
    (["plugin", "marketplace", "remove", "mozuk"], "plugin marketplace mozuk"),
    (["mcp", "remove", "mozuk", "--scope", "user"], "MCP server mozuk"),
)
ABSENT = re.compile(r"not found|No MCP server named", re.I)
MOZUK_HOOK = re.compile(r'^\s*"?[^"]*?\bmozuk(\.exe)?"?\s|-m\s+mozuk\.')  # `mozuk hook ...`, `python -m mozuk.forge...`
TASK = "mozuk-monthly"
CONFIRM = "delete"


def _claude(claude, runner):
    out = []
    for args, what in CLAUDE_STEPS:
        if not claude:
            out.append((None, f"{what}: claude CLI not found; run: claude {' '.join(args)}"))
            continue
        r = runner([claude, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        text = (r.stdout or "") + (r.stderr or "")
        if ABSENT.search(text):
            out.append((True, f"{what}: not present"))
        elif r.returncode == 0:
            out.append((True, f"{what}: removed"))
        else:
            out.append((False, f"{what}: failed (exit {r.returncode}): {text.strip()[-200:]}"))
    return out


def strip_hooks(settings):
    """Hook entries whose command runs Mozuk, removed from a settings dict in place. Returns how many were removed."""
    removed = 0
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    for event in list(hooks):
        groups = []
        for g in hooks[event] if isinstance(hooks[event], list) else []:
            inner = g.get("hooks") if isinstance(g, dict) else None
            if isinstance(inner, list):
                keep = [h for h in inner if not (isinstance(h, dict) and MOZUK_HOOK.search(str(h.get("command", ""))))]
                removed += len(inner) - len(keep)
                if not keep:
                    continue
                g = {**g, "hooks": keep}
            groups.append(g)
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    if not hooks:
        del settings["hooks"]
    return removed


def _settings(claude_home):
    p = Path(claude_home) / "settings.json"
    if not p.is_file():
        return True, "settings.json hooks: no settings.json"
    try:
        data = json.loads(p.read_text("utf-8"))
    except ValueError as e:
        return False, f"settings.json hooks: not valid JSON, left alone ({e})"
    n = strip_hooks(data)
    if not n:
        return True, "settings.json hooks: none ran Mozuk"
    backup = p.with_name("settings.json.mozuk-bak")
    shutil.copy2(p, backup)
    p.write_text(json.dumps(data, indent=2) + "\n", "utf-8")
    return True, f"settings.json hooks: {n} removed (backup: {backup})"


def _task(runner):
    if sys.platform != "win32":
        return True, f"scheduled task {TASK}: Windows only"
    q = runner(["schtasks", "/Query", "/TN", TASK], capture_output=True, text=True, errors="replace")
    if q.returncode != 0:
        return True, f"scheduled task {TASK}: not present"
    d = runner(["schtasks", "/Delete", "/TN", TASK, "/F"], capture_output=True, text=True, errors="replace")
    return (True, f"scheduled task {TASK}: removed") if d.returncode == 0 else (
        False, f"scheduled task {TASK}: failed: {(d.stdout + d.stderr).strip()[-200:]}")


def _size(path):
    return sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file())


def _purge(data_dir, ask):
    data_dir = Path(data_dir)
    if not data_dir.exists():
        return True, f"data: {data_dir} does not exist"
    print(f"--purge deletes {data_dir} ({_size(data_dir) / 1024 ** 2:.0f} MB): the archive and the search index.")
    print("This cannot be undone. The archive may be the only copy of sessions Claude Code has already deleted.")
    try:
        answer = ask(f"Type {CONFIRM} to delete it, anything else keeps it: ")
    except EOFError:
        answer = ""
    if answer.strip() != CONFIRM:
        return True, f"data: kept {data_dir}"
    try:  # secret pointers: pending keyring entries go, kept ones stay and are listed (R10)
        from mozuk import secrets
        removed, kept = secrets.purge_pending(data_dir)
        if removed:
            print(f"secrets: removed {removed} pending keyring entries")
        for label in kept:
            print(f"secrets: kept, not deleted: {label} (remove it in your OS credential manager)")
    except Exception as e:  # noqa: BLE001
        print(f"secrets: could not clean pending entries ({type(e).__name__})")
    try:
        shutil.rmtree(data_dir)
    except OSError as e:
        return False, f"data: could not delete {data_dir} ({e}); close Claude Code and run again"
    return True, f"data: deleted {data_dir}"


def run(cfg, purge=False, claude=None, runner=subprocess.run, ask=input):
    claude = shutil.which("claude") if claude is None else claude
    rules = rules_pack.install(cfg["claude_home"], honest=False, handoff=True)
    results = [(True, f"honest-mode rules: {len(rules)} removed")]
    results += _claude(claude, runner)
    results.append(_settings(cfg["claude_home"]))
    results.append(_task(runner))
    if purge:
        results.append(_purge(cfg["data_dir"], ask))
    for good, line in results:
        print({True: "ok    ", None: "WARN  ", False: "FAIL  "}[good] + line)
    if not purge:
        print(f"data kept: {cfg['data_dir']} (mozuk uninstall --purge deletes it)")
    print("backups and the restic password in the credential store are not touched")
    print("last step, removes the program itself: uv tool uninstall mozuk")
    return 0 if all(good is not False for good, _ in results) else 1
