# SPDX-License-Identifier: AGPL-3.0-or-later
"""Playbook source (F29): claude-playbook markdown -> heading sections with vectors in sessions.brain.

Read-only: only the `*.md` files matched by KINDS in the playbook (vault snippets included), `<claude_home>/skills/*/SKILL.md`, the skills and
agents of installed plugins (`<claude_home>/plugins/installed_plugins.json`) and `skill_roots` are opened.
Stored paths are labels (`~/.claude/skills/...`, `<plugin:NAME>/...`), never the home dir.
Search fuses FTS5 BM25 and vector ranks with RRF; the cosine floor gates every hit (brain v2 spec section 9).
Writes go to <data_dir> only (sessions.brain tables `rule_file`, `rule_section`, and the embed cache).
"""
import hashlib
import json
import re
import sqlite3
from pathlib import Path

import numpy as np

from .embed import EmbedError, cached
from .parse import brain_path

# mozuk-lab/src/mozuk/forge/playbook.py -> the claude-playbook folder next to mozuk-lab
DEFAULT_PLAYBOOK = Path(__file__).resolve().parents[4] / "claude-playbook"
# kind -> glob under the playbook root. Nothing else in the playbook is ever opened.
KINDS = {
    "rule": ".claude/rules/*.md",
    "skill": "plugins/*/skills/*/SKILL.md",
    "agent": "plugins/*/agents/*.md",
    "catalog": "plugins/toolbox/skills/toolbox/catalog.md",
    "idea": "ideas/*.md",
    "vault": "vault/snippets/*/*.md",
}
MIN_SIM = 0.50  # absolute floor, bge-m3 cosine: off-topic "bake a cake" tops at 0.493 (blender bake skills),
# real tasks top at 0.565 or more (T14 real-data check); override with `rules_min_sim`
MARGIN = 0.05   # relative cutoff: keep hits within this of the best one; override with `rules_margin`
MIN_HITS = 1    # the top hit above the floor is always kept; the rest only within MARGIN of it (Doan 2026-12-04)
TOP_K = 5
CANDIDATES = 50  # per retriever, before fusion
RRF_K = 60
MAX_TERMS = 32   # query words sent to FTS
EXCERPT = 600   # chars of section text per hit
MAX_OUT = 4000  # chars of the whole tool answer

SCHEMA = """
CREATE TABLE IF NOT EXISTS rule_file (path TEXT PRIMARY KEY, kind TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rule_section (path TEXT NOT NULL, kind TEXT NOT NULL, heading TEXT NOT NULL,
                                         line_start INTEGER NOT NULL, line_end INTEGER NOT NULL, text TEXT NOT NULL,
                                         vec BLOB NOT NULL);
"""
FTS_SCHEMA = ("CREATE VIRTUAL TABLE IF NOT EXISTS fts.rule_fts USING fts5(heading, label, text, kind UNINDEXED, "
              "line UNINDEXED, tokenize='unicode61 remove_diacritics 2')")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def playbook_root(cfg) -> Path:
    return Path(cfg.get("playbook_path") or DEFAULT_PLAYBOOK).expanduser()


def rules_dir(cfg) -> Path:
    return playbook_root(cfg) / ".claude" / "rules"


def playbook_files(root: Path) -> dict:
    """posix path relative to root -> (kind, path) for every KINDS match; links leading elsewhere are skipped."""
    if not root.is_dir():
        raise FileNotFoundError(f"playbook folder not found: {root}. Set `playbook_path` in config.toml")
    real = root.resolve()
    out = {}
    for kind, pattern in KINDS.items():
        for p in sorted(root.glob(pattern)):
            rel = p.relative_to(root)
            if p.suffix == ".md" and p.is_file() and p.resolve() == real / rel:
                out[rel.as_posix()] = (kind, p)
    return out


def plugin_skills(prefix, root: Path) -> list:
    """[(label rel to root, SKILL.md path, skill name)] of one installed plugin, the way Claude Code finds them:
    `skills/*/SKILL.md`, every path in plugin.json `skills` (a string or a list; a folder holding SKILL.md is one skill,
    else each child folder with a SKILL.md is) and a root SKILL.md. Paths resolving outside the plugin are skipped;
    examples, tests and node_modules are never scanned."""
    real, pname = root.resolve(), prefix[len("<plugin:"):].split(">")[0].split("@")[0]
    try:
        extra = json.loads((root / ".claude-plugin" / "plugin.json").read_text("utf-8")).get("skills")
    except (OSError, ValueError, AttributeError):
        extra = None
    entries = ["skills"] + ([extra] if isinstance(extra, str) else [e for e in extra if isinstance(e, str)]
                            if isinstance(extra, list) else [])
    singles = [root] if (root / "SKILL.md").is_file() else []
    out, seen = [], set()
    for e in entries:
        d = root / e
        if not d.is_dir() or not d.resolve().is_relative_to(real):
            continue
        singles += [d] if (d / "SKILL.md").is_file() else [c for c in sorted(d.iterdir())
                                                           if c.is_dir() and not c.name.startswith(".")]
    for d in singles:
        f = d / "SKILL.md"
        r = f.resolve()
        if f.is_file() and r.is_relative_to(real) and r not in seen:
            seen.add(r)
            out.append((r.relative_to(real).as_posix(), f, pname if r.parent == real else d.name))
    return out


