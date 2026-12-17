# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge judge checks (F7, F8): Haiku says yes or no on sampled parser decisions; precision and recall are recorded.

Same 20 sessions as the labels. Messages are scrubbed, code-stripped and length-capped before they leave, and
only counts and rates are printed or written (no message text anywhere). Results are provisional (source auto).
Recall follows F7: of the messages the parser did NOT keep (F7) or flag (F8), the share Haiku also says no to.
"""
import json
import random
import sqlite3

from mozuk.forge.label import _brain, _plain, claude_runner, eval_path, sample_sessions
from mozuk.forge.parse import _blocks, _read

PER_GROUP = 20
CAP = 300
F7_PROMPT = ("Below is one message from a chat between a user and a coding assistant (scrubbed). Is it a real "
             "request typed by the human that starts or redirects a task? Approvals like 'ok', tool output, hook "
             "or system text, command wrappers and automated notices are NOT real requests. "
             "Answer with only yes or no.\n\nMessage: ")
F8_PROMPT = ("Below is one message a user sent to a coding assistant (scrubbed). Does it reject or fix what the "
             "assistant just did (a correction)? Answer with only yes or no.\n\nMessage: ")
THRESHOLDS = {"f7": (0.85, 0.75), "f8": (0.80, 0.60)}


class JudgeCheckError(Exception):
    """The brain lacks the data a check needs."""


def _skipped_texts(archive_file, kept_lines):
    """Non-sidechain user messages with text that the parser did not keep as requests."""
    out = []
    for n, raw in enumerate(_read(archive_file), 1):
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("type") != "user" or obj.get("isSidechain") or obj.get("agentId") \
                or n in kept_lines:
            continue
        blocks = _blocks(obj)
        if any(b.get("type") == "tool_result" for b in blocks):
            continue
        out.append(" ".join(b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str)))
    return out


def pools(brain_dir, ids, archive_root):
    """{name: [scrubbed capped texts]} for kept, skipped, flagged, unflagged over the sessions."""
    q = ",".join("?" * len(ids))
    conn = _brain(brain_dir)
    try:
        kept = [(r["archive_path"], r["line"], r["text"], r["is_correction"]) for r in conn.execute(
            f"SELECT archive_path, line, text, is_correction FROM request WHERE session_id IN ({q}) "
            "ORDER BY archive_path, line", ids)]
        flagged = [r[0] for r in conn.execute(f"SELECT text FROM correction WHERE session_id IN ({q}) "
                                              "ORDER BY archive_path, line", ids)]
        paths = [r[0] for r in conn.execute(f"SELECT DISTINCT archive_path FROM session WHERE session_id IN ({q}) "
                                            "ORDER BY archive_path", ids)]
    except sqlite3.Error as e:
        raise JudgeCheckError(f"the brain is missing a table or column ({e}); run `mozuk forge parse` first")
    finally:
        conn.close()
    lines = {}
    for p, ln, *_ in kept:
        lines.setdefault(p, set()).add(ln)
    skipped = []
    for p in paths:
        try:
            skipped += _skipped_texts(archive_root / p, lines.get(p, set()))
        except Exception:
            continue  # an unreadable archive file only shrinks the pool
    out = {"kept": [k[2] for k in kept], "skipped": skipped, "flagged": flagged,
           "unflagged": [k[2] for k in kept if not k[3]]}
    return {k: [t for t in (_plain(t)[:CAP] for t in v) if t] for k, v in out.items()}


def _yes_no(runner, prompt, text):
    try:
        words = (runner(prompt + text) or "").strip().lower().split()
    except Exception:
        return None
    w = words[0].strip(".,!*\"'") if words else ""
    return True if w == "yes" else False if w == "no" else None


def _ask(runner, prompt, texts):
    ans = [_yes_no(runner, prompt, t) for t in texts]
    return {"asked": len(texts), "yes": ans.count(True), "no": ans.count(False), "unusable": ans.count(None)}


def _rate(hit, tot):
    return round(hit / tot, 4) if tot else None


def _check(runner, prompt, pos, neg, name, rnd):
    """pos: texts the parser accepted (precision), neg: texts it rejected (recall)."""
    a = _ask(runner, prompt, rnd.sample(pos, min(PER_GROUP, len(pos))))
    b = _ask(runner, prompt, rnd.sample(neg, min(PER_GROUP, len(neg))))
    p, r = _rate(a["yes"], a["yes"] + a["no"]), _rate(b["no"], b["yes"] + b["no"])
    tp, tr = THRESHOLDS[name]
    return {"accepted": a, "rejected": b, "precision": p, "recall": r,
            "meets_threshold": bool(p is not None and r is not None and p >= tp and r >= tr),
            "threshold": {"precision": tp, "recall": tr}}


def judge_check(brain_dir, archive_root, runner=claude_runner, seed=0, n=20):
    ids, _ = sample_sessions(brain_dir, n=n, seed=seed)
    if not ids:
        raise JudgeCheckError("the brain has no sessions with requests; run `mozuk forge parse` first")
    p = pools(brain_dir, ids, archive_root)
    for name in ("kept", "skipped", "flagged", "unflagged"):
        if not p[name]:
            raise JudgeCheckError(f"no {name} messages found in the {len(ids)} sampled sessions; cannot check")
    rnd = random.Random(seed)
    return {"provisional": True, "source": "auto", "seed": seed, "sessions": len(ids),
            "f7": _check(runner, F7_PROMPT, p["kept"], p["skipped"], "f7", rnd),
            "f8": _check(runner, F8_PROMPT, p["flagged"], p["unflagged"], "f8", rnd)}


def run_judge_check(cfg, seed=0, out=print, runner=claude_runner):
    try:
        res = judge_check(cfg["data_dir"], cfg["data_dir"] / "archive", runner, seed)
    except JudgeCheckError as e:
        out(f"mozuk forge judge-check: {e}")
        return 1
    path = eval_path(cfg["data_dir"], "judgecheck.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(res, indent=2), encoding="utf-8")
    out(f"mozuk forge judge-check: provisional (source auto), {res['sessions']} sessions")
    for k in ("f7", "f8"):
        r = res[k]
        out(f"  {k}: precision={r['precision']} recall={r['recall']} meets_threshold={r['meets_threshold']} "
            f"accepted={r['accepted']} rejected={r['rejected']}")
    return 0


RANKING_RULES = (  # word for word from specs/frustration.md R11, R12, R14 (a test holds them to it)
    'a swear word without a complaint word scores at most 3.',
    'With a complaint word (reject or annoy entry: "still broken", "doesn\'t work", "again", "wrong") it scores 7 to 9.',
    'An insult aimed at Claude is always 10.',
    'A negative judgment about the work is a complaint (Doan, 2026-12-04): "this/it is shit", "this is bullshit", "това е боклук", a bare "лайно" score 7 to 8, with caps or repeats 9.',
    'an insult not aimed at Claude, with no swearing and more than 2 other words, is capped at 6 (rule change 2026-12-04).',
)
FRUSTRATION_PROMPT = ("Below is one message a user sent to a coding assistant (scrubbed). Is the user really frustrated "
                      "or angry with the assistant or its work? Casual swearing, jokes, praise or swearing about "
                      "something else is NOT frustration.\n\nRanking rules (scale 0 to 10, really frustrated means 7 or more):\n"
                      + "".join(f"- {r}\n" for r in RANKING_RULES) +
                      "\nReply with ONLY this JSON object and nothing else: {\"frustrated\": true} or {\"frustrated\": false}.\n\nMessage: ")
FRUSTRATION_MIN = 7


def _frustrated(runner, text):
    """True, False, "error" (the call failed) or None (no strict JSON answer)."""
    try:
        out = (runner(FRUSTRATION_PROMPT + text) or "").strip()
    except Exception:
        return "error"
    try:
        v = json.loads(out.strip("`").removeprefix("json").strip())
    except ValueError:
        return None
    return v["frustrated"] if isinstance(v, dict) and isinstance(v.get("frustrated"), bool) else None


def frustration_check(brain_dir, runner=claude_runner, seed=0, n=PER_GROUP):
    """Precision of the frustration score (specs/frustration.md R13): Haiku says yes or no on n random messages
    scored 7 or more. Counts only, no text."""
    conn = _brain(brain_dir)
    try:
        rows = conn.execute("SELECT q.text, c.score FROM correction_score c JOIN request q "
                            "USING(archive_path, line) WHERE c.score >= ? ORDER BY c.archive_path, c.line",
                            (FRUSTRATION_MIN,)).fetchall()
    except sqlite3.Error as e:
        raise JudgeCheckError(f"the brain has no frustration scores ({e}); run `mozuk forge score` first")
    finally:
        conn.close()
    if not rows:
        raise JudgeCheckError(f"no message scored {FRUSTRATION_MIN} or more; nothing to check")
    picked = random.Random(seed).sample(list(rows), min(n, len(rows)))
    from mozuk.forge.lexicon import scorable
    ans = [(_frustrated(runner, _plain(scorable(t))[:CAP]), s) for t, s in picked]
    by = {}
    for a, s in ans:
        band = by.setdefault("10" if s == 10 else "9" if s == 9 else "7-8", {"asked": 0, "yes": 0, "no": 0})
        band["asked"] += 1
        band["yes" if a else "no" if a is False else "asked"] += 0 if a is None else 1
    yes, no = sum(a is True for a, _ in ans), sum(a is False for a, _ in ans)
    errors = sum(a == "error" for a, _ in ans)
    return {"provisional": True, "source": "auto", "seed": seed, "pool": len(rows), "asked": len(ans),
            "yes": yes, "no": no, "errors": errors, "unusable": len(ans) - yes - no - errors, "precision": _rate(yes, yes + no), "by_score": by}


def run_frustration_check(cfg, seed=0, out=print, runner=claude_runner):
    try:
        res = frustration_check(cfg["data_dir"], runner, seed)
    except JudgeCheckError as e:
        out(f"mozuk forge frustration-check: {e}")
        return 1
    path = eval_path(cfg["data_dir"], "frustrationcheck.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(res, indent=2), encoding="utf-8")
    out(f"mozuk forge frustration-check: provisional (source auto), {res['asked']} of {res['pool']} messages "
        f"scored {FRUSTRATION_MIN}+: precision={res['precision']} yes={res['yes']} no={res['no']} "
        f"errors={res['errors']} unusable={res['unusable']} by_score={res['by_score']}")
    return 0
