# SPDX-License-Identifier: AGPL-3.0-or-later
"""History router hook (H2 to H6, H8): UserPromptSubmit, prints at most one line, logs numbers only.

Run as `python -m mozuk.forge.routerhook` with the hook event JSON on stdin. Stdlib only and no heavy mozuk
imports: the whole run has 200 ms from process start. Any error, a cold model or a late answer gives no
output and exit 0. MOZUK_ROUTER_OFF=1 turns it off. `--warm <model>` is the detached warm-up for a cold model.
"""
import os
import sys
import time

BUDGET = 0.200  # seconds from process start (H4)
MIN_SIM = 0.80  # H3
MIN_SESSIONS = 2
MAX_TOOLS = 2
MAX_TOKENS = 30
K = 50  # nearest rows looked at; every row at or above MIN_SIM counts up to this many
KEEP_ALIVE = "30m"  # Ollama unloads after 5 min by default, so most prompts would find a cold model
LEAD = "Similar past tasks went well with: "
TAG_LEAD = "Tools that may fit: "  # a tag match: no claim about past tasks
CONTROL_EVERY = 5  # every 5th match is held back as a control (H7)
# EmbeddingGemma query prefixes, same strings as embed.GEMMA_PREFIXES (embed.py imports numpy; a test keeps them equal)
QUERY_PREFIX = {"retrieval": "task: search result | query: ", "clustering": "task: clustering | query: ", "off": ""}
BUILTIN_AGENTS = {"general-purpose", "Explore", "Plan", "statusline-setup", "claude-code-guide", "fork"}
BUILTIN_MCP = {"claude-in-chrome"}
_LOG = """CREATE TABLE IF NOT EXISTS prompt(ts REAL, session_id TEXT, transcript TEXT, fired INTEGER, reason TEXT,
ms REAL, tokens INTEGER, tools TEXT, used INTEGER)"""


def started():
    """Process start as Unix time."""
    if os.name == "nt":
        import ctypes

        t = [ctypes.c_ulonglong() for _ in range(4)]
        k32 = ctypes.windll.kernel32
        if k32.GetProcessTimes(ctypes.c_void_p(-1), *map(ctypes.byref, t)):
            return t[0].value / 1e7 - 11644473600.0  # FILETIME: 100 ns steps since 1601
    # shortcut: elsewhere this is import time, which leaves out Python startup; read /proc/self/stat if it matters
    return _T_IMPORT


_T_IMPORT = time.time()


