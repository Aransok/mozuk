# SPDX-License-Identifier: AGPL-3.0-or-later
"""mozuk setup: one interactive command from `uv tool install` to a healthy `mozuk doctor` (specs/mozuk-setup.md).
Every step says what it changes and asks first (default No); --yes answers yes, --dry-run changes nothing.
A rerun continues: each step sees what is already set."""
import datetime
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .config import load_config

RATE_MB_S = 0.37  # measured 2026-12-18: scrub + zstd of a 31 MB sample of real sessions on Doan's laptop
ARCHIVE_RATIO = 0.25  # same sample: archive bytes per session byte
BGE_M3 = "bge-m3"
BGE_M3_SIZE = "about 1.2 GB"
OLLAMA_LINK = {"win32": "https://ollama.com/download/windows", "darwin": "https://ollama.com/download/mac",
               "linux": "https://ollama.com/download/linux"}
CLAUDE_STEPS = (  # (check args, marker in the check output, add args, what)
    (["plugin", "marketplace", "list"], "mozuk", ["plugin", "marketplace", "add", "Aransok/mozuk"], "plugin marketplace"),
    (["plugin", "list"], "mozuk@mozuk", ["plugin", "install", "mozuk@mozuk"], "plugin mozuk@mozuk"),
    (["mcp", "list"], "mozuk", ["mcp", "add", "--transport", "stdio", "--scope", "user", "mozuk", "--", "mozuk-mcp"],
     "MCP server mozuk"),
)
ALREADY = re.compile(r"already (exists|installed|added|configured)", re.I)


def config_path():
    return Path(os.environ.get("MOZUK_CONFIG") or Path.home() / ".mozuk" / "config.toml")


def set_data_dir(path, value):
    """Add or replace the top-level data_dir line; every other line is kept as it is."""
    line = 'data_dir = "' + Path(value).as_posix().replace('"', '\\"') + '"'
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = text.splitlines()
    top = next((i for i, x in enumerate(lines) if x.strip().startswith("[")), len(lines))
    for i in range(top):
        if re.match(r"\s*data_dir\s*=", lines[i]):
            lines[i] = line
            break
    else:
        lines.insert(0, line)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _sessions(root):
    files = list(Path(root).rglob("*.jsonl")) if Path(root).is_dir() else []
    size = sum(f.stat().st_size for f in files)
    oldest = min((f.stat().st_mtime for f in files), default=None)
    return len(files), size / 1e6, oldest


def _minutes(secs):
    return f"{secs / 60:.0f} min" if secs < 5400 else f"{secs / 3600:.1f} h"


