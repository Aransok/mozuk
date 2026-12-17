# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge drafting (F21 to F26): drafting packet with a privacy pass, Haiku drafter with a local qwen3 fallback,
weekly cap and rejection ledger, draft validator, and subagent definition proposals.

Everything is written under <data_dir>/forge/: packets/ (audit copies of what left the machine), pending/
(drafts, nothing installed) and ledger.jsonl (drafts, agent proposals and rejections, one JSON object per line).
Settings come from [forge.draft] in config.toml, defaults in DRAFT.
"""
import functools
import hashlib
import json
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mozuk.forge.bakeoff import LLM, _clean, ollama_chat
from mozuk.forge.embed import DEFAULT_URL, EmbedError
from mozuk.forge.label import _last_assistant_text, _plain, claude_runner
from mozuk.forge.mine import FEATURES, delegation_prompts, mine_config, prompt_features
from mozuk.forge.parse import brain_path
from mozuk.forge.playbook import search
from mozuk.private import personal_needles  # noqa: F401  also used by tests as draft.personal_needles
from mozuk.scrub import scrub_text

DRAFT = {"offline_only": False, "packet_bytes": 20 * 1024, "max_drafts_week": 3, "max_agents_week": 1,
         "reject_days": 30, "max_haiku_calls": 10, "top": 3}
EXAMPLES, REQS, CUT, FINAL_CUT, MAX_CORRECTIONS = 5, 3, 300, 600, 10
NAME = re.compile(r"^forge-[a-z0-9]+(?:-[a-z0-9]+)*$")
FORGE_JSON_KEYS = ("version", "cluster_id", "example_session_ids", "date", "outcome_baseline")
AGENT_KEYS = ("name", "description", "model", "tools")
PROMPT = ("You write one Claude Code skill from the evidence below (example sessions of a repeated user request, "
          "corrections the user made in bad sessions, and the user's own rules). Reply with ONLY the SKILL.md file:\n"
          "- frontmatter between --- lines with `name` (kebab-case, starting with forge-) and `description` (the "
          "trigger phrases the user really used, Bulgarian included, at most 1024 characters, one line)\n"
          "- short instructions\n- a `## Avoid` list taken from the corrections\n"
          "- a last line `Context: <when this skill applies>`\n"
          "Plain ASCII punctuation only: no em dashes, no curly quotes.\n\n")
# Drafting runs load no user, project or local settings (no hooks, plugins or CLAUDE.md), so the style rules the
# draft must follow travel in the packet instead (Doan 2026-12-04).
DRAFT_FLAGS = ("--setting-sources", "")
draft_runner = functools.partial(claude_runner, extra=DRAFT_FLAGS)
STYLE = ("Short sentences and simple words; imperative instructions.",
         "Plain ASCII punctuation: no em dashes, no double hyphens, no curly quotes.",
         "Cyrillic letters are fine where the user wrote Bulgarian trigger phrases.",
         "No personal names, paths, projects or secrets.",
         "Only what the evidence supports: no invented steps, tools or numbers.")
RULE_PROMPT = ("You write one standing rule for Claude Code from the evidence below (example sessions of a repeated user "
               "request, corrections the user made in bad sessions, and the user's own rules). Reply with ONLY the rule "
               "file:\n- frontmatter between --- lines with `name` (kebab-case, starting with forge-) and `description` "
               "(one line, at most 1024 characters)\n- the rule as a few short imperative lines\n"
               "- a last line `Context: <when this rule applies>`\n"
               "Plain ASCII punctuation only: no em dashes, no curly quotes.\n\n")
INCIDENT_PROMPT = ("The user of Claude Code was furious (frustration score 9 or 10) right after the assistant turn "
                   "described below. Propose the smallest fix that stops it from happening again: a rule, a skill or "
                   "an avoid-line. Reply with ONLY the file:\n- frontmatter between --- lines with `name` (kebab-case, "
                   "starting with forge-), `description` (one line, at most 1024 characters) and `fix` (rule, skill "
                   "or avoid-line)\n- a rule: a few short imperative lines; an avoid-line: one line starting with "
                   "`Avoid:`; a skill: short instructions and a `## Avoid` list\n"
                   "- a last line `Context: <when this applies>`\n"
                   "Plain ASCII punctuation only: no em dashes, no curly quotes.\n\n")
INCIDENT_MIN = 9  # R7: every score of 9 or 10 is an incident
TYPES = ("skill", "rule", "settings", "noise")
CLASSIFY_PROMPT = ("Classify the repeated user request in the evidence below. Reply with exactly one word: skill (a "
                   "repeatable task with steps), rule (a standing preference or constraint for every session), settings "
                   "(a Claude Code setting, permission or hook change) or noise (not a real repeated need).\n\n")
KEY_MAX, SAME_SHARE = 50, 0.5
FEATURE_LINES = {"file_paths": "Name the exact files or folders to work on.",
                 "output_format": "Say what the report must look like (format, length).",
                 "scope_stated": "State the scope and what is out of scope.",
                 "constraints": "Pass the rules and limits the work must follow."}


def draft_config(cfg):
    """Defaults overridden by [forge.draft] in config.toml."""
    return {**DRAFT, **cfg.get("forge", {}).get("draft", {})}


def _now(now):
    return now or datetime.now(timezone.utc)


# ---- F22 privacy

def private_pass(text, needles):
    """Scrub secrets again, then replace each personal value (longest first, any case) with [PRIVATE]."""
    text = scrub_text(text)[0]
    for n in sorted(needles, key=len, reverse=True):
        text = re.sub(re.escape(n), "[PRIVATE]", text, flags=re.I)
    return text


# ---- F21 packet

def _brain(data_dir):
    conn = sqlite3.connect(brain_path(data_dir), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def packet_parts(cfg, cluster_id):
    """The pattern row, the best-outcome example sessions (best first), corrections from bad-outcome sessions and
    the playbook rules (F29) for one pattern. Texts are code-stripped, scrubbed and cut."""
    data_dir = Path(cfg["data_dir"])
    archive = data_dir / "archive"
    conn = _brain(data_dir)
    try:
        p = conn.execute("SELECT * FROM pattern WHERE cluster_id=?", (cluster_id,)).fetchone()
        if p is None:
            raise ValueError(f"no pattern {cluster_id}; run `mozuk forge mine` first")
        reqs = {}
        for sid, text in conn.execute("SELECT r.session_id, r.text FROM pattern_request p JOIN request r "
                                      "ON r.id = p.request_id WHERE p.cluster_id=? ORDER BY r.id", (cluster_id,)):
            reqs.setdefault(sid, []).append(text)
        all_scores = dict(conn.execute("SELECT session_id, score FROM session_score"))
        scores = {s: all_scores.get(s, 0.0) for s in reqs}
        ranked = sorted(reqs, key=lambda s: (-scores[s], s))
        examples = []
        for sid in ranked[:EXAMPLES]:
            apath = conn.execute("SELECT archive_path FROM session WHERE session_id=? ORDER BY archive_path LIMIT 1",
                                 (sid,)).fetchone()
            sigs = sorted({r[0] for r in conn.execute("SELECT kind FROM outcome_signal WHERE session_id=?", (sid,))})
            agents = sorted({r[0] or "?" for r in conn.execute("SELECT agent_type FROM delegation WHERE session_id=?",
                                                               (sid,))})
            final = _plain(_last_assistant_text(archive / apath[0])) if apath else ""
            examples.append({"session_id": sid, "score": scores[sid],
                             "requests": [_plain(t)[:CUT] for t in reqs[sid][:REQS]],
                             "steps": f"signals: {', '.join(sigs) or 'none'}; delegations: {', '.join(agents) or 'none'}",
                             "final": final[-FINAL_CUT:]})
        high = mine_config(cfg)["high_score"]
        bad = [s for s in ranked if scores[s] < high]
        corrections = [_plain(r[0])[:CUT] for s in bad for r in conn.execute(
            "SELECT text FROM correction WHERE session_id=? ORDER BY line", (s,))][:MAX_CORRECTIONS]
    finally:
        conn.close()
    try:
        rules = [{"where": f"{h['path']} | {h['heading']}", "text": _plain(h["text"])[:FINAL_CUT]}
                 for h in search(cfg, " ".join(examples[0]["requests"])[:500] if examples else "")]
    except EmbedError:  # no embedder reachable: a packet without rules is still a packet
        rules = []
    return dict(p), examples, corrections, rules


def render_packet(pattern, examples, corrections, rules):
    out = [f"# Pattern {pattern['cluster_id']}",
           f"frequency={pattern['frequency']} sessions={pattern['sessions']} mean_outcome={pattern['mean_outcome']:.2f}",
           "", "## Example sessions, best outcome first"]
    for i, e in enumerate(examples, 1):
        out += [f"### Example {i} (outcome {e['score']:.2f})", "Requests:", *[f"- {r}" for r in e["requests"]],
                f"Key steps: {e['steps']}", f"Final approach: {e['final'] or '-'}", ""]
    out += ["## Style rules", *[f"- {s}" for s in STYLE], "", "## Corrections from bad-outcome sessions", *([f"- {c}" for c in corrections] or ["- none"]), "",
            "## Playbook rules"]
    for r in rules:
        out += [f"### {r['where']}", r["text"], ""]
    return "\n".join(out) + "\n"


def build_packet(cfg, cluster_id, needles=None, parts=None):
    """F21, F22: (packet text, example session ids, pattern row). Privacy pass, then the size cap: the lowest-score examples go
    first, then corrections, then rules, then a hard cut."""
    cap = draft_config(cfg)["packet_bytes"]
    needles = personal_needles() if needles is None else needles
    pattern, examples, corrections, rules = parts or packet_parts(cfg, cluster_id)
    examples, corrections, rules = list(examples), list(corrections), list(rules)
    while True:
        text = private_pass(render_packet(pattern, examples, corrections, rules), needles)
        if len(text.encode("utf-8")) <= cap:
            break
        cut = next((x for x in (examples, corrections, rules) if x), None)
        if cut is None:
            text = text.encode("utf-8")[:cap].decode("utf-8", "ignore")
            break
        cut.pop()  # examples are best first, so pop drops the lowest score
    return text, [e["session_id"] for e in examples], pattern


def save_packet(data_dir, cluster_id, text, now=None):
    d = Path(data_dir) / "forge" / "packets"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{_now(now).strftime('%Y%m%dT%H%M%S')}-pattern-{cluster_id}.md"
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


# ---- F24 ledger

def ledger_path(data_dir):
    return Path(data_dir) / "forge" / "ledger.jsonl"


def pattern_key(data_dir, cluster_id):
    """Content key of a pattern: sorted hashes of its normalized request texts (at most KEY_MAX). Cluster ids change
    between mine runs; the requests behind a pattern do not."""
    conn = _brain(data_dir)
    try:
        texts = [r[0] for r in conn.execute("SELECT r.text FROM pattern_request p JOIN request r ON r.id = p.request_id "
                                            "WHERE p.cluster_id=?", (cluster_id,))]
    except sqlite3.OperationalError:
        texts = []
    finally:
        conn.close()
    hashes = {hashlib.sha256(" ".join((t or "").lower().split()).encode()).hexdigest()[:16] for t in texts}
    return sorted(hashes)[:KEY_MAX]


def same_pattern(a, b):
    """True when two content keys share at least SAME_SHARE of the smaller one."""
    a, b = set(a or ()), set(b or ())
    return bool(a and b) and len(a & b) >= SAME_SHARE * min(len(a), len(b))


def ledger_add(data_dir, kind, cluster_id=None, name=None, now=None, **extra):
    """kind: draft, agent or reject (T12 writes rejections). A pattern row also stores its content key."""
    p = ledger_path(data_dir)
    key = pattern_key(data_dir, cluster_id) if cluster_id is not None else []
    p.parent.mkdir(parents=True, exist_ok=True)
    row = {"ts": _now(now).isoformat(timespec="seconds"), "kind": kind, "cluster_id": cluster_id, "name": name,
           "key": key, **extra}
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row) + "\n")


def ledger(data_dir):
    p = ledger_path(data_dir)
    if not p.is_file():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _within(rows, kinds, days, now, key=None):
    since = _now(now) - timedelta(days=days)
    return [r for r in rows if r["kind"] in kinds and datetime.fromisoformat(r["ts"]) > since
            and (key is None or same_pattern(r.get("key"), key))]


def blocked(data_dir, cluster_id, dc, now=None):
    """Why a pattern may not be drafted now, or None. A rejection or an earlier draft blocks it for reject_days,
    matched by content key (same_pattern), so it follows the pattern when mine renumbers clusters."""
    rows = ledger(data_dir)
    if _within(rows, ("reject", "draft"), dc["reject_days"], now, pattern_key(data_dir, cluster_id)):
        return "rejected or drafted recently"
    if len(_within(rows, ("draft",), 7, now)) >= dc["max_drafts_week"]:
        return "weekly draft cap reached"
    return None


# ---- verdicts: skill, rule, settings or noise per pattern, keyed by content

def verdicts_path(data_dir):
    return Path(data_dir) / "forge" / "verdicts.jsonl"


def verdict_add(data_dir, cluster_id, type_, source, note=None, covered_by=None, now=None):
    """Append a verdict keyed by the pattern's content key. -> the row, or None when the pattern has no requests."""
    key = pattern_key(data_dir, cluster_id)
    if not key or type_ not in TYPES:
        return None
    row = {"ts": _now(now).isoformat(timespec="seconds"), "key": key, "cluster_id": cluster_id,
           "real": type_ != "noise", "type": type_, "source": source}
    row.update({k: v for k, v in (("note", note), ("covered_by", covered_by)) if v})
    p = verdicts_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row) + "\n")
    return row