def extra_sources(cfg) -> list:
    """(label prefix, folder, kind, layout); layout 'dirs' is <folder>/*/SKILL.md, 'files' is <folder>/*.md,
    'plugin' is plugin_skills (folder is the plugin installPath)."""
    out = []
    if cfg.get("claude_home"):
        home = Path(cfg["claude_home"]).expanduser()
        out.append(("~/.claude/skills/", home / "skills", "skill", "dirs"))
        plugins = home / "plugins"
        try:
            installed = json.loads((plugins / "installed_plugins.json").read_text("utf-8")).get("plugins", {})
        except (OSError, ValueError):
            installed = {}
        for name, installs in sorted(installed.items()):
            for inst in installs if isinstance(installs, list) else []:
                path = Path(inst.get("installPath") or "")
                if inst.get("installPath") and path.resolve().is_relative_to(plugins.resolve()):  # no escape from plugins/
                    out += [(f"<plugin:{name}>/", path, "skill", "plugin"),
                            (f"<plugin:{name}>/agents/", path / "agents", "agent", "files")]
    for r in cfg.get("skill_roots") or []:
        r = Path(r).expanduser()
        out.append((f"<root:{r.name}>/", r, "skill", "dirs"))
    return out


def all_files(cfg) -> dict:
    """label -> (kind, path): the playbook first, then extra_sources. Deduped by resolved path; a file must
    resolve inside the folder it was found in (a skill folder may itself be a link or junction)."""
    files = playbook_files(playbook_root(cfg))
    seen = {p.resolve() for _, p in files.values()}
    for prefix, folder, kind, layout in extra_sources(cfg):
        if not folder.is_dir():
            continue
        if layout == "plugin":
            cands = [(rel, f, folder.resolve()) for rel, f, _ in plugin_skills(prefix, folder)]
        elif layout == "dirs":
            cands = [(d.name + "/SKILL.md", d / "SKILL.md", d.resolve()) for d in sorted(folder.iterdir())
                     if d.is_dir() and not d.name.startswith(".")]
        else:
            cands = [(f.name, f, folder.resolve()) for f in sorted(folder.glob("*.md"))]
        for rel, f, box in cands:
            real = f.resolve()
            if f.is_file() and real.is_relative_to(box) and real not in seen and prefix + rel not in files:
                seen.add(real)
                files[prefix + rel] = (kind, f)
    return files


def split_sections(text: str) -> list[dict]:
    """One section per markdown heading (fenced code ignored); text before the first heading is a section too.
    Sections with no body under the heading are dropped."""
    lines = text.splitlines()
    starts, fence = [], False
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and (m := HEADING.match(ln)):
            starts.append((i, m.group(2)))
    if not starts or starts[0][0] > 0:
        starts.insert(0, (0, ""))
    out = []
    for n, (i, head) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        body = lines[i + (1 if head else 0):end]
        if any(b.strip() for b in body):
            out.append({"heading": head, "line_start": i + 1, "line_end": end, "text": "\n".join(lines[i:end]).strip()})
    return out


def vault_section(text: str) -> list[dict]:
    """A vault snippet is one section: its header's title, tags, kind and summary. The code is not indexed."""
    head = text.partition("\n---\n")[0]
    meta = {k.strip(): v.strip() for k, sep, v in (ln.partition(":") for ln in head.splitlines()) if sep}
    if not meta.get("title"):
        return []
    body = "\n".join([f"# {meta['title']}", f"tags: {meta.get('tags', '')}", f"kind: {meta.get('kind', 'code')}",
                      f"summary: {meta.get('summary', '')}"])
    return [{"heading": meta["title"], "line_start": 1, "line_end": len(text.splitlines()), "text": body}]


