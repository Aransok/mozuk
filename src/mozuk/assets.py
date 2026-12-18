# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mozuk Asset Vault (spec: specs/asset-vault.md). Off by default: `[assets] enabled = true`.

Saves generated assets as the script that made them, plus params, a compressed GLB and a thumbnail, in versions:
data_dir/assets/<id>/v<n>/. An asset is a part (wheel, door) or an assembly (bus) that lists its parts by id,
version, transform and count. Claude searches the vault before building (MCP tool mozuk_assets), so a new build is
often a re-run with new parameters or a new assembly of existing parts.

Nothing here runs a build script: `rebuild` writes the new assembly version and prints the command to run.
"""
import datetime
import hashlib
import json
import re
import shutil
import sqlite3
import struct
import subprocess
from pathlib import Path

KINDS = ("blender", "threejs", "ui", "n8n", "other")
ROLES = ("part", "assembly")
MAX_OUT = 3800  # under context-mode's 4,096 B
PART_WORDS = {"wheel", "tire", "tyre", "door", "seat", "window", "frame", "bolt", "light", "headlight", "handle",
              "panel", "mirror", "bumper", "roof", "leg", "button", "icon", "pipe", "axle", "rim", "glass"}
WHOLE_WORDS = {"bus", "car", "truck", "van", "vehicle", "house", "shop", "kiosk", "building", "scene", "room",
               "page", "screen", "level", "map", "character", "robot"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS asset(id TEXT PRIMARY KEY, title TEXT, tags TEXT, kind TEXT, role TEXT, project TEXT,
    latest INTEGER, created TEXT);
CREATE TABLE IF NOT EXISTS version(id TEXT, v INTEGER, created TEXT, meta TEXT, PRIMARY KEY(id, v));
CREATE VIRTUAL TABLE IF NOT EXISTS asset_fts USING fts5(id UNINDEXED, title, tags, description, script_head);
CREATE TABLE IF NOT EXISTS asset_vec(id TEXT PRIMARY KEY, v INTEGER, model TEXT, vec BLOB);
"""
MIN_SIM = 0.50  # meaning-search floor (bge-m3 cosine, same as forge/playbook.py); override with [assets] min_sim
TOP = 50  # candidates taken from each side before fusion
EMBED_TIMEOUT = 30  # seconds; a dead Ollama fails at once (no retries), a cold model gets time to load


class Refused(Exception):
    pass


def config(cfg):
    a = cfg.get("assets", {})
    return {"enabled": bool(a.get("enabled", False)), "compress": bool(a.get("compress", True)),
            "backup_glb": bool(a.get("backup_glb", False)), "min_sim": float(a.get("min_sim", MIN_SIM))}


def root(cfg):
    return Path(cfg["data_dir"]) / "assets"


def _db(cfg):
    r = root(cfg)
    r.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(r / "index.sqlite")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def new_id(title):
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "asset"
    return f"{s}-{hashlib.sha256((title + _now()).encode()).hexdigest()[:6]}"


# ---------------------------------------------------------------- GLB facts (no dependency: read the JSON chunk)

def glb_facts(path):
    """{"triangles", "size": [x, y, z] or None} from a .glb; {} when it is not one."""
    try:
        data = Path(path).read_bytes()
        magic, _ver, _total = struct.unpack_from("<4sII", data, 0)
        if magic != b"glTF":
            return {}
        clen, ctype = struct.unpack_from("<I4s", data, 12)
        if ctype != b"JSON":
            return {}
        g = json.loads(data[20:20 + clen])
    except (OSError, struct.error, ValueError):
        return {}
    acc = g.get("accessors", [])
    tris, lo, hi = 0, [float("inf")] * 3, [float("-inf")] * 3
    for mesh in g.get("meshes", []):
        for p in mesh.get("primitives", []):
            if p.get("mode", 4) != 4:
                continue
            ix = p.get("indices")
            pos = p.get("attributes", {}).get("POSITION")
            if ix is not None and ix < len(acc):
                tris += acc[ix].get("count", 0) // 3
            elif pos is not None and pos < len(acc):
                tris += acc[pos].get("count", 0) // 3
            if pos is not None and pos < len(acc) and "min" in acc[pos] and "max" in acc[pos]:
                lo = [min(a, b) for a, b in zip(lo, acc[pos]["min"])]
                hi = [max(a, b) for a, b in zip(hi, acc[pos]["max"])]
    size = [round(h - lw, 4) for lw, h in zip(lo, hi)] if lo[0] != float("inf") else None
    return {"triangles": tris, "size": size}


