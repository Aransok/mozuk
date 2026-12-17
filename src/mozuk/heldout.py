# SPDX-License-Identifier: AGPL-3.0-or-later
"""Held-out question queue for Phase 4: `mozuk q "<question>"` appends a question and a timestamp to
<data_dir>/eval/heldout_queue.json and does nothing else. It never searches or indexes, so the question stays
unseen until the set is scored. Local only, never in git."""
import datetime
import json
from pathlib import Path

READY = 15


def queue_path(data_dir):
    return Path(data_dir) / "eval" / "heldout_queue.json"


def load(data_dir):
    p = queue_path(data_dir)
    return json.loads(p.read_text("utf-8")) if p.exists() else []


def add(data_dir, text, now=None, by="doan"):
    text = " ".join(text.split())
    if not text:
        raise ValueError("empty question")
    q = load(data_dir)
    q.append({"q": text, "ts": (now or datetime.datetime.now().astimezone()).isoformat(timespec="seconds"), "by": by})
    _save(data_dir, q)
    return len(q)


def tag(data_dir, n, by):
    q = load(data_dir)
    q[int(n) - 1]["by"] = by
    _save(data_dir, q)


def as_questions(data_dir):
    """The queue as eval questions; the author and the group are tags, so by_tag reports each separately.
    A question with no gold is in the coverage group: its answer is not in the index, and it scores as a miss."""
    return [{"id": f"H{i}", "q": x["q"], "gold": x.get("gold", []), "answer": x.get("answer", ""),
             "tags": [f"by:{x.get('by', 'doan')}", "group:scored" if x.get("gold") else "group:coverage"]}
            for i, x in enumerate(load(data_dir), 1)]


def excluded(data_dir):
    """Doc ids never counted in held-out scoring (<data_dir>/eval/heldout_exclude.json): chats that hold the
    questions or their gold, such as the chat the set was reviewed in."""
    p = Path(data_dir) / "eval" / "heldout_exclude.json"
    return set(json.loads(p.read_text("utf-8"))) if p.exists() else set()


def _save(data_dir, q):
    p = queue_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(q, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(p)


def reminder(data_dir):
    """One line when the queue has reached READY questions, else ''. Counts only, no question text."""
    n = len(load(data_dir))
    return f"Phase 4 held-out set is ready: {n} questions queued (mozuk q --list)." if n >= READY else ""


def run_cli(cfg, question=None, list_=False, check=False, by="doan", tag_=None):
    data = cfg["data_dir"]
    if check:
        from mozuk import commits
        for line in (reminder(data), commits.warning(cfg)):
            if line:
                print(line)
        return 0
    if tag_:
        tag(data, *tag_)
        print(f"question {tag_[0]} tagged by:{tag_[1]}")
        return 0
    if list_ or not question:
        q = load(data)
        for i, x in enumerate(q, 1):
            print(f"{i:>2}  {x['ts']}  by:{x.get('by', 'doan'):<7} {x['q']}")
        print(f"queued={len(q)} of {READY}")
        return 0
    n = add(data, " ".join(question), by=by)
    print(f"queued {n} of {READY}" + ("; the held-out set is ready" if n >= READY else ""))
    return 0
