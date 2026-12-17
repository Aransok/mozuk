# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge labelling (F14): sample 20 sessions, scrubbed summary, Haiku pre-label, confirm-or-flip screen.

Labels go to <data_dir>/eval/labels.csv. The data dir is outside the repo; labels_path refuses a path
inside it. Haiku is reached through `claude -p` with an injectable runner (tests never call it).
"""
import csv
import json
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from mozuk.forge.parse import _CODE, _blocks, _read, brain_path
from mozuk.paths import norm_project
from mozuk.scrub import scrub_text

LABEL_VALUE = {"good": 1.0, "meh": 0.5, "bad": 0.0}  # the one place the mapping lives
MIN_HUMAN_LABELS = 20  # the F14 sample size
FIELDS = ["session_id", "haiku_label", "final_label", "reason", "confirmed_by_human", "ts", "source"]
SUMMARY_CHARS = 1200
REPO_ROOT = Path(__file__).resolve().parents[3]
CLAUDE_CMD = ["claude", "-p", "--model", "haiku", "--no-session-persistence", "--tools", "",
              "--disable-slash-commands", "--output-format", "text"]  # prompt goes in on stdin
PROMPT = ("You judge how well a coding-assistant session went for the user. Below is a short summary. "
          "Reply with ONLY a JSON object {\"label\": \"good\" or \"meh\" or \"bad\", \"reason\": \"one line\"}.\n\n")


def labels_path(data_dir):
    p = Path(data_dir) / "eval" / "labels.csv"
    if REPO_ROOT in p.resolve().parents:
        raise ValueError(f"labels must stay outside the repo, got {p}")
    return p


def _rows(conn, q, *a):
    return [dict(r) for r in conn.execute(q, a)]


def _brain(brain_dir):
    conn = sqlite3.connect(brain_path(brain_dir), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


# ---- (a) sampler

def sample_sessions(brain_dir, n=20, seed=0, min_projects=5, min_deleg=5, min_bg=5):
    """Deterministic stratified pick. Returns (session_ids, notes); notes say where a quota fell short."""
    conn = _brain(brain_dir)
    try:
        sess = {r["session_id"]: r for r in _rows(
            conn, "SELECT session_id, project, n_requests FROM session WHERE n_requests > 0 ORDER BY archive_path")}
        deleg = {r[0] for r in conn.execute("SELECT DISTINCT session_id FROM delegation")}
        bg = {r[0] for r in conn.execute("SELECT DISTINCT session_id FROM request WHERE lang IN ('bg','mixed')")}
    finally:
        conn.close()
    rnd = random.Random(seed)
    ids = sorted(sess)
    proj = {s: norm_project(sess[s]["project"]) for s in ids}  # one key per folder, whatever its spelling
    picked, notes = [], []

    def projects():
        return {proj[s] for s in picked}

    def take(pool, k):
        got = 0
        while got < k and len(picked) < n:
            left = [s for s in ids if s in pool and s not in picked]
            fresh = [s for s in left if proj[s] not in projects()]  # new projects first
            if not left:
                break
            picked.append(rnd.choice(fresh or left))
            got += 1
        return got

    for name, pool, quota in (("with delegations", deleg, min_deleg), ("bulgarian or mixed", bg, min_bg)):
        got = take(pool, quota)
        if got < quota:
            notes.append(f"only {got} sessions {name} (wanted {quota}), filled from the rest")
    while len(projects()) < min_projects and len(picked) < n:
        rest = [s for s in ids if s not in picked and proj[s] not in projects()]
        if not rest:
            notes.append(f"only {len(projects())} projects available (wanted {min_projects})")
            break
        picked.append(rnd.choice(rest))
    rest = sorted((s for s in ids if s not in picked), key=lambda s: (sess[s]["n_requests"], s))
    k = min(n - len(picked), len(rest))
    picked += [rest[int((i + 0.5) * len(rest) / k)] for i in range(k)]  # spread over the size range
    if len(picked) < n:
        notes.append(f"only {len(picked)} sessions available (wanted {n})")
    return picked, notes


# ---- (b) summary

def _plain(text):
    """Code blocks stripped, whitespace collapsed, scrubbed, then cut (scrub first so a cut never hides a secret)."""
    t = re.sub(r"\s+", " ", _CODE.sub(" ", text or "")).strip()
    return scrub_text(t)[0]


def _last_assistant_text(archive_path):
    try:
        lines = _read(archive_path)
    except Exception:
        return ""
    for raw in reversed(lines):
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "assistant" and not obj.get("isSidechain"):
            text = " ".join(b.get("text", "") for b in _blocks(obj) if b.get("type") == "text")
            if text.strip():
                return text
    return ""


def build_summary(brain_dir, session_id, archive_root=None):
    """archive_root: where archive_path is relative to (default <brain_dir>/archive)."""
    conn = _brain(brain_dir)
    try:
        s = conn.execute("SELECT archive_path, n_requests, n_corrections FROM session WHERE session_id=? "
                         "ORDER BY archive_path LIMIT 1", (session_id,)).fetchone()
        first = conn.execute("SELECT text FROM request WHERE session_id=? ORDER BY line LIMIT 1",
                             (session_id,)).fetchone()
        sigs = sorted({r[0] for r in conn.execute("SELECT kind FROM outcome_signal WHERE session_id=?",
                                                  (session_id,))})
        n_deleg = conn.execute("SELECT COUNT(*) FROM delegation WHERE session_id=?", (session_id,)).fetchone()[0]
    finally:
        conn.close()
    if s is None:
        return ""
    text = (f"First request: {_plain(first[0] if first else '')[:450]}\n"
            f"Last assistant words: {_plain(_last_assistant_text(Path(archive_root or Path(brain_dir) / 'archive') / s['archive_path']))[-400:]}\n"
            f"Signals: {', '.join(sigs) or 'none'}\n"
            f"Counts: requests={s['n_requests']} corrections={s['n_corrections']} delegations={n_deleg}")
    return scrub_text(text)[0][:SUMMARY_CHARS]


# ---- (c) Haiku pre-label

def claude_runner(prompt, extra=()):
    """One fresh, tool-less, non-persisted Haiku call from a temp dir (no transcript lands in a project).
    extra: more CLI flags, e.g. drafting cuts every settings source."""
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run([shutil.which("claude") or "claude", *CLAUDE_CMD[1:], *extra], input=prompt, capture_output=True, text=True, encoding="utf-8",
                           cwd=tmp, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f"claude exited {r.returncode}: {r.stderr.strip()[:200]}")
    return r.stdout


def _parse_label(out):
    m = re.search(r"\{.*\}", out or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or d.get("label") not in LABEL_VALUE or not isinstance(d.get("reason"), str):
        return None
    return d["label"], " ".join(d["reason"].split())


def prelabel(summary, runner=claude_runner):
    """(label, reason). Bad output or a runner error is retried once, then ('unlabelled', why)."""
    why = ""
    for _ in range(2):
        try:
            got = _parse_label(runner(PROMPT + summary))
        except Exception as e:  # runner failures are recorded, never invented around
            got, why = None, f"runner error: {str(e)[:120]}"
        else:
            why = "" if got else "unparsable output"
        if got:
            return got
    return "unlabelled", why


# ---- (e) CSV store

def load_labels(path):
    p = Path(path)
    if not p.is_file():
        return {}
    with open(p, newline="", encoding="utf-8") as f:
        rows = {r["session_id"]: r for r in csv.DictReader(f)}
    for r in rows.values():
        r["source"] = r.get("source") or "human"  # files from before the source column hold only human rows
    return rows


def save_label(path, row):
    rows = load_labels(path)
    rows[row["session_id"]] = row
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows.values())


def eval_path(data_dir, name):
    """A file next to labels.csv (same guard: never inside the repo)."""
    return labels_path(data_dir).parent / name


def judge_state(cfg):
    """'calibrated' once the whole F14 sample is human-labelled or the strict reader (F37) accepts a
    feedback month, else 'uncalibrated' (F14, D3). A few human labels are not a calibration.
    """
    rows = load_labels(labels_path(cfg["data_dir"])).values()
    if sum(r["source"] == "human" for r in rows) >= MIN_HUMAN_LABELS:
        return "calibrated"
    from mozuk.forge.feedback import months  # months only: this module builds prompts and never gets notes
    return "calibrated" if months(cfg.get("lab_repo") or REPO_ROOT) else "uncalibrated"


def labelled_scores(brain_dir, path, with_source=False):
    """(session_id, computed_score, label_value[, source]) for every label that has a computed score."""
    conn = _brain(brain_dir)
    try:
        scores = {r[0]: r[1] for r in conn.execute("SELECT session_id, score FROM session_score")}
    finally:
        conn.close()
    return [(sid, scores[sid], LABEL_VALUE[r["final_label"]], *([r["source"]] if with_source else []))
            for sid, r in sorted(load_labels(path).items()) if r["final_label"] in LABEL_VALUE and sid in scores]


# ---- (d) screen

def getkey():
    if sys.platform == "win32":
        import msvcrt
        return msvcrt.getwch()
    return (input() or "\n")[0]


KEYS = {"g": "good", "m": "meh", "b": "bad"}


def run_label(brain_dir, path, runner=claude_runner, key=getkey, out=print, n=20, seed=0, archive_root=None):
    """Ask about each sampled session not yet confirmed. Returns {"confirmed", "skipped", "total"}."""
    ids, notes = sample_sessions(brain_dir, n=n, seed=seed)
    for note in notes:
        out("note: " + note)
    done = {s for s, r in load_labels(path).items() if r["confirmed_by_human"] == "1"}
    confirmed = skipped = 0
    for i, sid in enumerate(ids, 1):
        if sid in done:
            continue
        summary = build_summary(brain_dir, sid, archive_root)
        haiku, reason = prelabel(summary, runner)
        out(f"\n--- session {i}/{len(ids)} ---\n{summary}\nHaiku: {haiku} - {reason}")
        while True:
            out("[Enter/y] confirm  [g]ood [m]eh [b]ad  [s]kip  [q]uit")
            k = key().lower()
            if k in ("\r", "\n", "y") and haiku in LABEL_VALUE:
                final = haiku
            elif k in KEYS:
                final = KEYS[k]
            elif k == "s":
                skipped += 1
                break
            elif k == "q":
                return {"confirmed": confirmed, "skipped": skipped, "total": len(ids)}
            else:
                continue
            save_label(path, {"session_id": sid, "haiku_label": haiku, "final_label": final, "reason": reason,
                              "confirmed_by_human": "1", "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                              "source": "human"})
            confirmed += 1
            break
    return {"confirmed": confirmed, "skipped": skipped, "total": len(ids)}


def run_auto(brain_dir, path, runner=claude_runner, out=print, n=20, seed=0, archive_root=None):
    """Unattended (no stdin): Haiku labels each sampled session that has no label yet, source=auto.

    An existing row (human or auto) is never touched. A session Haiku cannot label is counted as skipped.
    """
    ids, notes = sample_sessions(brain_dir, n=n, seed=seed)
    for note in notes:
        out("note: " + note)
    have = load_labels(path)
    labelled = kept = skipped = 0
    for i, sid in enumerate(ids, 1):
        if sid in have:
            kept += 1
            continue
        haiku, reason = prelabel(build_summary(brain_dir, sid, archive_root), runner)
        if haiku not in LABEL_VALUE:
            skipped += 1
            out(f"skipped session {i}/{len(ids)}: no usable label")
            continue
        save_label(path, {"session_id": sid, "haiku_label": haiku, "final_label": haiku, "reason": reason,
                          "confirmed_by_human": "0", "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                          "source": "auto"})
        labelled += 1
    return {"labelled": labelled, "kept": kept, "skipped": skipped, "total": len(ids)}