def connect(data_dir):
    p = brain_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=30)
    fresh = not conn.execute("SELECT 1 FROM sqlite_master WHERE name='rule_section'").fetchone()
    if not fresh and "kind" not in {r[1] for r in conn.execute("PRAGMA table_info(rule_section)")}:
        conn.executescript("DROP TABLE rule_section; DROP TABLE IF EXISTS rule_file;")  # first T14 layout; re-index
        fresh = True
    conn.executescript(SCHEMA)
    # FTS lives in its own file: parse.py drops every brain table on a schema change, and FTS5 shadow tables
    # cannot be dropped one by one in any order.
    (Path(data_dir) / "forge").mkdir(parents=True, exist_ok=True)
    conn.execute("ATTACH DATABASE ? AS fts", (str(Path(data_dir) / "forge" / "rules_fts.sqlite"),))
    new_fts = not conn.execute("SELECT 1 FROM fts.sqlite_master WHERE name='rule_fts'").fetchone()
    conn.execute(FTS_SCHEMA)
    if fresh or new_fts:
        rebuild_fts(conn)
    return conn


def rebuild_fts(conn):
    with conn:
        conn.execute("DELETE FROM fts.rule_fts")
        conn.execute("INSERT INTO fts.rule_fts (heading, label, text, kind, line) "
                     "SELECT heading, path, text, kind, line_start FROM rule_section")


def fts_query(task: str) -> str:
    """Words as quoted FTS5 terms joined with OR: no FTS syntax from the user ever reaches MATCH."""
    words = [w for w in re.findall(r"\w+", task.lower()) if len(w) > 1]
    return " OR ".join(f'"{w}"' for w in list(dict.fromkeys(words))[:MAX_TERMS])


def rrf(rank_fts, rank_vec, w_fts=1.0, w_vec=1.0) -> float:
    """Reciprocal rank fusion; a rank is 1-based, None when that retriever did not return the candidate."""
    return (w_fts / (RRF_K + rank_fts) if rank_fts else 0.0) + (w_vec / (RRF_K + rank_vec) if rank_vec else 0.0)


def index(cfg, emb=None) -> dict:
    """Embed changed playbook files, drop deleted ones. A file is skipped when sha256(model name + bytes) is unchanged."""
    files = all_files(cfg)
    emb = emb or cached(cfg)
    conn = connect(cfg["data_dir"])
    try:
        have = dict(conn.execute("SELECT path, hash FROM rule_file"))
        embedded, kept, contents = 0, set(), set()
        for rel, (kind, p) in files.items():
            raw = p.read_bytes()
            if (kind, raw) in contents:  # the same file copied to two places (playbook plugin and its install)
                continue
            contents.add((kind, raw))
            kept.add(rel)
            h = hashlib.sha256(emb.name.encode() + b"\0" + raw).hexdigest()
            if have.get(rel) == h:
                continue
            text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
            secs = vault_section(text) if kind == "vault" else split_sections(text)
            stem = p.parent.name if p.name == "SKILL.md" else p.stem
            title = next((s["heading"] for s in secs if s["heading"]), stem)
            vecs = emb.embed_docs([f"{title}\n{s['text']}" for s in secs]) if secs else []
            with conn:
                conn.execute("DELETE FROM rule_section WHERE path=?", (rel,))
                conn.execute("DELETE FROM fts.rule_fts WHERE label=?", (rel,))
                conn.executemany("INSERT INTO rule_section VALUES (?,?,?,?,?,?,?)",
                                 [(rel, kind, s["heading"] or stem, s["line_start"], s["line_end"], s["text"],
                                   (v / (np.linalg.norm(v) or 1)).astype(np.float32).tobytes())
                                  for s, v in zip(secs, vecs)])
                conn.executemany("INSERT INTO fts.rule_fts (heading, label, text, kind, line) VALUES (?,?,?,?,?)",
                                 [(s["heading"] or stem, rel, s["text"], kind, s["line_start"]) for s in secs])
                conn.execute("INSERT OR REPLACE INTO rule_file VALUES (?,?,?)", (rel, kind, h))
            embedded += len(secs)
        gone = set(have) - kept
        with conn:
            for rel in gone:
                conn.execute("DELETE FROM rule_section WHERE path=?", (rel,))
                conn.execute("DELETE FROM fts.rule_fts WHERE label=?", (rel,))
                conn.execute("DELETE FROM rule_file WHERE path=?", (rel,))
        sections = conn.execute("SELECT COUNT(*) FROM rule_section").fetchone()[0]
        if conn.execute("SELECT COUNT(*) FROM fts.rule_fts").fetchone()[0] != sections:  # e.g. a crash between files
            rebuild_fts(conn)
        return {"files": len(kept), "sections": sections, "embedded": embedded, "removed": len(gone)}
    finally:
        conn.close()


def pick(sims, floor, margin) -> list:
    """Indexes by score: at most TOP_K, all at or above the floor; past the first MIN_HITS only those within
    margin of the best."""
    out = []
    for i in np.argsort(-np.asarray(sims))[:TOP_K]:
        if sims[i] < floor or (len(out) >= MIN_HITS and sims[i] < sims[out[0]] - margin):
            break
        out.append(int(i))
    return out


