# SPDX-License-Identifier: AGPL-3.0-or-later
"""Link each subagent run to the parent Agent/Task tool_use and tool_result (R5).

Reads only from the archive (sources may be swept). The index stores hashes and line pointers;
get_delegation re-reads the text from the archive through those pointers.
"""
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import zstandard

from mozuk.index_db import open_index

_VERSION = re.compile(r"(\.v\d+)?\.zst$")
_META = re.compile(r"agent-([^/]+)\.meta\.json$")


@dataclass
class LinkReport:
    linked: int = 0
    unlinked: int = 0
    already_done: int = 0


def ensure_schema(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS delegation_link(
            session_id TEXT, tool_use_id TEXT PRIMARY KEY, agent_id TEXT, agent_type TEXT,
            description TEXT, model TEXT, spawn_depth INTEGER, parent_archive_path TEXT,
            parent_use_line INTEGER, parent_prompt_sha256 TEXT, parent_result_line INTEGER,
            child_archive_path TEXT, child_last_text_sha256 TEXT, child_report_len INTEGER,
            result_kind TEXT, notif_line INTEGER, notif_status TEXT,
            parent_size INTEGER, child_size INTEGER);
        CREATE TABLE IF NOT EXISTS delegation_unlinked(tool_use_id TEXT PRIMARY KEY, reason TEXT);
    """)
    have = {r[1] for r in conn.execute("PRAGMA table_info(delegation_link)")}
    for col, typ in (("notif_line", "INTEGER"), ("notif_status", "TEXT"),
                     ("parent_size", "INTEGER"), ("child_size", "INTEGER")):  # older indexes
        if col not in have:
            conn.execute(f"ALTER TABLE delegation_link ADD COLUMN {col} {typ}")
    conn.commit()


def _lines(data_dir, archive_path):
    with open(Path(data_dir) / "archive" / archive_path, "rb") as f:
        raw = zstandard.ZstdDecompressor().stream_reader(f, read_across_frames=True).read()
    return raw.decode("utf-8", "surrogateescape").split("\n")


def _last_json(text):
    """A meta file Claude Code rewrote longer reaches the archive as two objects back to back: the newest wins."""
    dec, text, i, obj = json.JSONDecoder(), text.strip(), 0, None
    while i < len(text):
        obj, i = dec.raw_decode(text, i)
        while i < len(text) and text[i].isspace():
            i += 1
    if obj is None:
        raise ValueError("empty meta")
    return obj


def _blocks(line):
    try:
        content = json.loads(line)["message"]["content"]
    except (ValueError, KeyError, TypeError):
        return []
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _result_text(block):
    c = block.get("content")
    if isinstance(c, list):
        return "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return c if isinstance(c, str) else ""


def _sha(s):
    return hashlib.sha256(s.encode("utf-8", "surrogateescape")).hexdigest()


_NOTIF = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
_TAG = {t: re.compile(rf"<{t}>(.*?)</{t}>", re.S) for t in ("tool-use-id", "status", "result")}
SPAWN_TOOLS = ("Agent", "Task", "Skill")  # a forked Skill also starts a subagent


def _notifications(line):
    """-> [(tool_use_id, status, result_text)] from the <task-notification> blocks of one line."""
    try:
        content = json.loads(line)["message"]["content"]
    except (ValueError, KeyError, TypeError):
        return []
    texts = [content] if isinstance(content, str) else [
        b.get("text", "") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)]
    out = []
    for t in texts:
        for m in _NOTIF.finditer(t):
            f = {k: (r.search(m[1]) or [None, ""])[1] for k, r in _TAG.items()}
            if f["tool-use-id"]:
                out.append((f["tool-use-id"].strip(), f["status"].strip(), f["result"]))
    return out


def _scan_parent(data_dir, path):
    """-> (uses, results, by_agent, notifs).

    uses      {tool_use_id: (line_no, block)} for Agent, Task and Skill calls
    results   {tool_use_id: (line_no, text, status)}; status is the structured
              toolUseResult.status ("completed", "async_launched", "forked", ...) or None
    by_agent  {agentId: tool_use_id} from toolUseResult.agentId, for children whose meta has no id
    notifs    {tool_use_id: (line_no, status, result_text)} from async <task-notification> messages"""
    uses, results, by_agent, notifs = {}, {}, {}, {}
    for n, ln in enumerate(_lines(data_dir, path), 1):
        if "tool_use" not in ln and "tool_result" not in ln and "<task-notification>" not in ln:
            continue
        status, agent = None, None
        if "toolUseResult" in ln:
            try:
                t = json.loads(ln).get("toolUseResult")
                if isinstance(t, dict):
                    status, agent = t.get("status"), t.get("agentId")
            except ValueError:
                pass
        for b in _blocks(ln):
            if b.get("type") == "tool_use" and b.get("name") in SPAWN_TOOLS:
                uses.setdefault(b.get("id"), (n, b))
            elif b.get("type") == "tool_result":
                results.setdefault(b.get("tool_use_id"), (n, _result_text(b), status))
                if isinstance(agent, str):
                    by_agent.setdefault(agent, b.get("tool_use_id"))
        if "<task-notification>" in ln:
            for tid, st, res in _notifications(ln):
                old = notifs.get(tid)
                if old is None or (not old[2].strip() and res.strip()):
                    notifs[tid] = (n, st, res)
    return uses, results, by_agent, notifs


def _child_handback(data_dir, path):
    """Message of the child's last SubagentHandback tool call, or "" when it made none."""
    last = ""
    for ln in _lines(data_dir, path):
        if "SubagentHandback" not in ln:
            continue
        for b in _blocks(ln):
            if b.get("type") == "tool_use" and b.get("name") == "SubagentHandback":
                msg = b.get("input", {}).get("message")
                if isinstance(msg, str):
                    last = msg
    return last


def _kind(res_text, status, handback, notif=None):
    """Where the report lives, from structure only. Never guessed from length or wording.

    result        parent tool_result of a finished or forked run: the source of truth
    handback      async run: the parent tool_result is only a launch ack, the report is the
                  child's SubagentHandback message
    notification  async run without a handback call: the result of the parent's completed
                  <task-notification>
    unknown       anything else (no result, failed or killed run, run cut off, empty report)
    """
    notif_result = notif[2] if notif and notif[1] == "completed" else ""
    if status == "forked":
        return "result" if (res_text or "").strip() else "unknown"
    if status == "async_launched" or res_text is None:
        if handback.strip():
            return "handback"
        return "notification" if notif_result.strip() else "unknown"
    if status == "completed" or status is None:
        return "result" if res_text.strip() else ("handback" if handback.strip() else "unknown")
    return "unknown"


def link_delegations(data_dir) -> LinkReport:
    """Link every child run. A link whose report is still unknown is checked again only when its
    parent or child archive has grown since (the child may have finished, the notification may have
    arrived). A run known to have failed or been killed is never checked again."""
    rep = LinkReport()
    conn = open_index(data_dir)
    try:
        ensure_schema(conn)
        bases = {_VERSION.sub("", r["archive_path"]): r["archive_path"]
                 for r in conn.execute("SELECT archive_path FROM file")}
        sizes = {r["archive_path"]: r["src_bytes_done"] for r in conn.execute("SELECT * FROM file")}
        done, done_agents = set(), set()
        for r in conn.execute("SELECT tool_use_id, agent_id, result_kind, notif_status, parent_archive_path, "
                              "child_archive_path, parent_size, child_size FROM delegation_link"):
            same = (r[6] is not None and sizes.get(r[4]) == r[6] and sizes.get(r[5]) == r[7])
            if r[2] != "unknown" or r[3] in ("failed", "killed") or same:
                done.add(r[0])
                done_agents.add(r[1])
        scans = {}

        def scan(apath):
            if apath not in scans:
                scans[apath] = _scan_parent(data_dir, apath)
            return scans[apath]

        for base, apath in sorted(bases.items()):
            m = _META.search(base)
            if not m:
                continue
            agent_id = m[1]
            try:
                meta = _last_json("\n".join(_lines(data_dir, apath)))
            except ValueError:  # cut mid-write: the next archive sees the whole file
                continue
            tid = meta.get("toolUseId")
            if (tid and tid in done) or agent_id in done_agents:
                rep.already_done += 1
                continue
            ym_sid = base.split("/")[:3]
            sid = ym_sid[2]
            parent_path = bases.get("/".join(ym_sid) + f"/{sid}.jsonl")
            child_path = bases.get(base[: -len(".meta.json")] + ".jsonl")
            reason = None
            found = None
            if not parent_path:
                reason = "parent session file not archived"
            elif not child_path:
                reason = "child transcript not archived"
            else:
                # the spawning call is in the main session, or in a subagent file when the spawner
                # was itself a subagent (spawnDepth 2 and deeper)
                others = [a for k, a in sorted(bases.items())
                          if k.startswith("/".join(ym_sid) + "/") and k.endswith(".jsonl")
                          and a not in (parent_path, child_path)]
                for cand in [parent_path] + others:
                    uses, results, by_agent, notifs = scan(cand)
                    want = tid or by_agent.get(agent_id)
                    if want and want in uses:
                        found = (cand, want, uses, results, notifs)
                        break
                if not found:
                    tid = tid or f"agent-{agent_id}"
                    reason = "no matching Agent/Task/Skill tool_use in parent"
            if reason:
                with conn:
                    conn.execute("INSERT OR REPLACE INTO delegation_unlinked VALUES(?,?)", (tid, reason))
                rep.unlinked += 1
                continue
            parent_path, tid, uses, results, notifs = found
            use_line, use = uses[tid]
            res_line, res_text, status = results.get(tid, (None, None, None))
            notif = notifs.get(tid)
            child = _child_handback(data_dir, child_path)
            kind = _kind(res_text, status, child, notif)
            inp = use.get("input", {})
            prompt = inp.get("prompt") or inp.get("args") or ""
            with conn:
                conn.execute("INSERT OR REPLACE INTO delegation_link VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (sid, tid, agent_id, meta.get("agentType"), meta.get("description"),
                              meta.get("model") or meta.get("pickedEffortModel"), meta.get("spawnDepth"),
                              parent_path, use_line, _sha(prompt if isinstance(prompt, str) else ""), res_line,
                              child_path, _sha(child), len(child), kind,
                              notif[0] if notif else None, notif[1] if notif else None,
                              sizes.get(parent_path), sizes.get(child_path)))
                conn.execute("DELETE FROM delegation_unlinked WHERE tool_use_id=?", (tid,))
                conn.execute("DELETE FROM delegation_unlinked WHERE tool_use_id=?", (f"agent-{agent_id}",))
            rep.linked += 1
    finally:
        conn.close()
    return rep