class Ollama:
    """Raw HTTP/1.0 over a socket: urllib and http.client import ssl and cost tens of ms."""

    def __init__(self, url, model):
        hostport = url.split("//")[-1].split("/")[0]
        host, _, port = hostport.rpartition(":")
        self.addr, self.model = (host or hostport, int(port) if host else 11434), model

    def _call(self, method, path, body, deadline):
        import json
        import socket

        data = b"" if body is None else json.dumps(body).encode()
        left = deadline - time.time()
        if left <= 0:
            raise TimeoutError
        with socket.create_connection(self.addr, timeout=left) as s:
            s.sendall(f"{method} {path} HTTP/1.0\r\nHost: {self.addr[0]}\r\nContent-Type: application/json\r\n"
                      f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
            chunks = []
            while True:
                left = deadline - time.time()
                if left <= 0:
                    raise TimeoutError
                s.settimeout(left)
                c = s.recv(65536)
                if not c:
                    break
                chunks.append(c)
        head, _, payload = b"".join(chunks).partition(b"\r\n\r\n")
        if head.split(b" ", 2)[1:2] != [b"200"]:
            raise OSError("ollama http status")
        return json.loads(payload)

    def embed(self, text, deadline):
        return self._call("POST", "/api/embed", {"model": self.model, "input": [text], "keep_alive": KEEP_ALIVE},
                          deadline)["embeddings"][0]

    def warm_up(self):
        """Detached `--warm` process, so the next prompt finds the model loaded."""
        import subprocess

        kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP  # hidden console: its children never flash a window
        else:
            kw["start_new_session"] = True
        subprocess.Popen([sys.executable, "-m", "mozuk.forge.routerhook", "--warm",
                          f"{self.addr[0]}:{self.addr[1]}", self.model], **kw)


class Installed:
    """Is a tool label still installed? Reads only what a candidate needs.
    shortcut: built-in skills are not on disk, so history never suggests them."""

    def __init__(self, claude_home, cwd):
        self.home, self.cwd = str(claude_home), str(cwd or "")
        self._plugins = self._mcp = None

    def _json(self, path):
        import json

        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def plugins(self):
        if self._plugins is None:
            d = self._json(os.path.join(self.home, "plugins", "installed_plugins.json")).get("plugins", {})
            self._plugins = {k.split("@")[0] for k in d}
        return self._plugins

    def mcp(self):
        if self._mcp is None:
            g = self._json(os.path.join(os.path.dirname(self.home), ".claude.json"))
            names = set(g.get("mcpServers", {}))
            from mozuk.paths import norm_project
            raw = self.cwd.replace("\\", "/").rstrip("/").lower()
            cwd = norm_project(self.cwd)
            for p, v in g.get("projects", {}).items():
                key = p.replace("\\", "/").rstrip("/").lower()
                # the long form is looked up only for a key that can differ from it (an 8.3 name): this runs per prompt
                if (key in (raw, cwd) or ("~" in key and norm_project(p) == cwd)) and isinstance(v, dict):
                    names |= set(v.get("mcpServers", {}))
            if self.cwd:
                names |= set(self._json(os.path.join(self.cwd, ".mcp.json")).get("mcpServers", {}))
            self._mcp = names
        return self._mcp

    def __call__(self, tool):
        kind, _, name = tool.partition(":")
        plugin, sep, rest = name.partition(":")
        if kind in ("skill", "agent") and sep:
            return plugin in self.plugins()
        bases = [self.home] + ([os.path.join(self.cwd, ".claude")] if self.cwd else [])
        if kind == "skill":
            return any(os.path.isdir(os.path.join(b, "skills", name)) for b in bases)
        if kind == "agent":
            return name in BUILTIN_AGENTS or any(os.path.isfile(os.path.join(b, "agents", name + ".md")) for b in bases)
        if kind == "mcp":
            if name.startswith("claude_ai_") or name in BUILTIN_MCP:
                return True  # claude.ai connectors and built-ins live outside these files
            if name.startswith("plugin_"):
                return name.split("_")[1] in self.plugins()
            return name in self.mcp() or name in self.plugins()
        return False


def votes(matches, min_sim=MIN_SIM):
    """History source: {tool: (good sessions, best similarity)} over matches at or above min_sim. Matches are
    [(similarity, session id, ts, [tools])], best first. A second source (tag matches, H13) gives the same shape."""
    seen = {}
    for sim, sid, _ts, tools in matches:
        if sim < min_sim:
            break
        for t in tools:
            seen.setdefault(t, [set(), sim])[0].add(sid)
    return {t: (len(s), best) for t, (s, best) in seen.items()}


def tokens(text):
    return -(-len(text) // 3)  # rough upper estimate; tool labels are punctuation heavy


def choose(v, installed):
    """([tools], skip reason or None) from votes, by the H3 rules."""
    if not v:
        return [], "weak"
    ok = [t for t, (n, _) in v.items() if n >= MIN_SESSIONS]
    if not ok:
        return [], "support"
    ok.sort(key=lambda t: (-v[t][0], -v[t][1], t))
    ok = [t for t in ok if installed(t)][:MAX_TOOLS]
    if not ok:
        return [], "not_installed"
    while ok and tokens(LEAD + ", ".join(ok)) > MAX_TOKENS:
        ok.pop()
    return (ok, None) if ok else ([], "too_long")


def choose_tags(matches, installed):
    """([tools], skip reason or None) from tag matches [(similarity, label, skill path or "")], best first (H13)."""
    ok = [t for _, t, path in matches if (os.path.isfile(path) if path else installed(t))][:MAX_TOOLS]
    while ok and tokens(TAG_LEAD + ", ".join(ok)) > MAX_TOKENS:
        ok.pop()
    return ok, None if ok else "not_installed" if matches else "weak"


def log_path(data_dir):
    return os.path.join(str(data_dir), "forge", "router_log.sqlite")


def open_log(data_dir):
    import sqlite3

    os.makedirs(os.path.join(str(data_dir), "forge"), exist_ok=True)
    conn = sqlite3.connect(log_path(data_dir), timeout=0.05)
    conn.execute("PRAGMA synchronous=OFF")  # numbers only; losing the last row in a crash is fine
    conn.execute(_LOG)
    return conn


def decide(event, cfg, ollama, deadline, logdb, installed):
    """(line or None, tools, reason). Never prints."""
    import json
    import sqlite3

    from mozuk.forge.router import nearest, tag_matches

    prompt = event.get("prompt") or ""
    if prompt.lstrip().startswith("/"):
        return None, [], "slash"
    if len(prompt.split()) < 4:
        return None, [], "short"
    path = os.path.join(str(cfg["data_dir"]), "forge", "router.sqlite")
    if not os.path.isfile(path):
        return None, [], "no_index"
    conn = sqlite3.connect(path, timeout=0.05)
    try:
        model = dict(conn.execute("SELECT key, value FROM meta")).get("embedder")
        if not model:
            return None, [], "no_index"
        if ollama is None:
            ollama = Ollama(str(cfg.get("ollama_url", "http://127.0.0.1:11434")), model)
        try:
            prefix = QUERY_PREFIX.get(cfg.get("embed_prefix", "retrieval"), "") if model.startswith("embeddinggemma") else ""
            vec = ollama.embed(prefix + prompt, deadline)
        except TimeoutError:  # socket.timeout too. A cold model loads for seconds: warm it for the next prompt.
            # No /api/ps check first: it costs 20 to 40 ms on every prompt; a warm-up of a loaded model is a no-op.
            ollama.warm_up()
            return None, [], "timeout"
        except OSError:
            return None, [], "down"
        matches = nearest(conn, vec, K)
        try:
            tagged = tag_matches(conn, vec, prompt, MIN_SIM)
        except sqlite3.OperationalError:  # an index built before tags
            tagged = []
    finally:
        conn.close()
    tools, reason = choose(votes(matches), installed)
    lead = LEAD
    if reason and tagged:  # history has nothing to say: tags alone, with their own words
        tools, reason = choose_tags(tagged, installed)
        lead = TAG_LEAD
    if reason:
        return None, [], reason
    key = json.dumps(tools)
    if logdb.execute("SELECT 1 FROM prompt WHERE session_id=? AND tools=? AND (fired=1 OR reason='control')",
                     (event.get("session_id"), key)).fetchone():
        return None, tools, "repeat"
    n = logdb.execute("SELECT count(*) FROM prompt WHERE fired=1 OR reason='control'").fetchone()[0]
    if n % CONTROL_EVERY == CONTROL_EVERY - 1:
        return None, tools, "control"
    return lead + ", ".join(tools), tools, None


def config():
    """mozuk.config.load_config without pathlib and tomllib when there is no config file (both cost tens of ms)."""
    if os.path.isfile(os.environ.get("MOZUK_CONFIG") or os.path.expanduser("~/.mozuk/config.toml")):
        from mozuk.config import load_config

        return load_config()
    return {"data_dir": os.path.expanduser(os.environ.get("MOZUK_DATA") or "~/.mozuk/data"),
            "claude_home": os.path.expanduser(os.environ.get("MOZUK_CLAUDE_HOME") or "~/.claude")}


def run(stdin, stdout, cfg=None, ollama=None, start=None, installed=None):
    """The hook. Always returns 0; output only for a strong match inside the time limit."""
    import json

    start = started() if start is None else start
    deadline = start + BUDGET
    if cfg is None:
        cfg = config()
    event = json.loads(stdin.read() or b"{}")
    logdb = open_log(cfg["data_dir"])
    try:
        if installed is None:
            installed = Installed(cfg.get("claude_home", os.path.expanduser("~/.claude")), event.get("cwd"))
        try:
            line, tools, reason = decide(event, cfg, ollama, deadline, logdb, installed)
        except Exception:
            line, tools, reason = None, [], "error"
        ms = (time.time() - start) * 1000
        if line and time.time() > deadline:
            line, reason = None, "slow"
        if line:
            stdout.write((line + "\n").encode())
            stdout.flush()
        with logdb:
            logdb.execute("INSERT INTO prompt VALUES(?,?,?,?,?,?,?,?,NULL)",
                          (time.time(), event.get("session_id"), event.get("transcript_path"), int(bool(line)),
                           reason, round(ms, 1), tokens(line) if line else 0, json.dumps(tools) if tools else None))
    finally:
        logdb.close()
    return 0


def track_use(data_dir, now=None, settle=3600):
    """H6 after the session: for logged suggestions (shown or held back) whether a suggested tool was used after
    the prompt, in the transcript or its subagents. Rows stay open until the transcript is `settle` s old.
    Returns counts."""
    import datetime
    import glob
    import json

    from mozuk.forge.router import tool_label

    now = time.time() if now is None else now
    if not os.path.isfile(log_path(data_dir)):
        return {"checked": 0, "used": 0, "open": 0}
    conn = open_log(data_dir)
    out = {"checked": 0, "used": 0, "open": 0}
    try:
        rows = conn.execute("SELECT rowid, ts, transcript, tools FROM prompt WHERE tools IS NOT NULL AND used IS NULL "
                            "AND (fired=1 OR reason='control')").fetchall()
        for rowid, ts, path, tools in rows:
            if not path or not os.path.isfile(path):
                out["open"] += 1
                continue
            want, used = set(json.loads(tools)), False
            files = [path] + glob.glob(os.path.join(glob.escape(path[:-6] if path.endswith(".jsonl") else path),
                                                    "subagents", "*.jsonl"))
            for f in files:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    for ln in fh:
                        if '"tool_use"' not in ln:
                            continue
                        try:
                            o = json.loads(ln)
                            t = datetime.datetime.fromisoformat(o["timestamp"]).timestamp()
                        except (ValueError, KeyError, TypeError):
                            continue
                        c = (o.get("message") or {}).get("content") if isinstance(o, dict) else None
                        if t >= ts and isinstance(c, list) and any(
                                isinstance(b, dict) and b.get("type") == "tool_use" and tool_label(b) in want for b in c):
                            used = True
                            break
                if used:
                    break
            if used or now - max(os.path.getmtime(f) for f in files) > settle:
                with conn:
                    conn.execute("UPDATE prompt SET used=? WHERE rowid=?", (int(used), rowid))
                out["checked"] += 1
                out["used"] += used
            else:
                out["open"] += 1
    finally:
        conn.close()
    return out


def hook_entry(python=None):
    """The settings.json entry Doan adds by hand after his OK (H8)."""
    import json

    exe = (python or sys.executable).replace("\\", "/")
    cmd = f'"{exe}" -m mozuk.forge.routerhook'
    return json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": cmd, "timeout": 5}]}]}},
                      indent=2)


def main(argv=None):
    if os.environ.get("MOZUK_ROUTER_OFF") == "1":
        return 0
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ["--warm"]:
            Ollama("http://" + argv[1], argv[2]).embed("warm up", time.time() + 120)
            return 0
        return run(sys.stdin.buffer, sys.stdout.buffer)
    except BaseException:  # a hook never fails the prompt and never prints an error
        return 0


if __name__ == "__main__":
    sys.exit(main())
