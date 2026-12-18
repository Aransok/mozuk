# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-user model advisor (specs/model-routing.md, "Build notes: advisor A1 to A7").

Per session: task type (keyword rules over the first requests), main model (from the archive's assistant lines) and
outcome (session score, praise, frustration, redo and revert). A scoreboard task type x model, a suggestion for a
task with its evidence, and a backtest gate. Local only: no model call, no network. It never switches a model or
writes a setting; output is counts and model names only, never chat text.
"""
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from mozuk.forge.parse import _read, brain_path

TASK_TYPES = ("ui", "bugfix", "infra", "script", "docs", "research", "brainstorm")  # also the tie order
OTHER = "other"
FIRST_REQUESTS = 3
DEFAULT_MIN_SESSIONS = 5
WENT_WELL = 0.6
GATE = 0.70
MIN_TYPES = 3  # a share over one or two task types is not evidence (Doan's first backtest: 1 type, 1.00)
BACKTEST_TRAIN = 2 / 3
BACKTEST_MIN_TEST = 2
MODES = ("off", "suggest")
FAMILIES = ("opus", "sonnet", "haiku", "fable")
PRIORS_FILE = Path(__file__).parent / "model_priors.json"
REDO_PHRASES = {"redo", "try again", "опитай пак", "пробвай пак", "opitai pak", "probvai pak"}
STEP, CAP = 0.1, 0.2

# A1 keyword rules: English, Bulgarian (Cyrillic), Latin-script Bulgarian.
_RULES = {
    "ui": r"\b(ui|ux|design|layout|css|styl(?:e|es|ing)|landing page|hero|buttons?|colou?rs?|fonts?|tailwind|frontend"
          r"|navbar|responsive|animations?|visual|look and feel)\b"
          r"|дизайн|стил|цв[яе]т|бутон|шрифт|визия|изглед"
          r"|\b(dizajn\w*|dizain\w*|dizayn\w*|stil\w*|cvqt\w*|cviat\w*|cvet\w*|buton\w*|shrift\w*|vizi[ajq]\w*)\b",
    "bugfix": r"\b(bugs?|fix(?:es|ed)?|broken|errors?|crash(?:es|ed)?|fail(?:s|ing)|traceback|exception"
              r"|doesn'?t work|not working)\b"
              r"|бъг|грешк|оправи|поправи|счупен|не работи|гърми"
              r"|\b(oprav\w*|popravi|greshk\w*|grushk\w*|ne raboti|grumi|garmi|schupen)\b",
    "infra": r"\b(docker|deploy\w*|servers?|vps|caddy|nginx|ci|github actions|kubernetes|k8s|dns|ssl|hosting|vpn"
             r"|compose)\b"
             r"|сървър|деплой|хостинг"
             r"|\b(sarvar\w*|survur\w*|deploi\w*)\b",
    "script": r"\b(scripts?|automat\w+|cron|bash|powershell|cli tool|batch|scrap(?:e|er|ing))\b"
              r"|скрипт|автоматиз"
              r"|\b(skript\w*|avtomatiz\w*)\b",
    "docs": r"\b(readme|docs|documentation|document|write[- ]?up|changelog|specs?|guide|tutorial|blog post"
            r"|linkedin post)\b"
            r"|документаци|ридми|описание|статия|пост\b"
            r"|\b(dokumentaci\w*|opisanie|statia|statiq|post)\b",
    "research": r"\b(research|compare|which is better|look up|find out|investigate|benchmark|evaluate|pros and cons)\b"
                r"|проучи|сравни|кое е по-добре|потърси|разучи"
                r"|\b(prouchi|sravni|potarsi|potursi|razuchi)\b",
    "brainstorm": r"\b(ideas?|brainstorm\w*|what if|concepts?|names? for)\b"
                  r"|идея|идеи|хрумв|мозъчна атака|какво мислиш"
                  r"|\b(ideq|ideya|ideia|idei|kakvo mislish)\b",
}
_RX = {t: re.compile(p, re.I) for t, p in _RULES.items()}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_model(
    archive_path TEXT PRIMARY KEY, sha256 TEXT, model TEXT, n_messages INTEGER);
"""


class AdvisorError(ValueError):
    """A setting or priors file that cannot be used."""


# ---------------------------------------------------------------- settings

def settings(cfg):
    m = cfg.get("models", {})
    mode = str(m.get("advisor", "off")).strip().lower()
    if mode not in MODES:
        raise AdvisorError(f"[models] advisor = {m.get('advisor')!r} is not a choice; use off or suggest")
    try:
        n = int(m.get("advisor_min_sessions", DEFAULT_MIN_SESSIONS))
    except (TypeError, ValueError):
        raise AdvisorError("[models] advisor_min_sessions must be a whole number") from None
    if n < 1:
        raise AdvisorError("[models] advisor_min_sessions must be 1 or more")
    return {"mode": mode, "min_sessions": n, "priors_file": m.get("priors_file")}


def load_priors(path=None):
    """{task type: {"ranking": [model, ...], "source": str, "date": str}}. The shipped file has no entries."""
    p = Path(path).expanduser() if path else PRIORS_FILE
    try:
        data = json.loads(p.read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise AdvisorError(f"priors file {p.name} cannot be read: {type(e).__name__}") from None
    out = {}
    for task, v in (data.get("priors") or {}).items():
        ok = (isinstance(v, dict) and isinstance(v.get("ranking"), list) and v["ranking"]
              and all(isinstance(x, str) and x for x in v["ranking"]) and v.get("source") and v.get("date"))
        if not ok:
            raise AdvisorError(f"priors file {p.name}: entry {task!r} needs ranking, source and date")
        out[task] = {"ranking": [family(x) for x in v["ranking"]], "source": str(v["source"]), "date": str(v["date"])}
    return out


# ---------------------------------------------------------------- A1, A2

def classify(texts):
    """Task type for a session's first requests (or one task description)."""
    hits = Counter()
    for t in texts[:FIRST_REQUESTS] if isinstance(texts, (list, tuple)) else [texts]:
        for task, rx in _RX.items():
            hits[task] += len(rx.findall(t or ""))
    best = max(hits.values(), default=0)
    if not best:
        return OTHER
    return next(t for t in TASK_TYPES if hits[t] == best)


def family(model):
    m = (model or "").strip().lower()
    return next((f for f in FAMILIES if f in m), m or "unknown")


def label(model):
    return model.capitalize() if model in FAMILIES else model


def main_model(lines):
    """(model family, messages) from archive lines: main-thread assistant lines only."""
    c = Counter()
    for ln in lines:
        if '"assistant"' not in ln:
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("type") != "assistant" or obj.get("isSidechain"):
            continue
        msg = obj.get("message")
        name = msg.get("model") if isinstance(msg, dict) else None
        if isinstance(name, str) and name and name != "<synthetic>":
            c[family(name)] += 1
    if not c:
        return "unknown", 0
    top = max(c.values())
    return min(m for m, k in c.items() if k == top), sum(c.values())


def _models(conn, data_dir):
    """{archive_path: model}, read from the archive only for new or changed files."""
    conn.executescript(_SCHEMA)
    have = {r[0]: r[1] for r in conn.execute("SELECT archive_path, sha256 FROM session_model")}
    want = {r[0]: r[1] for r in conn.execute(
        "SELECT s.archive_path, f.sha256 FROM session s JOIN file_state f ON f.archive_path = s.archive_path")}
    arch = Path(data_dir) / "archive"
    with conn:
        for apath, sha in want.items():
            if have.get(apath) == sha:
                continue
            try:
                model, n = main_model(_read(arch / apath))
            except Exception:  # an unreadable file is "unknown", never a crash
                model, n = "unknown", 0
            conn.execute("INSERT OR REPLACE INTO session_model VALUES(?,?,?,?)", (apath, sha, model, n))
        for apath in set(have) - set(want):
            conn.execute("DELETE FROM session_model WHERE archive_path=?", (apath,))
    return {r[0]: r[1] for r in conn.execute("SELECT archive_path, model FROM session_model")}


# ---------------------------------------------------------------- A3

def outcome(score, praise, frustration, redo, revert):
    v = (0.5 if score is None else score) + min(CAP, STEP * praise) - min(CAP, STEP * frustration) \
        - min(CAP, STEP * redo) - (STEP if revert else 0.0)
    return round(min(1.0, max(0.0, v)), 6)


def _q(conn, sql):
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.Error:
        return []


def sessions(data_dir):
    """[{session, started, task, model, outcome}] for every non-automation session in the brain."""
    from mozuk.forge.guide import classify as moments_of
    path = brain_path(data_dir)
    if not path.is_file():
        return []
    conn = sqlite3.connect(path, timeout=30)
    try:
        models = _models(conn, data_dir)
        base = _q(conn, "SELECT archive_path, session_id, started FROM session WHERE automation = 0")
        reqs = defaultdict(list)
        for apath, text in _q(conn, "SELECT archive_path, text FROM request ORDER BY archive_path, line"):
            reqs[apath].append(text or "")
        praise = Counter()
        for apath, text in _q(conn, "SELECT archive_path, text FROM request UNION ALL "
                                    "SELECT archive_path, text FROM ack_line"):
            praise[apath] += any(k == "delight" for k, _ in moments_of(text or ""))
        frus = Counter(r[0] for r in _q(conn, "SELECT archive_path FROM correction_score WHERE score >= 7"))
        redo = Counter(r[0] for r in _q(conn, "SELECT archive_path, phrase FROM correction")
                       if (r[1] or "").lstrip("^") in REDO_PHRASES)
        revert = {r[0] for r in _q(conn, "SELECT archive_path FROM outcome_signal WHERE kind = 'rollback'")}
        scores = dict(_q(conn, "SELECT session_id, score FROM session_score"))
    finally:
        conn.close()
    out = []
    for apath, sid, started in base:
        out.append({"session": sid, "started": started or "", "task": classify(reqs[apath]),
                    "model": models.get(apath, "unknown"),
                    "outcome": outcome(scores.get(sid), praise[apath], frus[apath], redo[apath], apath in revert)})
    return sorted(out, key=lambda s: (s["started"], s["session"]))


# ---------------------------------------------------------------- A4, A5

def scoreboard(rows):
    """{task: {model: {"n", "good", "mean"}}}"""
    acc = defaultdict(lambda: defaultdict(list))
    for r in rows:
        acc[r["task"]][r["model"]].append(r["outcome"])
    return {t: {m: {"n": len(v), "good": sum(x >= WENT_WELL for x in v), "mean": round(sum(v) / len(v), 3)}
                for m, v in ms.items()} for t, ms in acc.items()}


def best(cells, min_n):
    """The model with the highest mean among those with at least min_n sessions, or None."""
    ok = [(c["mean"], c["n"], m) for m, c in cells.items() if c["n"] >= min_n and m != "unknown"]
    if not ok:
        return None
    top = max(ok, key=lambda x: (x[0], x[1]))
    return min(m for mean, n, m in ok if (mean, n) == top[:2])


def advise(board, task, min_n, priors):
    """{"task", "model", "basis": "sessions" | "prior" | None, "evidence"}"""
    cells = board.get(task, {})
    m = best(cells, min_n)
    if m:
        c = cells[m]
        return {"task": task, "model": m, "basis": "sessions",
                "evidence": f"{label(m)}: {c['good']} of {c['n']} {task} sessions went well (your sessions)"}
    p = priors.get(task)
    if p:
        return {"task": task, "model": p["ranking"][0], "basis": "prior",
                "evidence": f"{label(p['ranking'][0])}: public data, {p['date']} (source: {p['source']})"}
    n = sum(c["n"] for c in cells.values())
    return {"task": task, "model": None, "basis": None,
            "evidence": f"not enough data ({n} sessions, need {min_n} for one model); no public prior for this task type"}


def render(board, min_n):
    lines = [f"scoreboard (task type x model; numbers shown from {min_n} sessions)"]
    if not board:
        return lines + ["  no sessions in the Forge brain yet"]
    for task in [*TASK_TYPES, OTHER]:
        if task not in board:
            continue
        lines.append(f"  {task}")
        for m, c in sorted(board[task].items(), key=lambda kv: (-kv[1]["n"], kv[0])):
            if c["n"] < min_n:
                lines.append(f"    {label(m):<10} sessions {c['n']:>3}  not enough data")
            else:
                lines.append(f"    {label(m):<10} sessions {c['n']:>3}  went well {c['good']:>3}  mean {c['mean']:.2f}")
    return lines


def run_advise(cfg, task=None, out=print):
    try:
        s = settings(cfg)
        priors = load_priors(s["priors_file"])
    except AdvisorError as e:
        out(f"mozuk models advise: {e}")
        return 2
    board = scoreboard(sessions(cfg["data_dir"]))
    for ln in render(board, s["min_sessions"]):
        out(ln)
    if not priors:
        out("priors: none shipped (no public prior for any task type)")
    if s["mode"] == "off":
        out("advisor is off ([models] advisor = off): no suggestion. Set advisor = \"suggest\" to see one.")
        return 0
    if task is not None:
        a = advise(board, classify(task), s["min_sessions"], priors)
        out(f"task type: {a['task']}")
        out(f"suggested: {label(a['model']) if a['model'] else 'none'}")
        out(f"evidence: {a['evidence']}")
        out("nothing was switched; pick the model yourself")
    return 0


# ---------------------------------------------------------------- A6

def backtest(rows, min_n):
    """Older two thirds advise, newer third judges. Numbers only."""
    rows = sorted(rows, key=lambda s: (s["started"], s["session"]))
    cut = int(len(rows) * BACKTEST_TRAIN)
    train, test = scoreboard(rows[:cut]), scoreboard(rows[cut:])
    eligible = match = 0
    for task in train:
        a = advise(train, task, min_n, {})
        cells = test.get(task, {})
        judged = [m for m, c in cells.items() if c["n"] >= BACKTEST_MIN_TEST and m != "unknown"]
        if a["model"] is None or a["model"] not in judged or len(judged) < 2:
            continue  # the advised model and at least one rival must both have later sessions to compare
        later = best(cells, BACKTEST_MIN_TEST)
        eligible += 1
        match += a["model"] == later
    share = round(match / eligible, 2) if eligible else 0.0
    return {"sessions": len(rows), "train": cut, "test": len(rows) - cut, "task_types": eligible, "matches": match,
            "share": share, "gate": GATE, "min_types": MIN_TYPES,
            "passed": eligible >= MIN_TYPES and share >= GATE}


def run_backtest(cfg, out=print):
    try:
        s = settings(cfg)
    except AdvisorError as e:
        out(f"mozuk models backtest: {e}")
        return 2
    r = backtest(sessions(cfg["data_dir"]), s["min_sessions"])
    out(f"sessions {r['sessions']} (advise from {r['train']}, judge on {r['test']})")
    out(f"task types with enough data: {r['task_types']}")
    out(f"advised model = best later model: {r['matches']}")
    if r["task_types"] < r["min_types"]:
        out(f"share: {r['share']:.2f} over {r['task_types']} task type(s)  gate {r['gate']:.2f}: not enough data "
            f"(needs {r['min_types']} task types with sessions to compare); advisor stays off")
    else:
        out(f"share: {r['share']:.2f}  gate {r['gate']:.2f}: {'pass' if r['passed'] else 'fail'}")
    return 0