def compress(src, dst, runner=subprocess.run):
    """gltf-transform optimize (meshopt + webp textures, NO simplification: its default removes triangles, found on
    Doan's real GLB on 16 Dec) through npx. Returns a note; on any failure the caller keeps
    the original."""
    npx = shutil.which("npx")
    if not npx:
        return "not compressed: npx not found (install Node.js to shrink GLBs)"
    try:
        r = runner([npx, "--yes", "@gltf-transform/cli", "optimize", str(src), str(dst), "--simplify", "false", "--compress", "meshopt",
                    "--texture-compress", "webp"], capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"not compressed: {type(e).__name__}"
    if r.returncode or not Path(dst).is_file() or Path(dst).stat().st_size == 0:
        return "not compressed: gltf-transform failed"
    return ""


# ---------------------------------------------------------------- add / versions

def _scrubbed(text):
    from mozuk.scrub import scrub_text
    out, counts = scrub_text(text)
    return out, sum(counts.values())


def add(cfg, script, title="", tags=(), kind="blender", role="part", params=None, glb=None, thumb=None, project="",
        description="", from_id=None, parts=None, snaps=None, out=print, runner=subprocess.run, emb=None):
    """Store one version. Returns (id, version). Its meaning vector is stored too when the embedder is up."""
    if not config(cfg)["enabled"]:
        raise Refused("the asset vault is off: set enabled = true under [assets] in the Mozuk config")
    if kind not in KINDS or role not in ROLES:
        raise Refused(f"kind is one of {', '.join(KINDS)}; role is part or assembly")
    script = Path(script)
    if not script.is_file():
        raise Refused(f"no script at {script}")
    conn = _db(cfg)
    try:
        if from_id:
            row = conn.execute("SELECT * FROM asset WHERE id=?", (from_id,)).fetchone()
            if not row:
                raise Refused(f"no asset {from_id}")
            aid, v = from_id, row["latest"] + 1
            title, kind, role = title or row["title"], row["kind"], row["role"]
            tags = tags or row["tags"].split(",")
            project = project or row["project"]
        else:
            if not title:
                raise Refused("a title is required for a new asset")
            aid, v = new_id(title), 1
        part_rows = []
        for p in parts or []:
            pr = conn.execute("SELECT latest, role FROM asset WHERE id=?", (p["id"],)).fetchone()
            if not pr:
                raise Refused(f"assembly part {p['id']} is not in the vault")
            part_rows.append({"id": p["id"], "version": int(p.get("version") or pr["latest"]),
                              "transform": p.get("transform", {}), "count": int(p.get("count", 1))})
        if role == "assembly" and not part_rows:
            raise Refused("an assembly lists its parts (--parts parts.json)")
        d = root(cfg) / aid / f"v{v}"
        d.mkdir(parents=True, exist_ok=False)
        text, n = _scrubbed(script.read_text(encoding="utf-8", errors="replace"))
        if n:
            out(f"scrubbed {n} secret(s) from the script before storing it")
        (d / script.name).write_text(text, encoding="utf-8")
        meta = {"id": aid, "version": v, "title": _scrubbed(title)[0], "tags": [_scrubbed(t)[0] for t in tags if t],
                "kind": kind, "role": role, "project": project, "description": _scrubbed(description)[0],
                "script": script.name, "created": _now(), "from": from_id and f"{from_id}@v{v - 1}",
                "parts": part_rows, "snaps": snaps or {}, "glb": None, "thumb": None}
        if params:
            ptext, n = _scrubbed(Path(params).read_text(encoding="utf-8"))
            json.loads(ptext)
            (d / "params.json").write_text(ptext, encoding="utf-8")
            meta["params"] = "params.json"
        if glb:
            before = Path(glb).stat().st_size
            target = d / "model.glb"
            note = compress(glb, target, runner) if config(cfg)["compress"] else "not compressed: [assets] compress off"
            if not note and glb_facts(target).get("triangles") != glb_facts(glb).get("triangles"):
                note = "not compressed: the compressed file lost triangles, the original is kept"  # never a broken model
            if not note and target.stat().st_size >= before:
                note = "not compressed: no size gain"
            if note:
                shutil.copyfile(glb, target)
                out(note)
            facts = glb_facts(glb)  # the original: a compressed file stores quantized positions (wrong sizes)
            meta.update(glb="model.glb", glb_bytes_before=before, glb_bytes=target.stat().st_size,
                        triangles=facts.get("triangles"), size=facts.get("size"), compressed=not note)
        if thumb:
            shutil.copyfile(thumb, d / ("thumb" + Path(thumb).suffix.lower()))
            meta["thumb"] = "thumb" + Path(thumb).suffix.lower()
        (d / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
        with conn:
            if from_id:
                conn.execute("UPDATE asset SET latest=?, title=?, tags=? WHERE id=?",
                             (v, meta["title"], ",".join(meta["tags"]), aid))
                conn.execute("DELETE FROM asset_fts WHERE id=?", (aid,))
            else:
                conn.execute("INSERT INTO asset VALUES(?,?,?,?,?,?,?,?)", (aid, meta["title"], ",".join(meta["tags"]),
                             kind, role, project, v, meta["created"]))
            conn.execute("INSERT INTO version VALUES(?,?,?,?)", (aid, v, meta["created"], json.dumps(meta)))
            conn.execute("INSERT INTO asset_fts VALUES(?,?,?,?,?)", (aid, meta["title"], " ".join(meta["tags"]),
                         meta["description"], "\n".join(text.splitlines()[:15])))
        _with_embedder(cfg, emb, lambda e: _backfill(conn, e))
        return aid, v
    finally:
        conn.close()


def meta(cfg, aid, v=None):
    conn = _db(cfg)
    try:
        row = conn.execute("SELECT meta FROM version WHERE id=? AND v=COALESCE(?, (SELECT latest FROM asset WHERE id=?))",
                           (aid, v, aid)).fetchone()
    finally:
        conn.close()
    if not row:
        raise Refused(f"no asset {aid}" + (f" version {v}" if v else ""))
    return json.loads(row["meta"])


# ---------------------------------------------------------------- find

def _fts_query(q):
    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) >= 2]
    return " OR ".join(f'"{w}"*' for w in words[:12])