class Setup:
    def __init__(self, yes=False, dry=False, ask=input, out=print, runner=subprocess.run, which=shutil.which,
                 tty=None, importer=None, doctor=None, platform=sys.platform):
        self.yes, self.dry, self.ask, self.out, self.run, self.which = yes, dry, ask, out, runner, which
        self.tty = sys.stdin.isatty() if tty is None else tty
        self.importer, self.doctor, self.platform = importer, doctor, platform
        self.failed = False

    def confirm(self, question):
        if self.dry:
            self.out(f"  (dry run) would ask: {question}")
            return False
        if self.yes:
            self.out(f"  {question} yes (--yes)")
            return True
        return str(self.ask(f"  {question} [y/N] ")).strip().lower() in ("y", "yes")

    def answer(self, question):
        """Like confirm, but returns the typed text ("y", "n" or a number of days); the question carries its own hint."""
        if self.dry:
            self.out(f"  (dry run) would ask: {question}")
            return "n"
        if self.yes:
            self.out(f"  {question} yes (--yes)")
            return "y"
        return str(self.ask(f"  {question}")).strip()

    def status(self, step, state):
        if state.startswith("failed"):
            self.failed = True
        self.out(f"{step:<17} {state}")

    def _cli(self, args, timeout=120):
        return self.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)

    # ------------------------------------------------------------------ steps
    def data_dir(self, cfg):
        default = Path(cfg["data_dir"])
        _, mb, _ = _sessions(cfg["projects_root"])
        self.out(f"Mozuk keeps its data in one folder: the compressed, scrubbed session archive, the search index and "
                 f"the decisions table. For your sessions now the archive alone is about {mb * ARCHIVE_RATIO:.0f} MB; the "
                 "search index adds more (several times the archive with search by meaning). It grows with every "
                 "session.")
        if self.dry or self.yes or not self.tty:
            answer = ""
        else:
            answer = str(self.ask(f"  Data folder [{default}]: ")).strip()
        if not answer or answer.lower() in ("y", "yes", "n", "no") or Path(answer).expanduser() == default:
            self.status("data folder", f"kept: {default}")
            return cfg
        new = Path(answer).expanduser()
        if not self.confirm(f"Write data_dir = {new.as_posix()} to {config_path()}?"):
            self.status("data folder", f"skipped, kept {default}")
            return cfg
        set_data_dir(config_path(), new)
        self.status("data folder", f"done: {new}")
        return load_config()

    def cleanup(self, cfg):
        from . import coverage
        self.out("Claude Code deletes session files after 30 days unless cleanupPeriodDays says otherwise, and Mozuk "
                 "can only archive what is still on disk. Setting it to 3650 keeps them about 10 years.")
        said = []

        def out(line):
            said.append(line)
            self.out("  " + line.replace("\n", "\n  "))

        code = coverage.fix_cleanup(cfg, ask=lambda q: self.answer(q.strip()), out=out, gated=False)
        last = said[-1] if said else ""
        if code:
            self.status("cleanupPeriodDays", f'failed: {last} - run by hand: set "cleanupPeriodDays": '
                                             f"{coverage.RAISE_TO} in {Path(cfg['claude_home']) / 'settings.json'}")
        elif last.startswith("nothing to change"):
            self.status("cleanupPeriodDays", "already set")
        elif last.startswith("cleanupPeriodDays set"):
            self.status("cleanupPeriodDays", "done")
        else:
            self.status("cleanupPeriodDays", "skipped")

    def rules(self, cfg):
        from . import markers, rules_pack
        rules = Path(cfg["claude_home"]) / "rules"
        if all((rules / (rules_pack.PREFIX + f.name)).is_file() for f in rules_pack.files()):
            self.status("rules pack", "already set")
            return
        if not self.confirm(f"Write the honest-mode rules pack to {Path(cfg['claude_home']) / 'rules'}?"):
            self.status("rules pack", "skipped")
            return
        done = rules_pack.install(cfg["claude_home"], honest=True)
        markers.ensure_fresh_key(cfg["data_dir"])
        self.status("rules pack", f"done: {len(done)} files")

    def claude(self):
        claude = self.which("claude")
        if not claude:
            self.out("  claude CLI not found on PATH. Run these by hand once it is installed:")
            for _, _, add, _ in CLAUDE_STEPS:
                self.out("    claude " + " ".join(add))
            self.status("plugin and MCP", "skipped")
            return
        for check, marker, add, what in CLAUDE_STEPS:
            hand = "claude " + " ".join(add)
            try:
                r = self._cli([claude, *check])
                if r.returncode == 0 and marker in (r.stdout or ""):
                    self.status(what, "already set")
                    continue
                if not self.confirm(f"Run: {hand}?"):
                    self.status(what, "skipped")
                    continue
                r = self._cli([claude, *add])
            except (OSError, subprocess.TimeoutExpired) as e:
                self.status(what, f"failed: {type(e).__name__} - run by hand: {hand}")
                continue
            text = (r.stdout or "") + (r.stderr or "")
            if r.returncode == 0 or ALREADY.search(text):
                self.status(what, "done")
            else:
                self.status(what, f"failed: exit {r.returncode} {text.strip()[-160:]} - run by hand: {hand}")

    def ollama(self):
        exe = self.which("ollama")
        if not exe:
            link = OLLAMA_LINK.get(self.platform if self.platform in OLLAMA_LINK else "linux")
            self.out("  Ollama is optional: keyword search works without it. For search by meaning install it from "
                     f"{link}, then run `ollama pull {BGE_M3}` and `mozuk history index`.")
            self.status("semantic search", "skipped: Ollama not found")
            return
        try:
            r = self._cli([exe, "list"], timeout=30)
            if r.returncode == 0 and BGE_M3 in (r.stdout or ""):
                self.status("semantic search", f"already set: {BGE_M3}")
                return
            if not self.confirm(f"Download the {BGE_M3} embedding model ({BGE_M3_SIZE}) with ollama pull?"):
                self.status("semantic search", "skipped: keyword search only")
                return
            r = self.run([exe, "pull", BGE_M3], timeout=3600)  # its progress bar goes straight to the terminal
        except (OSError, subprocess.TimeoutExpired) as e:
            self.status("semantic search", f"failed: {type(e).__name__} - run by hand: ollama pull {BGE_M3}")
            return
        if r.returncode == 0:
            self.status("semantic search", f"done: {BGE_M3}")
        else:
            self.status("semantic search", f"failed: exit {r.returncode} - run by hand: ollama pull {BGE_M3}")

    def history(self, cfg):
        n, mb, oldest = _sessions(cfg["projects_root"])
        if not n:
            self.status("history import", "skipped: no Claude Code sessions on disk yet")
            return
        archive = Path(cfg["data_dir"]) / "archive"
        if any(archive.glob("[0-9][0-9][0-9][0-9]/*/*/*.zst")):  # Claude Code sessions, not only claude.ai chats
            self.status("history import", "already set: the archive exists; new sessions are added at each session start")
            return
        since = datetime.datetime.fromtimestamp(oldest).strftime("%Y-%m-%d")
        self.out(f"{n} Claude Code session files are on disk now ({mb:.0f} MB, oldest {since}). Archiving them keeps "
                 f"them after Claude Code deletes the originals. First import: about {_minutes(mb / RATE_MB_S)} "
                 "(scrub and compress); later runs only add new sessions.")
        if not self.confirm("Archive and index them now?"):
            self.status("history import", "skipped: run `mozuk install --import-only` later")
            return
        from .cli import import_pending_path, run_install_import
        code = (self.importer or run_install_import)()
        if import_pending_path(cfg["data_dir"]).exists():
            self.status("history import", "deferred: low RAM, it runs at a later session start")
        elif code:
            self.status("history import", "failed - run by hand: mozuk install --import-only")
        else:
            self.status("history import", "done")

    def finish(self, cfg):
        from . import doctor
        self.out("")
        (self.doctor or doctor.main)(cfg)
        self.out("\nWhat happens now:\n"
                 "- At your next Claude Code session start Mozuk shows a short handoff: last task, decisions, next step.\n"
                 '- Ask Claude "what did we decide about X" (it calls mozuk_history), or run mozuk ask "...".\n'
                 f"- Your data lives in {cfg['data_dir']}. claude.ai chats: see mozuk capture install.\n"
                 "- mozuk uninstall undoes all of this (the data folder stays unless --purge).")

    def main(self):
        if not (self.tty or self.yes or self.dry):
            self.out("mozuk setup asks before every change and no terminal is attached. Run it in a terminal, or with "
                     "--yes (answer yes to all) or --dry-run (show the plan, change nothing).")
            return 2
        if self.dry:
            self.out("dry run: nothing is changed")
        cfg = load_config()
        cfg = self.data_dir(cfg)
        self.cleanup(cfg)
        self.rules(cfg)
        self.claude()
        self.ollama()  # before the import, so the first import can embed too
        self.history(cfg)
        self.finish(cfg)
        return 1 if self.failed else 0


def run(yes=False, dry=False):
    return Setup(yes=yes, dry=dry).main()