def verdict(data_dir, cluster_id):
    """Latest verdict matching the pattern's content; any human verdict beats every auto one. None when unmarked."""
    p = verdicts_path(data_dir)
    if not p.is_file():
        return None
    key = pattern_key(data_dir, cluster_id)
    rows = [r for r in (json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip())
            if same_pattern(r.get("key"), key)]
    human = [r for r in rows if r.get("source") == "human"]
    return (human or rows or [None])[-1]


# ---- F25 validator

def _bad_chars(text):
    """Non-ASCII characters other than letters and marks (so Cyrillic trigger phrases pass, em dashes do not)."""
    return sorted({c for c in text if ord(c) > 127 and unicodedata.category(c)[0] not in "LM"})


def frontmatter(text):
    """{key: value} of single-line `key: value` frontmatter, or None when there is none."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    out = {}
    for ln in lines[1:]:
        if ln.strip() == "---":
            return out
        k, sep, v = ln.partition(":")
        if sep and not ln.startswith((" ", "\t")):
            out[k.strip()] = v.strip().strip("\"'")
    return None


def check_skill(skill_md, meta):
    """F25: problems with a skill draft (SKILL.md text, forge.json dict); [] means valid."""
    fm = frontmatter(skill_md)
    if fm is None:
        return ["no frontmatter"]
    errs = []
    if not NAME.match(fm.get("name", "")):
        errs.append("name must be kebab-case and start with forge-")
    desc = fm.get("description", "")
    if not desc:
        errs.append("missing description")
    elif len(desc) > 1024:
        errs.append("description over 1024 characters")
    if not re.search(r"^#+\s*avoid\b", skill_md, re.I | re.M):
        errs.append("missing avoid list")
    if not re.search(r"^Context:\s*\S", skill_md, re.M):
        errs.append("missing context line")
    missing = [k for k in FORGE_JSON_KEYS if k not in (meta or {})]
    if missing:
        errs.append("forge.json missing " + ", ".join(missing))
    bad = _bad_chars(skill_md + json.dumps(meta or {}, ensure_ascii=False))
    if bad:
        errs.append("non-ASCII punctuation: " + " ".join(f"U+{ord(c):04X}" for c in bad))
    return errs


def validate_skill(path):
    """F25 on a written draft folder (T12 calls this before approve)."""
    path = Path(path)
    try:
        md = (path / "SKILL.md").read_text(encoding="utf-8")
        meta = json.loads((path / "forge.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"unreadable draft: {type(e).__name__}"]
    errs = check_skill(md, meta)
    if (frontmatter(md) or {}).get("name") != path.name:
        errs.append("folder name differs from the skill name")
    return errs


def check_agent(text):
    """F26: problems with an agent definition; [] means valid."""
    fm = frontmatter(text)
    if fm is None:
        return ["no frontmatter"]
    errs = [f"missing {k}" for k in AGENT_KEYS if not fm.get(k)]
    if fm.get("name") and not NAME.match(fm["name"]):
        errs.append("name must be kebab-case and start with forge-")
    if _bad_chars(text):
        errs.append("non-ASCII punctuation")
    return errs


def check_rule(text):
    """Problems with a rule draft; [] means valid."""
    fm = frontmatter(text)
    if fm is None:
        return ["no frontmatter"]
    errs = []
    if not NAME.match(fm.get("name", "")):
        errs.append("name must be kebab-case and start with forge-")
    desc = fm.get("description", "")
    if not desc:
        errs.append("missing description")
    elif len(desc) > 1024:
        errs.append("description over 1024 characters")
    if not re.search(r"^Context:\s*\S", text, re.M):
        errs.append("missing context line")
    if _bad_chars(text):
        errs.append("non-ASCII punctuation")
    return errs


# ---- F23 drafter

def _fence(text):
    m = re.search(r"```(?:markdown|md)?\s*\n(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip() + "\n"


def draft_one(packet, dc, runner=draft_runner, local=None, calls=None, prompt=PROMPT):
    """(SKILL.md text, model). offline_only goes straight to the local model; otherwise Haiku through `claude -p`
    (counted in calls["haiku"]), and the local model when the claude run fails."""
    local = local or (lambda p: ollama_chat(p, LLM, dc.get("ollama_url", DEFAULT_URL)))
    prompt = prompt + packet
    if not dc["offline_only"]:
        calls["haiku"] += 1
        try:
            return _fence(runner(prompt)), "haiku"
        except Exception:  # binary missing, non-zero exit or timeout: the local model drafts instead
            pass
    return _fence(_clean(local(prompt))), LLM


def write_skill(data_dir, md, meta):
    """(name, []) on success; (name or None, problems) without writing anything otherwise."""
    name = (frontmatter(md) or {}).get("name")
    errs = check_skill(md, meta)
    if errs:
        return name, errs
    d = Path(data_dir) / "forge" / "pending" / name
    if d.exists():
        return name, ["a pending draft with this name exists"]
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(md, encoding="utf-8", newline="\n")
    (d / "forge.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")
    return name, []


def write_rule(data_dir, md):
    """(name, []) after writing pending/rule-<name>.md; (name or None, problems) without writing otherwise."""
    name = (frontmatter(md) or {}).get("name")
    errs = check_rule(md)
    if errs:
        return name, errs
    p = Path(data_dir) / "forge" / "pending" / f"rule-{name}.md"
    if p.exists():
        return name, ["a pending rule with this name exists"]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(md, encoding="utf-8", newline="\n")
    return name, []


def run_classify(cfg, runner=draft_runner, local=None, needles=None, now=None):
    """Auto type for uncovered patterns without a verdict, through the drafting runner (local model as fallback),
    within max_haiku_calls. A reply that is not exactly one of TYPES leaves the pattern unclassified."""
    dc = {**draft_config(cfg), "ollama_url": cfg.get("ollama_url", DEFAULT_URL)}
    data_dir = Path(cfg["data_dir"])
    rep = {"classified": [], "unclassified": [], "haiku_limit": False}
    calls = {"haiku": 0}
    for cid in _uncovered(data_dir):
        if verdict(data_dir, cid):
            continue
        if len(rep["classified"]) + len(rep["unclassified"]) >= dc["max_haiku_calls"]:  # local runs share the budget
            rep["haiku_limit"] = True
            break
        text, _, _ = build_packet(cfg, cid, needles)
        save_packet(data_dir, cid, text, now)
        v = _classify(data_dir, cid, text, dc, runner, local, calls, now)
        if v:
            rep["classified"].append((cid, v["type"]))
        else:
            rep["unclassified"].append(cid)
    rep["haiku_calls"] = calls["haiku"]
    return rep


def _classify(data_dir, cid, packet, dc, runner, local, calls, now):
    """Auto verdict row for one pattern from its packet, or None when the reply is not exactly one of TYPES."""
    try:
        word = draft_one(packet, dc, runner, local, calls, CLASSIFY_PROMPT)[0].strip().strip(".`'\"").lower()
    except Exception:
        return None
    return verdict_add(data_dir, cid, word, "auto", now=now)  # None for a word outside TYPES


def _uncovered(data_dir):
    conn = _brain(data_dir)
    try:
        return [r[0] for r in conn.execute("SELECT cluster_id FROM pattern WHERE covered_by IS NULL "
                                           "ORDER BY value DESC, cluster_id")]
    except sqlite3.OperationalError:  # no pattern table: mine has not run
        return []
    finally:
        conn.close()


def _incidents(data_dir):
    """R7: [(incident id, session id, text, reasons, blame, session score)] scored INCIDENT_MIN or more, highest first;
    scripted sessions never count. The id is archive_path:line and stays local (ledger only)."""
    conn = _brain(data_dir)
    try:
        rows = conn.execute(
            "SELECT c.archive_path, c.line, c.session_id, q.text, c.reasons, c.blame, "
            "(SELECT score FROM session_score s WHERE s.session_id=c.session_id) "
            "FROM correction_score c JOIN request q USING(archive_path, line) WHERE c.score >= ? "
            "AND c.session_id NOT IN (SELECT session_id FROM session WHERE automation=1) "
            "ORDER BY c.score DESC, c.archive_path, c.line", (INCIDENT_MIN,)).fetchall()
    except sqlite3.OperationalError:  # no correction_score table: score has not run
        return []
    finally:
        conn.close()
    return [(f"{p}:{ln}", sid, t or "", json.loads(r or "[]"), json.loads(b) if b else None, s)
            for p, ln, sid, t, r, b, s in rows]


def incident_packet(text, reasons, blame):
    """What happened (the message), why (the blamed assistant turn) and the style rules. Not yet privacy-passed."""
    from mozuk.forge.lexicon import scorable
    b = blame or {}
    join = lambda k: ", ".join(b.get(k) or []) or "none"  # noqa: E731
    return "\n".join([
        "# Incident", "", "## What happened", f"User message: {_plain(scorable(text))[:CUT]}",
        f"Score reasons: {', '.join(reasons) or 'none'}", "", "## Why: the assistant turn right before it",
        f"tools: {join('tools')}", f"skills: {join('skills')}", f"subagents: {join('subagents')}",
        f"mcp servers: {join('mcp_servers')}", f"model: {b.get('model') or 'unknown'}", "",
        "## Style rules", *[f"- {s}" for s in STYLE], ""])


def _draft_incidents(dc, data_dir, rep, calls, limit, runner, local, needles, now, leaks):
    """R7: one pending rule or skill per new incident, before any pattern draft. Same privacy pass, a gitleaks gate
    on what would leave the machine, the weekly draft cap and the per-run call limit."""
    done = {r.get("incident") for r in ledger(data_dir) if r.get("incident")}
    for iid, sid, text, reasons, blame, baseline in _incidents(data_dir):
        if iid in done:
            continue
        if len(_within(ledger(data_dir), ("draft",), 7, now)) >= dc["max_drafts_week"]:
            break
        if limit():
            rep["haiku_limit"] = True
            break
        packet = private_pass(incident_packet(text, reasons, blame), personal_needles() if needles is None else needles)
        try:
            flagged = (leaks or _gitleaks)([("md", packet)])
        except Exception:  # gitleaks missing or failing: fail closed, nothing leaves
            flagged = {0}
        if flagged:
            rep["incident_blocked"] += 1
            continue
        try:
            md, model = draft_one(packet, dc, runner, local, calls, INCIDENT_PROMPT)
        except Exception:
            rep["failed"].append(iid)
            continue
        kind = "skill" if (frontmatter(md) or {}).get("fix") == "skill" else "rule"  # an avoid-line is a one-line rule
        meta = {"version": 1, "cluster_id": None, "example_session_ids": [sid], "date": _now(now).date().isoformat(),
                "outcome_baseline": baseline or 0.0, "model": model, "incident": iid}
        name, errs = write_skill(data_dir, md, meta) if kind == "skill" else write_rule(data_dir, md)
        if errs:
            rep["invalid"].append(iid)
            continue
        ledger_add(data_dir, "draft", None, name, now, type=kind, incident=iid)
        rep["incidents"].append((iid, name))


def _gitleaks(items):
    from mozuk.forge.vaultprop import gitleaks_flags  # vaultprop imports this module
    return gitleaks_flags(items)


def run_draft(cfg, runner=draft_runner, local=None, needles=None, now=None, leaks=None):
    """F21 to F25 for the top new (not covered) patterns. Returns counts and ids only. A pattern without a verdict
    is classified first (F41, same packet, same Haiku limit); a bad reply skips it this run.
    Before any pattern: Haiku reviews unclear flagged corrections (R4), then incidents are drafted (R7); all share
    the per-run limit. leaks: the gitleaks check for incident packets (tests pass a fake)."""
    from mozuk.forge.score import review_unclear
    dc = {**draft_config(cfg), "ollama_url": cfg.get("ollama_url", DEFAULT_URL)}
    data_dir = Path(cfg["data_dir"])
    ids = _uncovered(data_dir)
    rep = {"patterns": len(ids), "drafted": [], "blocked": [], "invalid": [], "failed": [], "packets": 0,
           "haiku_limit": False, "skipped": [], "classified": [], "reviewed": 0, "incidents": [],
           "incident_blocked": 0}
    calls = {"haiku": 0}
    limit = lambda: not dc["offline_only"] and calls["haiku"] >= dc["max_haiku_calls"]  # noqa: E731
    if not dc["offline_only"]:  # R4 has no local fallback: offline, nothing is asked
        rep["reviewed"] = review_unclear(data_dir, runner, calls, dc["max_haiku_calls"])
    _draft_incidents(dc, data_dir, rep, calls, limit, runner, local, needles, now, leaks)
    for cid in ids:
        if len(rep["drafted"]) >= dc["top"]:
            break
        v = verdict(data_dir, cid)
        if v and (v["type"] not in ("skill", "rule") or v.get("covered_by")):
            rep["skipped"].append(cid)
            continue
        why = blocked(data_dir, cid, dc, now)
        if why:
            rep["blocked"].append(cid)
            if why.startswith("weekly"):
                break
            continue
        if limit():
            rep["haiku_limit"] = True  # the hard per-run limit (F24): no more packets leave this run
            break
        text, sessions, pattern = build_packet(cfg, cid, needles)
        save_packet(data_dir, cid, text, now)
        rep["packets"] += 1
        if v is None:
            v = _classify(data_dir, cid, text, dc, runner, local, calls, now)
            if v:
                rep["classified"].append((cid, v["type"]))
            if not v or v["type"] not in ("skill", "rule"):
                rep["skipped"].append(cid)
                continue
            if limit():
                rep["haiku_limit"] = True
                break
        kind = v["type"]
        try:
            md, model = draft_one(text, dc, runner, local, calls, RULE_PROMPT if kind == "rule" else PROMPT)
        except Exception:  # both drafters failed for this pattern
            rep["failed"].append(cid)
            continue
        meta = {"version": 1, "cluster_id": cid, "example_session_ids": sessions,
                "date": _now(now).date().isoformat(), "outcome_baseline": pattern["mean_outcome"], "model": model}
        name, errs = write_rule(data_dir, md) if kind == "rule" else write_skill(data_dir, md, meta)
        if errs:
            rep["invalid"].append(cid)
            continue
        ledger_add(data_dir, "draft", cid, name, now, **({"type": "rule"} if kind == "rule" else {}))
        rep["drafted"].append((cid, name))
    rep["haiku_calls"] = calls["haiku"]
    return rep


# ---- F26 agent proposals

def agent_definition(items, meta, high):
    """What high-score delegation prompts of the busiest agent type had in common, as an agent definition.
    items: [(delegation id, prompt, model, score)]; meta: {delegation id: (agent_type, tools json)}.
    -> (name, text) or None when no agent type has a high-score run."""
    groups = {}
    for did, prompt, model, score in items:
        groups.setdefault(meta[did][0] or "unknown", []).append((did, prompt, model, score))
    best = sorted(((sum(s >= high for *_, s in g), t) for t, g in groups.items()), key=lambda x: (-x[0], x[1]))
    if not best or best[0][0] == 0:
        return None
    n_high, atype = best[0]
    good = [(d, prompt_features(p, m)) for d, p, m, s in groups[atype] if s >= high]
    poor = [prompt_features(p, m) for _, p, m, s in groups[atype] if s < high]
    share = lambda fs, k: sum(f[k] for f in fs) / len(fs) if fs else 0.0  # noqa: E731
    lines = [FEATURE_LINES[k] for k in FEATURES
             if share([f for _, f in good], k) >= 0.5 and share([f for _, f in good], k) >= share(poor, k)]
    models = sorted({f["model"] for _, f in good if f["model"] != "unknown"})
    model = max(models, key=lambda m: (sum(f["model"] == m for _, f in good), m)) if models else "inherit"
    tools = sorted({t for d, _ in good for t in json.loads(meta[d][1] or "{}")})
    slug = re.sub(r"[^a-z0-9]+", "-", atype.lower()).strip("-") or "agent"
    name = f"forge-{slug}"
    text = "\n".join([
        "---", f"name: {name}",
        f"description: Use for {atype} work. Brief mined from {n_high} high-score delegations of this type.",
        f"model: {model}", f"tools: {', '.join(tools) or 'Read, Grep, Glob'}", "---", "",
        f"You do the {atype} work the main agent hands you. What the best briefs for this kind of work had in common:",
        "", *([f"- {ln}" for ln in lines] or ["- No shared feature stood out; ask for scope and output format."]),
        "", "If the brief lacks one of these, say which one in your report.", ""])
    return name, text


def propose_agent(cfg, items=None, now=None):
    """F26: at most max_agents_week per 7 days, written to pending/<name>.md. -> name, or None with a reason."""
    data_dir = Path(cfg["data_dir"])
    dc = draft_config(cfg)
    if len(_within(ledger(data_dir), ("agent",), 7, now)) >= dc["max_agents_week"]:
        return None, "weekly agent cap reached"
    conn = _brain(data_dir)
    try:
        items = delegation_prompts(data_dir, conn) if items is None else items
        meta = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, agent_type, tools FROM delegation")}
    finally:
        conn.close()
    got = agent_definition(items, meta, mine_config(cfg)["high_score"])
    if got is None:
        return None, "no high-score delegations"
    name, text = got
    if check_agent(text):
        return None, "invalid definition"
    p = data_dir / "forge" / "pending" / f"{name}.md"
    if p.exists():
        return None, "a pending agent with this name exists"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    ledger_add(data_dir, "agent", None, name, now)
    return name, None