def search(cfg, task: str, emb=None, kinds=("rule",)) -> list[dict]:
    """Sections of the given kinds: FTS BM25 top CANDIDATES and vector top CANDIDATES fused with RRF. Only sections
    with cosine >= floor are eligible, one (the best fused) per file. Ordered by fused score, up to TOP_K: always the
    top MIN_HITS, past those only files whose cosine is within margin of the best eligible cosine."""
    bad = set(kinds) - set(KINDS)
    if bad:
        raise ValueError(f"unknown kinds {sorted(bad)}; use some of: {', '.join(KINDS)}")
    emb = emb or cached(cfg)
    floor = float(cfg.get("rules_min_sim", MIN_SIM))
    marks = ",".join("?" * len(kinds))
    conn = connect(cfg["data_dir"])
    try:
        rows = conn.execute("SELECT path, kind, heading, line_start, line_end, text, vec FROM rule_section "
                            f"WHERE kind IN ({marks}) ORDER BY path, line_start", list(kinds)).fetchall()
        match = fts_query(task)
        found = conn.execute(f"SELECT label, line FROM fts.rule_fts WHERE rule_fts MATCH ? AND kind IN ({marks}) "
                             "ORDER BY bm25(rule_fts), label, line LIMIT ?",
                             [match, *kinds, CANDIDATES]).fetchall() if match and rows else []
    finally:
        conn.close()
    if not rows or not task.strip():
        return []
    q = np.asarray(emb.embed_query(task), dtype=np.float32)
    m = np.stack([np.frombuffer(r[6], dtype=np.float32) for r in rows])
    if m.shape[1] != q.shape[0]:
        raise EmbedError(f"playbook vectors have dim {m.shape[1]}, the query has {q.shape[0]}. Fix: delete the rule_file "
                         f"table in {brain_path(cfg['data_dir'])} and re-run")
    sims = m @ (q / (np.linalg.norm(q) or 1))
    at = {(r[0], r[3]): i for i, r in enumerate(rows)}
    rank_fts = {at[k]: n + 1 for n, k in enumerate(found) if k in at}
    rank_vec = {int(i): n + 1 for n, i in enumerate(np.argsort(-sims, kind="stable")[:CANDIDATES])}
    w_fts, w_vec = float(cfg.get("rules_w_fts", 1.0)), float(cfg.get("rules_w_vec", 1.0))
    best = {}  # path -> (sort key, row index, fused)
    for i in set(rank_fts) | set(rank_vec):
        if sims[i] < floor:  # the cosine gate: FTS reorders, it never lets sub-floor text in
            continue
        fused = rrf(rank_fts.get(i), rank_vec.get(i), w_fts, w_vec)
        key = (-fused, rows[i][0], rows[i][3])
        if rows[i][0] not in best or key < best[rows[i][0]][0]:
            best[rows[i][0]] = (key, i, fused)
    order = sorted(best.values())
    top_cos = max((sims[i] for _, i, _ in order), default=0.0)
    margin = float(cfg.get("rules_margin", MARGIN))
    hits = []
    for _, i, fused in order:
        if len(hits) == TOP_K:
            break
        if len(hits) >= MIN_HITS and sims[i] < top_cos - margin:
            continue
        rel, kind, head, a, b, text, _ = rows[i]
        hits.append({"path": rel, "name": Path(rel).name, "kind": kind, "heading": head, "line_start": a,
                     "line_end": b, "text": text, "score": float(sims[i]), "fused": fused})
    return hits


def format_hits(hits, cfg) -> str:
    """Plain text answer for the MCP tool, capped at MAX_OUT chars."""
    if not hits:
        return f"No playbook rule clears the similarity floor ({float(cfg.get('rules_min_sim', MIN_SIM)):.2f}) for this task."
    root = playbook_root(cfg)
    folders = {prefix: folder for prefix, folder, _, _ in extra_sources(cfg)}
    parts = []
    for h in hits:
        text = h["text"] if len(h["text"]) <= EXCERPT else h["text"][:EXCERPT].rstrip() + " [...]"
        prefix = next((p for p in folders if h["path"].startswith(p)), None)
        where = folders[prefix] / h["path"][len(prefix):] if prefix else root / h["path"]
        if h["kind"] == "vault":
            sid = "/".join(Path(h["path"]).with_suffix("").parts[-2:])
            text += f'\nvault id {sid} | python "{root / "vault" / "vault.py"}" export {sid} <folder>'
        parts.append(f"{where}:{h['line_start']}-{h['line_end']} | {h['heading']} | "
                     f"score {h['score']:.2f} | fused {h['fused']:.4f}\n{text}")
    return "\n\n".join(parts)[:MAX_OUT]
