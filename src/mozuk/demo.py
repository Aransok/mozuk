# SPDX-License-Identifier: AGPL-3.0-or-later
"""F6: `mozuk demo`, try Mozuk in a minute on a bundled synthetic history (specs/phase-6-memory-that-acts.md F6).

A solo developer's invented history: three fake projects, decisions, an error and its fix, and a decision that was
reversed later. It lives in its own folder (<Mozuk home>/demo) with its own data dir, Claude home and projects root, so
it never reads or writes the user's real history. Nothing in it is real.

    mozuk demo                    build it (first time) and run three example questions and one handoff
    mozuk demo ask "<question>"   ask your own question against the demo history
    mozuk demo handoff <project>  the session-start handoff for demo-shop, recipe-api or trail-map
    mozuk demo clean              delete the demo folder (only a folder Mozuk made for the demo)
"""
import json
import os
import random
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

MARKER = ".mozuk-demo"
PROJECTS = ("demo-shop", "recipe-api", "trail-map")
EXAMPLES = (
    ("A decision that changed later", "what did we decide about the cart database?"),
    ("An error you fixed once before", "how did we fix the CSRF token error on checkout?"),
    ("A choice and its reason", "why did we pick MapLibre for the map?"),
)


def root_for(cfg):
    """The demo folder: beside the real data dir, never inside it."""
    return Path(cfg["data_dir"]).parent / "demo"


def demo_cfg(cfg, root=None):
    root = Path(root) if root else root_for(cfg)
    out = {k: v for k, v in cfg.items() if k not in ("f3", "f4", "f5", "f2")}  # demo runs the plain release behaviour
    out.update(data_dir=root / "data", projects_root=root / "claude" / "projects", claude_home=root / "claude")
    # the same answers on every machine: no reranker, no query expansion, no summaries, whatever the real config says
    # only the synthetic sessions: never the user's commits, rule files or imported chats
    only_code = {k: k == "code" for k in ("code", "claude-ai", "commit", "rules", "chatgpt", "codex", "cursor")}
    out["history"] = {**cfg.get("history", {}), "summary": False, "rerank_url": "", "expand": "off", "sources": only_code}
    return out


def _ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class _Session:
    def __init__(self, rnd, project, start):
        self.rnd, self.t, self.parent, self.lines = rnd, start, None, []
        self.sid = str(uuid.UUID(int=rnd.getrandbits(128), version=4))
        self.cwd = f"/home/demo/code/{project}"

    def _add(self, type_, message):
        self.t += timedelta(seconds=self.rnd.randint(20, 120))
        u = str(uuid.UUID(int=self.rnd.getrandbits(128), version=4))
        self.lines.append(dict(parentUuid=self.parent, isSidechain=False, type=type_, message=message, uuid=u,
                               timestamp=_ts(self.t), sessionId=self.sid, version="2.1.0", cwd=self.cwd,
                               gitBranch="main", userType="external", entrypoint="cli"))
        self.parent = u

    def user(self, text):
        self._add("user", {"role": "user", "content": [{"type": "text", "text": text}]})
        return self

    def reply(self, text):
        self._add("assistant", {"model": "claude-demo", "type": "message", "role": "assistant",
                                "id": "msg_" + uuid.UUID(int=self.rnd.getrandbits(128)).hex[:20],
                                "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
                                "usage": {"input_tokens": 1200, "output_tokens": 300}})
        return self

    def tool(self, name, inp, result, error=False):
        tid = "toolu_" + uuid.UUID(int=self.rnd.getrandbits(128)).hex[:20]
        self._add("assistant", {"model": "claude-demo", "type": "message", "role": "assistant", "id": "msg_" + tid[6:],
                                "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}],
                                "stop_reason": "tool_use", "usage": {"input_tokens": 900, "output_tokens": 80}})
        self._add("user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": result,
                                                        "is_error": error}]})
        return self

    def write(self, projects_root):
        folder = Path(projects_root) / ("-home-demo-code-" + self.cwd.rsplit("/", 1)[1])
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{self.sid}.jsonl"
        path.write_text("".join(json.dumps(x) + "\n" for x in self.lines), encoding="utf-8")
        os.utime(path, (self.t.timestamp(), self.t.timestamp()))


def sessions(now):
    """The story. Fixed seed: the same history every time, dated relative to now."""
    rnd = random.Random(6)

    def s(project, days):
        return _Session(rnd, project, now - timedelta(days=days, hours=rnd.randint(1, 6)))

    return [
        s("demo-shop", 40).user("We need somewhere to keep carts. We decided to use SQLite for the cart: one server, "
                                "no extra service to run.").reply("Added a carts table in SQLite with a migration and a "
                                                                   "repository class. Tests pass."),
        s("demo-shop", 20).user("checkout fails with 403 CSRF token missing on POST /checkout")
        .tool("Bash", {"command": "pytest tests/test_checkout.py -q"}, "FAILED test_checkout_post - 403 Forbidden: "
              "CSRF token missing", error=True)
        .reply("Fixed the CSRF token error on checkout: the fetch call in static/js/cart.js posted JSON without the "
               "X-CSRFToken header. It now reads the csrftoken cookie and sends it. The checkout tests pass."),
        s("recipe-api", 25).user("We decided to use slugs instead of numeric ids in recipe URLs, like "
                                 "/recipes/lemon-pasta.").reply("Switched the routes to slugs and added a redirect from "
                                                                "the old numeric URLs."),
        s("trail-map", 15).user("We decided to render the map with MapLibre, not Leaflet, because we need vector tiles "
                                "and smooth zoom.").reply("Replaced Leaflet with MapLibre GL and moved the tile style "
                                                          "to style.json."),
        s("demo-shop", 10).user("SQLite locks up when several people check out at once. We decided to switch the cart "
                                "from SQLite to Postgres.").reply("Moved the carts table to Postgres, added a "
                                                                  "connection pool and a data migration script."),
        s("recipe-api", 6).user("rate limit the search endpoint to 60 requests per minute per IP")
        .reply("Set the rate limit on /search to 60 per minute, keyed by client IP, with a 429 response and a "
               "Retry-After header."),
        s("demo-shop", 2).user("add a coupon code field to checkout").reply("Added the coupon field and the discount "
                                                                            "calculation. Next step: write the test for "
                                                                            "expired coupons."),
        s("trail-map", 0).user("elevation totals are off by one, fix it test first")
        .tool("Bash", {"command": "pytest -q"}, "1 failed, 22 passed", error=True)
        .reply("Wrote a failing test first, then fixed the sum that skipped the last point. All 23 tests pass. "
               "Next step: cache tile requests."),
    ]


