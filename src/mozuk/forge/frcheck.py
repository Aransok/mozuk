# SPDX-License-Identifier: AGPL-3.0-or-later
"""R15: the monthly human frustration check. 20 random messages of the month (10 scored 7 or more, 10 scored 4 to 6);
their scrubbed text goes to a local sheet under the data folder only, the report shows ids and scores, and Doan's
`fc01: y` lines in feedback/<month>.md are the only labels that measure precision."""
import hashlib
import json
import random
import re
import sqlite3
from pathlib import Path

from mozuk.forge import feedback, lexicon
from mozuk.forge.label import _plain
from mozuk.forge.parse import brain_path

PER_BAND, CAP, GOAL = 10, 300, 0.8


def sample_path(data_dir, month):
    return Path(data_dir) / "eval" / "frustration-check" / f"{month}.json"


def sheet_path(data_dir, month):
    return Path(data_dir) / "reports" / f"frustration-check-{month}.md"


def _key(path, line):
    return hashlib.sha256(f"{path}:{line}".encode()).hexdigest()[:16]


def _seen(data_dir):
    """Keys that are not unseen any more: the set the rules were tuned on and every earlier sample."""
    tuned = Path(data_dir) / "eval" / "frustration-labels.json"
    seen = set(json.loads(tuned.read_text("utf-8"))) if tuned.is_file() else set()
    for f in sample_path(data_dir, "x").parent.glob("*.json"):
        seen |= {i["key"] for i in json.loads(f.read_text("utf-8"))}
    return seen


def sample(data_dir, month):
    """[{id, key, score}] of the month, drawn once and then reused. Scripted sessions never count."""
    p = sample_path(data_dir, month)
    if p.is_file():
        return json.loads(p.read_text("utf-8"))
    conn = sqlite3.connect(f"file:{Path(brain_path(data_dir)).as_posix()}?mode=ro", uri=True)
    try:
        auto = any(r[1] == "automation" for r in conn.execute("PRAGMA table_info(session)"))
        rows = conn.execute(
            "SELECT c.archive_path, c.line, c.score, q.text FROM correction_score c JOIN request q "
            "USING(archive_path, line) WHERE c.score >= 4 AND c.session_id IN (SELECT session_id FROM session "
            f"WHERE substr(started,1,7)=?{' AND automation=0' if auto else ''}) ORDER BY c.archive_path, c.line",
            (month,)).fetchall()
    except sqlite3.OperationalError:  # no correction_score table: score has not run
        return []
    finally:
        conn.close()
    seen, texts, high, mid = _seen(data_dir), set(), [], []
    for path, line, score, text in rows:
        clean = re.sub(r"\s+", " ", _plain(lexicon.scorable(text or ""))).strip()[:CAP]
        if _key(path, line) in seen or not clean or clean in texts:
            continue
        texts.add(clean)
        (high if score >= 7 else mid).append((_key(path, line), score, clean))
    rng = random.Random(month)
    picked = rng.sample(high, min(PER_BAND, len(high))) + rng.sample(mid, min(PER_BAND, len(mid)))
    if not picked:
        return []
    rng.shuffle(picked)
    items = [{"id": f"fc{n:02}", "key": k, "score": s} for n, (k, s, _) in enumerate(picked, 1)]
    sheet = [f"# Frustration check {month} (local only: never commit or paste into a report)", "",
             f"Answer in feedback/{month}.md, one line each: `fc01: y` (really frustrated) or `fc01: n`.", ""]
    sheet += [f"- fc{n:02}  score {s}  {t}" for n, (_, s, t) in enumerate(picked, 1)]
    for path, body in ((sheet_path(data_dir, month), "\n".join(sheet) + "\n"), (p, json.dumps(items))):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return items


def precision(data_dir, root, upto="9999-99"):
    """{"high": [yes, answered], "mid": [yes, answered]} over every sampled month with human answers."""
    out = {"high": [0, 0], "mid": [0, 0]}
    for month, answers in feedback.check_answers(root).items():
        if month > upto or not sample_path(data_dir, month).is_file():
            continue
        for item in json.loads(sample_path(data_dir, month).read_text("utf-8")):
            if item["id"] in answers:
                band = out["high" if item["score"] >= 7 else "mid"]
                band[0] += answers[item["id"]]
                band[1] += 1
    return out


def precision_line(p):
    (y, n), (my, mn) = p["high"], p["mid"]
    got = f"human labelled precision, 7 or more: {y}/{n} = {round(y / n, 2)}" if n else "no human labels yet"
    if mn:
        got += f"; really frustrated at 4 to 6: {my}/{mn}"
    return f"{got}; weighting stays off until precision is {GOAL} or higher"


def lines(month, items, p):
    """The report section: ids, scores and counts. Never message text."""
    if not items:
        return []
    high = sum(i["score"] >= 7 for i in items)
    return [f"sample: {len(items)} messages ({high} scored 7 or more, {len(items) - high} scored 4 to 6), "
            f"scrubbed text in a local file only: reports/frustration-check-{month}.md in the data folder",
            f"answer in feedback/{month}.md, one line each: fc01: y or fc01: n",
            "items: " + ", ".join(f"{i['id']} score {i['score']}" for i in items),
            precision_line(p)]


def run_cli(cfg, month):
    items = sample(cfg["data_dir"], month)
    high = sum(i["score"] >= 7 for i in items)
    print(f"mozuk forge frustration-check: month={month} sampled={len(items)} high={high} mid={len(items) - high}")
    if items:
        print(f"mozuk forge frustration-check: sheet {sheet_path(cfg['data_dir'], month)} (local only)")
    print("mozuk forge frustration-check: " + precision_line(precision(cfg["data_dir"], feedback.lab_repo(cfg))))
    return 0