# ---------------------------------------------------------------- meaning vectors (one per asset, latest version)

def _emb_text(m):
    return " ".join([m.get("title", ""), " ".join(m.get("tags", [])), m.get("description", "")]).strip()


def _model(e):
    return getattr(e, "name", type(e).__name__)


def _with_embedder(cfg, emb, use):
    """use(embedder) with the given or configured embedder; None when the vault is off (no model is ever called
    then) or the embedder fails. The configured one gets no retries, so a dead Ollama costs no wait."""
    if not config(cfg)["enabled"]:
        return None
    own = None
    try:
        if emb is None:
            from mozuk.forge.embed import cached
            emb = own = cached(cfg)
            inner = getattr(own, "inner", None)
            if hasattr(inner, "retries"):
                inner.retries = 0
                inner.timeout = float(cfg.get("assets", {}).get("embed_timeout", EMBED_TIMEOUT))
        return use(emb)
    except (OSError, ConnectionError, RuntimeError, ValueError, sqlite3.Error):  # EmbedError is a RuntimeError
        return None
    finally:
        if own is not None and hasattr(own, "cache"):
            own.cache.close()


def _backfill(conn, e):
    """Embed every asset whose vector is missing, from another model, or from an older version."""
    import numpy as np
    model = _model(e)
    rows = conn.execute("SELECT a.id, a.latest, ver.meta FROM asset a JOIN version ver ON ver.id = a.id AND "
                        "ver.v = a.latest LEFT JOIN asset_vec x ON x.id = a.id WHERE x.id IS NULL OR x.v != a.latest "
                        "OR x.model != ?", (model,)).fetchall()
    if not rows:
        return 0
    vecs = np.asarray(e.embed_docs([_emb_text(json.loads(r["meta"])) for r in rows]), dtype=np.float32)
    with conn:
        conn.executemany("INSERT OR REPLACE INTO asset_vec VALUES(?,?,?,?)",
                         [(r["id"], r["latest"], model, vec.tobytes()) for r, vec in zip(rows, vecs)])
    return len(rows)