def _is_demo(root):
    return (Path(root) / MARKER).is_file()


def build(cfg, root=None, now=None):
    """Write the synthetic history into the demo folder and import it. Refuses a folder that is not a demo folder."""
    from mozuk import decisions, history_index
    from mozuk.archive import archive_tree
    from mozuk.forge.parse import parse_with_config
    dcfg = demo_cfg(cfg, root)
    base = Path(dcfg["data_dir"]).parent
    if base.exists() and any(base.iterdir()) and not _is_demo(base):
        raise SystemExit(f"refusing: {base} exists and is not a Mozuk demo folder")
    if Path(dcfg["data_dir"]).resolve() == Path(cfg["data_dir"]).resolve():
        raise SystemExit("refusing: the demo would share the real data folder")
    base.mkdir(parents=True, exist_ok=True)
    (base / MARKER).write_text("synthetic demo data, nothing here is real\n", encoding="utf-8")
    (Path(dcfg["claude_home"]) / "settings.json").parent.mkdir(parents=True, exist_ok=True)
    (Path(dcfg["claude_home"]) / "settings.json").write_text('{"cleanupPeriodDays": 3650}\n', encoding="utf-8")
    story = sessions(now or datetime.now(timezone.utc))
    for st in story:
        st.write(dcfg["projects_root"])
    archive_tree(dcfg["projects_root"], dcfg["data_dir"])
    parse_with_config(dcfg)
    idx = history_index.sync(dcfg)
    decisions.sync(dcfg)
    _judge_all(dcfg)
    decisions.sync(dcfg)
    return {"sessions": len(story), "chunks": idx["chunks"], "keyword_only": idx["needs_embedding"]}


def _judge_all(dcfg):
    """The demo user has already reviewed their decisions: every mined row counts as real. Without it the answer
    order falls to search scores, which differ with and without Ollama."""
    from mozuk import decisions
    path = decisions.review_path(dcfg["data_dir"])
    rows = decisions._read(path, "id")
    decisions._write(path, decisions.REVIEW_COLS, [{**r, "real": "y"} for r in rows.values()])


def ask(cfg, question, root=None):
    from mozuk import history_index, mcp_server
    dcfg = demo_cfg(cfg, root)
    tr = {"tool": "demo", "path": "", "results": 0, "summaries": 0, "fallback": "", "filters": []}
    out = mcp_server._history(dcfg, history_index, tr, question, None, None, None, None, 3, False)
    return history_index.fit(out, 3)


def handoff_for(cfg, project, root=None):
    from mozuk import handoff
    if project not in PROJECTS:
        return f"no demo project {project!r}; pick one of: {', '.join(PROJECTS)}"
    return handoff.block(demo_cfg(cfg, root), f"/home/demo/code/{project}") or "(no handoff)"


def clean(cfg, root=None):
    base = Path(root) if root else root_for(cfg)
    if not base.exists():
        return "nothing to clean"
    if not _is_demo(base):
        raise SystemExit(f"refusing: {base} is not a Mozuk demo folder")
    shutil.rmtree(base)
    return f"deleted {base}"


def run(cfg, action=None, text=(), reset=False, out=print, root=None):
    base = Path(root) if root else root_for(cfg)
    if action == "clean":
        out(clean(cfg, root))
        return 0
    if reset and base.exists():
        clean(cfg, root)
    if not _is_demo(base):
        out("building the demo history (synthetic, nothing real)...")
        got = build(cfg, root)
        line = f"demo ready: {got['sessions']} sessions, {got['chunks']} chunks"
        out(line + (f" ({got['keyword_only']} keyword-only: Ollama not running, search by keyword)"
                    if got["keyword_only"] else ""))
    if action == "ask":
        q = " ".join(text).strip()
        if not q:
            out('usage: mozuk demo ask "what did we decide about the cart database?"')
            return 1
        out(ask(cfg, q, root))
        return 0
    if action == "handoff":
        out(handoff_for(cfg, (text or ["demo-shop"])[0], root))
        return 0
    out("\nMozuk demo: a made-up solo developer with three projects. Nothing here is your data.\n")
    for title, q in EXAMPLES:
        out(f"== {title}\n> mozuk_history(\"{q}\")\n")
        out(ask(cfg, q, root) + "\n")
    out("== What a new session in demo-shop starts with\n")
    out(handoff_for(cfg, "demo-shop", root) + "\n")
    out('Try your own: mozuk demo ask "<question>"  |  mozuk demo handoff trail-map  |  mozuk demo clean')
    return 0