def get_delegation(data_dir, tool_use_id) -> dict:
    """Link row plus prompt, result_text (parent tool_result), handback and report, via pointers.

    report follows result_kind: "result" -> parent tool_result, "handback" -> child
    SubagentHandback message, "notification" -> result of the parent's task-notification,
    "unknown" -> None."""
    conn = open_index(data_dir)
    try:
        ensure_schema(conn)
        row = conn.execute("SELECT * FROM delegation_link WHERE tool_use_id=?", (tool_use_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise KeyError(tool_use_id)
    d = dict(row)
    parent = _lines(data_dir, d["parent_archive_path"])
    d["prompt"] = next((b["input"].get("prompt") or b["input"].get("args") or "")
                       for b in _blocks(parent[d["parent_use_line"] - 1])
                       if b.get("type") == "tool_use" and b.get("id") == tool_use_id)
    d["result_text"] = None
    if d["parent_result_line"]:
        d["result_text"] = next(_result_text(b) for b in _blocks(parent[d["parent_result_line"] - 1])
                                if b.get("type") == "tool_result" and b.get("tool_use_id") == tool_use_id)
    d["handback"] = _child_handback(data_dir, d["child_archive_path"])
    d["notification"] = None
    if d["notif_line"]:
        d["notification"] = next((res for t, st, res in _notifications(parent[d["notif_line"] - 1])
                                  if t == tool_use_id), None)
    d["report"] = {"result": d["result_text"], "handback": d["handback"],
                   "notification": d["notification"]}.get(d["result_kind"])
    return d
