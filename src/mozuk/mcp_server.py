# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stdio MCP server (F30) with one tool, `mozuk_rules(task)`. Run: python -m mozuk.mcp_server

Built on the official `mcp` SDK 2.x (`MCPServer`, the v1 `FastMCP`). Reads the playbook rules, writes only
to <data_dir>. Errors come back as tool text; the server keeps running.
"""
import os
import sqlite3
import sys
import threading
import time
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from . import frame, handoff, search_trace
from .config import load_config
from .forge import playbook
from .forge.embed import EmbedError, cached

server = MCPServer("mozuk")


@server.tool()
def mozuk_rules(task: str, kinds: list[str] | None = None) -> str:
    """The 1 to 5 claude-playbook rule sections most relevant to a task: file path, line range, heading,
    similarity score and a short excerpt. Read the file at that path for the full rule.
    kinds: optional, any of rule, skill, agent, catalog, idea, vault (default: rule only). vault finds reusable code
    snippets; each hit gives the id and the vault.py export command."""
    cfg = load_config()
    try:
        emb = cached(cfg)
        try:
            playbook.index(cfg, emb)
            hits = playbook.search(cfg, task, emb, kinds or ("rule",))
        finally:
            emb.cache.close()
    except (EmbedError, OSError, sqlite3.Error, ValueError) as e:
        return f"mozuk_rules error: {e}"
    from mozuk.secrets import apply_labels
    return apply_labels(playbook.format_hits(hits, cfg), cfg)


def mozuk_assets(query: Annotated[str, Field(description="What you are about to build, e.g. \"wooden wheel, low poly\" or \"city bus\".")]) -> str:
    """Search the asset vault BEFORE building a 3D model, scene, UI piece or flow: saved parts (wheel, door) and
    assemblies (bus) with their build script, size, triangles and snap points. Reuse or re-run one instead of
    building from zero. Off unless [assets] enabled = true."""
    from . import assets
    cfg = load_config()
    if not assets.config(cfg)["enabled"]:
        return "the asset vault is off ([assets] enabled = true turns it on)"
    try:
        return frame.past_data(assets.format_find(cfg, query, assets.find(cfg, query)))
    except (OSError, sqlite3.Error, ValueError, assets.Refused) as e:
        return f"mozuk_assets error: {e}"


def _register_optional_tools(cfg=None):
    """Tools of features that are off by default appear only when turned on: an unused tool still costs context."""
    from . import assets
    try:
        on = assets.config(cfg or load_config())["enabled"]
    except Exception:  # noqa: BLE001 - a bad config never stops the server
        on = False
    if on:
        server.tool()(mozuk_assets)
    return on


_register_optional_tools()


Q_DESC = ("REQUIRED. The question in plain words, exactly as the user asked it, e.g. "
          "\"what did we decide about the router hook\" or \"find the chat about the sticker design\".")


@server.tool()
def mozuk_history(query: Annotated[str, Field(description=Q_DESC)],
                  source: Annotated[str | None, Field(description="optional: code, claude-ai or commit (pointer to a claude.ai/code cloud session)")] = None,
                  project: Annotated[str | None, Field(description="optional: part of a project folder or chat title")] = None,
                  since: Annotated[str | None, Field(description="optional: YYYY-MM-DD")] = None,
                  until: Annotated[str | None, Field(description="optional: YYYY-MM-DD")] = None,
                  k: Annotated[int, Field(description="optional: hits wanted, 1 to 6")] = 6,
                  include_old: Annotated[bool, Field(description="optional: also search assistant replies over 30 days old")] = False) -> str:
    """Search the user's past Claude Code sessions and claude.ai chats. Use it FIRST for any question about past
    work or decisions ("what did we decide", "where did we", "why did we", "did we install X"), before grep.
    Example call: mozuk_history(query="what did we decide about the router hook").
    Returns at most 6 compact hits (under 4 KB; 2 KB for k=4), each with date, project or chat title, source, id, file paths
    mentioned and a snippet of at most 300 chars.
    Decision questions come back newest first with an on/off stance per hit, and a CONTRADICTION line when a newer
    hit overturns an older one: the newer one is not proof, check it covers the same scope. Hits marked unconfirmed
    have no yes from the user. Call mozuk_get with an id for the full text."""
    from . import history_index
    cfg = load_config()
    if not (query or "").strip():
        return 'mozuk_history needs query, e.g. mozuk_history(query="what did we decide about X")'
    t0, tr = time.perf_counter(), {"tool": "mozuk_history", "path": "", "results": 0, "summaries": 0, "fallback": "",
                                   "filters": sorted(n for n, v in (("source", source), ("project", project), ("since", since),
                                                                    ("until", until)) if v) + (["include_old"] if include_old else [])}
    try:
        out = _history(cfg, history_index, tr, query, source, project, since, until, k, include_old)
    except (OSError, sqlite3.Error, ValueError) as e:
        tr["error"] = type(e).__name__
        out = f"mozuk_history error: {e}"
    if cfg.get("history", {}).get("compact", True):  # context-mode drops any tool result over 4,096 B
        out = history_index.fit(out, k)
    tr["secs"], tr["tokens"] = round(time.perf_counter() - t0, 3), history_index._tokens(out)
    search_trace.record(cfg, **tr)
    return frame.past_data(out)


def _honest(cfg, tr, query, ev, out, rerank_top=None):
    """Honest not-found: when the evidence is weak the answer says "no clear record" and marks the closest hits weak."""
    from . import history_index
    why = history_index.no_record_why(cfg, query, ev, rerank_top)
    if not why:
        return out
    tr["no_record"] = "name" if why.startswith("never mentioned") else "rerank" if "rerank" in why else "similarity"  # which signal; never the names
    return history_index.weak_text(out, why)


def _history(cfg, history_index, tr, query, source, project, since, until, k, include_old):
    """The answer of mozuk_history; tr gets the path taken and the counts (never the query)."""
    n = max(1, min(k, history_index.MAX_HITS))
    if not (source or project or since or until) and handoff.is_recency_question(query):  # "where did we leave off"
        got = handoff.recent(cfg, os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
        if got:
            tr.update(path="recency", results=got[1])
            return got[0]
    if history_index.is_stance_question(query):  # "decided", "approved", "turn off": the newest-stance answer
        hits, note, flag = history_index.decision_hits(cfg, query, k=n, project=project)
        tr.update(path="stance", results=len(hits), fallback="keyword_only" if note else "", contradiction=bool(flag))
        out = history_index.format_decisions(hits, note, flag, query)
        from . import history_rerank  # scores only: the stance order stays newest first
        top = max((h["rerank"] for h in history_rerank.rerank(cfg, query, hits) if "rerank" in h), default=None)
        return _honest(cfg, tr, query, history_index.evidence(hits), out, top)
    from .history_group import budget_of
    budget = budget_of(cfg)  # [history] budget, tokens, default 1,500
    tr["budget"] = budget
    if cfg.get("history", {}).get("grouped", False):  # [history] grouped = true: top 3 sessions, best chunks each
        from . import history_group
        blocks, st = history_group.grouped(cfg, query, source=source, project=project, since=since, until=until,
                                           include_old=include_old)
        tr.update(path="grouped" + ("+decisions" if history_index.is_decision_question(query) else ""), results=len(blocks),
                  summaries=sum(1 for b in blocks if b["summary"]), summaries_made=st["made"])
        return _honest(cfg, tr, query, st.get("evidence"), history_group.format_groups(blocks, budget=budget),
                       st.get("rerank_top"))
    if history_index.is_decision_question(query):  # "what did we try", "why did we drop": decisions, then search
        hits = history_index.merged_hits(cfg, query, k=n, project=project, source=source, since=since, until=until,
                                         include_old=include_old)
        tr.update(path="merged", results=len(hits))
        return _honest(cfg, tr, query, history_index.evidence(hits), history_index.format_hits(hits, budget=budget))
    hits, note = history_index.search(cfg, query, k=n, source=source, project=project, since=since, until=until,
                                      include_old=include_old)
    tr.update(path="search", results=len(hits), fallback="keyword_only" if note else "")
    return _honest(cfg, tr, query, history_index.evidence(hits), history_index.format_hits(hits, note, budget=budget))


@server.tool()
def mozuk_decisions(topic: Annotated[str, Field(description="REQUIRED. What the decision was about, e.g. \"router hook\".")],
                    project: Annotated[str | None, Field(description="optional: part of a project folder or chat title")] = None,
                    include_history: Annotated[bool, Field(description="optional: also show decisions a newer one superseded")] = False) -> str:
    """What was decided about a topic. Approved decision rows come first (judged real, superseded ones hidden unless
    include_history); with none, it falls back to history search, newest first with an on/off stance per hit and a
    CONTRADICTION line when a newer message overturns an older one: check the newer one covers the same scope. Unconfirmed hits have no yes from the user. The answer says which source
    it used. Example: mozuk_decisions(topic="router hook")."""
    from . import decisions, history_index
    if not (topic or "").strip():
        return 'mozuk_decisions needs topic, e.g. mozuk_decisions(topic="router hook")'
    cfg = load_config()
    q = f"what did we decide about {topic}"
    t0, tr = time.perf_counter(), {"tool": "mozuk_decisions", "path": "", "results": 0, "fallback": "",
                                   "filters": (["project"] if project else []) + (["include_history"] if include_history else [])}
    try:
        rows = decisions.query(cfg, topic, project, include_history)
        if rows:
            hidden = 0 if include_history else len(decisions.query(cfg, topic, project, True)) - len(rows)
            tr.update(path="rows", results=len(rows), hidden=hidden, superseded=sum(1 for r in rows if r["superseded_by"]))
            out = decisions.format_rows(rows, topic=topic) + (f"\n{hidden} older superseded row(s) hidden; include_history=true "
                                                             "shows them" if hidden > 0 else "")
        else:
            hits, note, flag = history_index.decision_hits(cfg, q, project=project)
            tr.update(path="history_fallback", results=len(hits), fallback="keyword_only" if note else "",
                      contradiction=bool(flag))
            out = "no approved decision rows on this topic; from history search:\n" + \
                _honest(cfg, tr, topic, history_index.evidence(hits), history_index.format_decisions(hits, note, flag, q))
        from . import contradictions  # F2: open contradictions on the topic, shown every time
        out += "".join("\n" + x for x in contradictions.topic_lines(cfg, topic, project))
    except (OSError, sqlite3.Error, ValueError) as e:
        tr["error"] = type(e).__name__
        out = f"mozuk_decisions error: {e}"
    tr["secs"], tr["tokens"] = round(time.perf_counter() - t0, 3), history_index._tokens(out)
    search_trace.record(cfg, **tr)
    return frame.past_data(out)


@server.tool()
def mozuk_get(id: str, expand: int = 2, page: int = 1) -> str:
    """A history chunk by id (from mozuk_history) with up to `expand` messages before and after it, at most about
    3,000 tokens, in pages under 4,000 bytes. The first line says "page N of M" and how to get the next page."""
    from . import history_index
    try:
        return frame.past_data(history_index.get_chunk(load_config(), id, max(0, min(expand, 5)), page=page))
    except (OSError, sqlite3.Error, ValueError) as e:
        return f"mozuk_get error: {e}"


@server.tool()
def mozuk_recall(prompt: str, session_id: str = "") -> str:
    """Internal: the F5 auto-recall hook calls this before each prompt. Returns hook JSON; '{}' when off."""
    import json
    from . import recall
    try:
        cfg = load_config()
        text = recall.on_prompt({"prompt": prompt, "session_id": session_id}, cfg, start=time.perf_counter())
    except Exception as e:  # noqa: BLE001 - a hook never breaks the prompt; the type only, never the prompt
        print(f"mozuk: recall tool warning: {type(e).__name__}", file=sys.stderr)
        return "{}"
    if not text:
        return "{}"
    return json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}})


WARM_EVERY = 60  # seconds between looks at the index generation


def _warm(rounds=None, sleep=time.sleep):
    """Background: fill the history index caches (not the model) at start, and again whenever a sync changes the index,
    so the first recall after a sync is not the slow one. Errors never stop the server. rounds: tests only."""
    seen = object()
    n = 0
    while rounds is None or n < rounds:
        n += 1
        try:
            from . import history_index
            cfg = load_config()
            now = history_index.generation_of(cfg)
            if now is not None and now != seen:
                history_index.warm_all(cfg)
                seen = now
        except Exception:  # noqa: BLE001 - a warm-up failure only means the first search is slower
            pass
        if rounds is None or n < rounds:
            sleep(WARM_EVERY)


def main():
    threading.Thread(target=_warm, daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