def _vector_ids(conn, e, query, floor):
    """[(id, role)] nearest first, cosine at or above the floor."""
    import numpy as np
    _backfill(conn, e)
    qv = np.asarray(e.embed_query(query), dtype=np.float32)
    qv = qv / (np.linalg.norm(qv) + 1e-12)
    rows = conn.execute("SELECT x.id, x.vec, a.role FROM asset_vec x JOIN asset a ON a.id = x.id WHERE x.model = ?",
                        (_model(e),)).fetchall()
    rows = [r for r in rows if len(r["vec"]) == qv.nbytes]
    if not rows:
        return []
    m = np.frombuffer(b"".join(r["vec"] for r in rows), dtype=np.float32).reshape(len(rows), -1)
    sims = (m @ qv) / (np.linalg.norm(m, axis=1) + 1e-12)
    order = sorted((i for i in range(len(rows)) if sims[i] >= floor), key=lambda i: (-sims[i], rows[i]["id"]))
    return [(rows[i]["id"], rows[i]["role"]) for i in order[:TOP]]


# ---------------------------------------------------------------- find

def _fts_query(q):
    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) >= 2]
    return " OR ".join(f'"{w}"*' for w in words[:12])


def find(cfg, query, k=8, emb=None):
    """[meta of the latest version] best first: keyword (BM25) and meaning (vector) ranks fused with RRF; keyword
    only when the embedder is down or the vault is off. Parts first when the query names a part, assemblies when it
    names a whole thing (V12)."""
    fq = _fts_query(query)
    if not fq:
        return []
    words = set(re.findall(r"\w+", query.lower()))
    want = "part" if words & PART_WORDS and not words & WHOLE_WORDS else "assembly" if words & WHOLE_WORDS else None
    conn = _db(cfg)
    try:
        rows = conn.execute("SELECT f.id, bm25(asset_fts, 0, 5.0, 3.0, 1.0, 0.5) AS s, a.role FROM asset_fts f "
                            "JOIN asset a ON a.id = f.id WHERE asset_fts MATCH ? ORDER BY s LIMIT ?",
                            (fq, TOP)).fetchall()
        vec = _with_embedder(cfg, emb, lambda e: _vector_ids(conn, e, query, config(cfg)["min_sim"]))
    finally:
        conn.close()
    if not vec:  # keyword only, exactly as before meaning search
        rows = sorted(rows, key=lambda r: (want is not None and r["role"] != want, r["s"]))
        return [meta(cfg, r["id"]) for r in rows[:k]]
    from mozuk.forge.playbook import rrf
    kw_rank = {r["id"]: i for i, r in enumerate(rows, 1)}
    vec_rank = {aid: i for i, (aid, _role) in enumerate(vec, 1)}
    role = {r["id"]: r["role"] for r in rows} | dict(vec)
    score = {aid: rrf(kw_rank.get(aid), vec_rank.get(aid)) for aid in role}
    order = sorted(role, key=lambda a: (want is not None and role[a] != want, -score[a], kw_rank.get(a, TOP + 1), a))
    return [meta(cfg, a) for a in order[:k]]


def line(m):
    bits = [f"{m['id']} v{m['version']}", m["role"], m["kind"], m["title"]]
    if m.get("triangles") is not None:
        bits.append(f"{m['triangles']} tris")
    if m.get("glb_bytes"):
        bits.append(f"{m['glb_bytes'] / 1024:.0f} KB")
    if m.get("size"):
        bits.append("size " + "x".join(f"{x:g}" for x in m["size"]))
    if m.get("snaps"):
        bits.append("snaps " + ",".join(sorted(m["snaps"])[:6]))
    if m.get("parts"):
        bits.append(f"{len(m['parts'])} parts")
    return " | ".join(bits)


def format_find(cfg, query, hits):
    if not hits:
        return f"no assets match {query!r}: build it new, then save it with mozuk assets add"
    out = [f"asset vault: {len(hits)} match(es), best first. Reuse: mozuk assets get <id> <folder>"]
    for m in hits:
        nxt = line(m)
        if m.get("thumb"):
            nxt += f"\n  thumb {root(cfg) / m['id'] / ('v' + str(m['version'])) / m['thumb']}"
        if sum(len(x) + 1 for x in out) + len(nxt) > MAX_OUT:
            out.append("(more: narrow the query)")
            break
        out.append(nxt)
    return "\n".join(out)


# ---------------------------------------------------------------- get / uses / rebuild

def get(cfg, aid, folder, v=None):
    m = meta(cfg, aid, v)
    src = root(cfg) / aid / f"v{m['version']}"
    dst = Path(folder)
    dst.mkdir(parents=True, exist_ok=True)
    for p in src.iterdir():
        shutil.copyfile(p, dst / p.name)
    return m


def uses(cfg, part_id):
    """[(assembly id, version, part version used)] of every assembly version that lists the part."""
    conn = _db(cfg)
    try:
        rows = conn.execute("SELECT id, v, meta FROM version ORDER BY id, v").fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        for p in json.loads(r["meta"]).get("parts", []):
            if p["id"] == part_id:
                out.append((r["id"], r["v"], p["version"]))
    return out


def rebuild(cfg, aid, out=print):
    """A new assembly version with every part at its newest version. The GLB is left to the build: the command to
    run is printed, nothing is executed."""
    m = meta(cfg, aid)
    if m["role"] != "assembly":
        raise Refused(f"{aid} is a part; rebuild works on assemblies (see mozuk assets uses {aid})")
    newer = []
    for p in m["parts"]:
        latest = meta(cfg, p["id"])["version"]
        if latest != p["version"]:
            newer.append(f"{p['id']} v{p['version']} -> v{latest}")
            p["version"] = latest
    if not newer:
        out(f"{aid}: every part is already at its newest version")
        return None
    src = root(cfg) / aid / f"v{m['version']}"
    tmp = root(cfg) / ".rebuild"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    shutil.copyfile(src / m["script"], tmp / m["script"])
    try:
        _aid, v = add(cfg, tmp / m["script"], from_id=aid, parts=m["parts"], snaps=m.get("snaps"),
                      params=(src / "params.json") if (src / "params.json").is_file() else None, out=out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    d = root(cfg) / aid / f"v{v}"
    out(f"{aid} v{v}: " + "; ".join(newer))
    out(f"build it: blender -b -P \"{d / m['script']}\"  (then: mozuk assets add <script> --from {aid} --glb <out.glb>)")
    return v


# ---------------------------------------------------------------- CLI

def cli(cfg, args, out=print):
    c = args.assets_cmd
    try:
        if not config(cfg)["enabled"]:
            out("the asset vault is off: set enabled = true under [assets] in the Mozuk config")
            return 2
        if c == "add":
            parts = json.loads(Path(args.parts).read_text(encoding="utf-8")) if args.parts else None
            snaps = json.loads(Path(args.snaps).read_text(encoding="utf-8")) if args.snaps else None
            aid, v = add(cfg, args.script, args.title or "", [t.strip() for t in (args.tags or "").split(",")],
                         args.kind, args.role, args.params, args.glb, args.thumb, args.project or "",
                         args.description or "", args.from_id, parts, snaps, out=out)
            out(line(meta(cfg, aid, v)))
        elif c == "find":
            out(format_find(cfg, " ".join(args.query), find(cfg, " ".join(args.query))))
        elif c == "get":
            m = get(cfg, args.id, args.folder, args.version)
            out(f"copied {m['id']} v{m['version']} into {args.folder}")
        elif c == "uses":
            rows = uses(cfg, args.id)
            out("\n".join(f"{a} v{v} uses {args.id} v{pv}" for a, v, pv in rows) or f"no assembly uses {args.id}")
        elif c == "rebuild":
            rebuild(cfg, args.id, out=out)
    except (Refused, OSError, ValueError) as e:
        out(f"mozuk assets {c}: {e}")
        return 1
    return 0


def add_parser(sub):
    ap = sub.add_parser("assets", help="asset vault ([assets] enabled): save, find and rebuild generated assets")
    s = ap.add_subparsers(dest="assets_cmd", required=True)
    a = s.add_parser("add", help="store a version: the script, params, GLB (compressed) and thumbnail")
    a.add_argument("script")
    a.add_argument("--title")
    a.add_argument("--tags")
    a.add_argument("--kind", default="blender", choices=KINDS)
    a.add_argument("--role", default="part", choices=ROLES)
    a.add_argument("--params")
    a.add_argument("--glb")
    a.add_argument("--thumb")
    a.add_argument("--project")
    a.add_argument("--description")
    a.add_argument("--from", dest="from_id", help="save as the next version of this asset id")
    a.add_argument("--parts", help="assembly: JSON list of {id, version, transform, count}")
    a.add_argument("--snaps", help="part: JSON object of snap points {name: [x, y, z]}")
    f = s.add_parser("find", help="search the vault, parts first for part words")
    f.add_argument("query", nargs="+")
    g = s.add_parser("get", help="copy a version out to rebuild or tweak it")
    g.add_argument("id")
    g.add_argument("folder")
    g.add_argument("--version", type=int)
    s.add_parser("uses", help="assemblies that use a part").add_argument("id")
    s.add_parser("rebuild", help="new assembly version with the newest parts; prints the build command").add_argument("id")
