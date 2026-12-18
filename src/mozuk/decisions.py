# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phase 3 P7 and P8: decision rows from both history sources, judged by Doan, with approved supersede pairs.

Mining is strict (strong phrases only, no conditionals or questions, unconfirmed claude.ai suggestions dropped, user
y answers paired with the question) and runs on the history index's chunks, so excluded chats and scrubbed text carry over: a chat that leaves the index takes its decisions with it on the next sync.

Two local CSV files (under <data_dir>/history, never in git) are the only source of truth for judgement:
- decision-review.csv: one row per mined decision; the `real` column is y or n (empty means not judged).
- decision-pairs.csv: proposed older/newer pairs on the same topic; the `supersede` column is y or n.
Every sync rebuilds valid_to and superseded_by from the y rows, so nothing is superseded without a y, and changing
a y back to n undoes it.
"""
import csv
import datetime
import hashlib
import re
from pathlib import Path

from mozuk import history_index as hi
from mozuk.forge.parse import _CODE, _PASTED_DOC, _SHOWN, _TILDE, _similar, _toks

SCHEMA = """
CREATE TABLE IF NOT EXISTS decision(
    id TEXT PRIMARY KEY, source TEXT, doc_id TEXT, project TEXT, archive_path TEXT, line INTEGER, ts TEXT,
    speaker TEXT, confidence TEXT, text TEXT, real TEXT,
    valid_from TEXT, valid_to TEXT, superseded_by TEXT);
"""
REVIEW_COLS = ["id", "source", "date", "title", "speaker", "confidence", "around", "suggested", "real"]
AROUND = 200
PAIR_COLS = ["pair", "older_date", "older_text", "newer_date", "newer_text", "supersede"]


def review_path(data_dir):
    return Path(data_dir) / "history" / "decision-review.csv"


def pairs_path(data_dir):
    return Path(data_dir) / "history" / "decision-pairs.csv"


def open_db(data_dir):
    conn = hi.open_db(data_dir)
    conn.executescript(SCHEMA)
    return conn


def _did(source, doc_id, speaker, text):
    return hashlib.sha256(f"{source}|{doc_id}|{speaker}|{text}".encode()).hexdigest()[:16]


def _read(path, key):
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {r[key]: r for r in csv.DictReader(f)}


def _write(path, cols, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows(rows)


def _yn(v):
    v = (v or "").strip().lower()
    return v[:1] if v[:1] in ("y", "n") else ""


def around(message, sentence, limit=AROUND):
    """`limit` characters of the message centred on the decision phrase, whitespace folded."""
    flat, sent = " ".join(message.split()), " ".join(sentence.split())
    at = max(0, flat.find(sent))
    low = sent.lower()
    hit = _phrase_at(low)
    start = max(0, min(at + hit - limit // 2, len(flat) - limit))
    return ("..." if start else "") + flat[start:start + limit] + ("..." if start + limit < len(flat) else "")


# Strict miner (replaces the sentence miner for decision rows; forge.parse._decisions is untouched).
_ACT = [re.compile(p) for p in (
    # "going with X" said as a choice: sentence start, after a colon, or after I'm / we're / so (not "keeps going with")
    r"(?:^|[:;]\s*|\b(?:i'm|i am|we're|we are|so|then|now|i'll|we'll)\s+)going with\b",
    r"\bwe(?:'ve| have)? decided\b|решихме|избрахме|отиваме с")]
_DECIDED_I = re.compile(r"\bi(?:'ve| have)? decided\b")  # user only: an assistant's "I decided" describes its method
# approved / dropped / removed / turned on or off + an object. "we" counts from anyone; "I" only from the user, because
# an assistant's "I removed that line" is an edit it narrates, not a decision. Passive status ("X is removed") is left out.
_VERB = (r"(?:approved|dropped|removed|disabled|enabled)\s+\w+|(?:turned|switched)\s+(?:on|off)\s+\w+"
         r"|(?:turned|switched)\s+(?:\w+\s+){1,4}?(?:on|off)\b")
_WE = re.compile(r"\bwe(?:'ve| have)?\s+(?:" + _VERB + ")")
_I = re.compile(r"\bi(?:'ve| have)?\s+(?:" + _VERB + ")")
_SUGGEST = re.compile(r"\blet(?:'s| us) go with\b")  # a suggestion until the user confirms it (claude.ai assistant)
_REJECT = re.compile(r"\bif\b|\bmaybe\b|\bcould\b|\bshould we\b|\bwant me to\b"
                     # "why we dropped", "since we removed": an explanation, not the decision; "Q: .. A: .." is a form
                     r"|\b(?:why|how|whether|what|since|because|after|once|when|until)\s+(?:we|i)\b|(?:^|\s)[qa]:\s")
# Approval questions: a y answer is stored only when the question asks for a real choice.
_FRAME = re.compile(r"^(?:(?:do you want me to|do you want to|would you like me to|want me to|should i|shall i|shall we|"
                    r"can i|may i|ok to|okay to|i'll|let me|please|also|just|go ahead and|now)\s+)+")
_ROUTINE = ("push", "commit", "deploy", "run", "rerun", "restart", "reboot", "log", "show", "list", "copy", "send", "apply",
            "test", "check", "fix", "write", "start", "open", "delete", "merge", "upload", "download", "sketch", "draft",
            "outline", "explain", "summarize", "wire", "retry", "pull", "cherry-pick", "look", "sort", "continue")
_FACT = ("is", "are", "was", "were", "does", "did", "do", "has", "have", "can", "could", "will", "would")
_WH = re.compile(r"\b(?:what|which|how|why|where|when|who)\b|какво|кой|коя|кое|как|защо|кога|къде")
_OR = re.compile(r"\bor\b|\bили\b")
_AND_ROUTINE = re.compile(r"\b(?:and|then)\s+(?:" + "|".join(_ROUTINE) + r")\b")
_APPROVE_OBJ = re.compile(r"design|plan|spec|mockup|proposal|approach|layout|idea|rule|phase|research")
_FILLER = {"it", "this", "that", "these", "those", "them", "now", "all", "of", "the", "a", "an", "here", "there", "again",
           "then", "please", "ahead", "both", "with", "to", "and", "so", "for", "me", "you", "up", "out", "too", "just",
           "also", "first", "one", "go", "on"}
_CONFIRM = re.compile(r"^\W*(?:y|yes|yep|yeah|ok|okay|do it|go|go on|go ahead|sure|да)\b", re.I)
_START = re.compile(r"^\W*(?:(?:\d{1,2}[.)]?\s*)?(?:y|yes)\b|\d{1,2}[.)]?\s*(?:n|no)\b)", re.I)  # "y", "1. y", "1 yes", "1 n 2 y"
_ANS = re.compile(r"(?<![\w.])(\d{1,2})[.)]?\s*(?:y|yes)\b", re.I)
_ITEM = re.compile(r"(?<![\w.])(\d{1,2})[.)]\s+")
_PASTE_TAG = re.compile(r"</?pasted_content[^>]*>")
# user only: "I keep Ollama at 2m on purpose" states a standing choice; "what I skipped on purpose" (past) narrates
_PURPOSE = re.compile(r"\bi (?:keep|leave|use|run|want)\b[^.;]{0,60}\bon purpose\b")
_FIRST = re.compile(r"^\W*1[.)]?\s+\S")  # a numbered answer list may open with free text: "1 try ocr first ..."
_NO_ANS = re.compile(r"(?<![\w.])(\d{1,2})[.)]?\s*(?:n|no)\b", re.I)  # "7 no": a declined numbered offer
# Recall set 2026-12-06: a user rule ("never push without asking", "- Never route design to Fable") and a change
# statement ("Ember moved from Unity to Three.js") are decisions too. An assistant's "I moved X from a to b" is an edit.
_RULE = re.compile(r"^(?:[\w -]{0,30}:\s*)?(?:never|always)\s+\w+(?:\s+[^\s:]+){2,}")  # not "Always prioritize:"
# a named thing changed from one named thing to another ("Ember moved from Unity to Three.js"), or "we switched X
# from A to B"; matched on the original case, since edits ("the backgrounds moved from near-black") are lowercase
_FROMTO = re.compile(r"^(?:[A-Z][\w.+#-]*|[Ww]e(?:'ve| have)?)\s+(?:moved|switched|migrated)\s+(?:[\w.+#-]+\s+){0,3}?"
                     r"from\s+[A-Z][\w.+#/-]*(?:\s+[\w.+#/-]+){0,2}?\s+to\s+[A-Z0-9]")
_CUT = re.compile(r"(?<=[.!?])\s+|\n+")


def _sentences(text, speaker):
    """Sentences of the message with code, quotes, table rows, headings (and a pasted doc, for the user) blanked."""
    mask = text.replace("\u2019", "'")
    for rx in (_CODE, _TILDE, *((_PASTED_DOC,) if speaker == "user" else ()), _SHOWN):
        mask = rx.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), mask)
    cuts = [m.span() for m in _CUT.finditer(mask)]
    for a, b in zip([0] + [c[1] for c in cuts], [c[0] for c in cuts] + [len(mask)]):
        yield text[a:b].strip(), mask[a:b].strip().lstrip("-*>#\u2022 ").lower()


def _clean(s, limit=240):
    s = re.sub(r"\(y/n\)|[*`]|\?", "", s)
    return " ".join(s.split())[:limit].strip(" :-")


def _items(text, raw=False):
    """{n: item text} of the nearest numbered list in an assistant message, the last one, since the user answers what
    is just above. A new list starts at a "1." (inline "1. a? 2. b?" or one per line). raw keeps the text uncleaned."""
    found = list(_ITEM.finditer(text))
    # a marker starts an item at the start of a line ("**1. x**", "- 2) y"), or inline when its item asks something
    # ("Questions: 1. a? 2. b?"); "... и започвам с 1. По-късно ..." in prose is not a list
    marks = [m for i, m in enumerate(found)
             if not text[text.rfind("\n", 0, m.start()) + 1:m.start()].strip(" \t>*-")
             or "?" in text[m.end():(found[i + 1].start() if i + 1 < len(found) else len(text))]]
    start = 0
    for i, m in enumerate(marks):
        if i and int(m[1]) <= int(marks[i - 1][1]):
            start = i
    marks = marks[start:]
    keep = (lambda s: s) if raw else _clean
    return {int(m[1]): keep(text[m.end():(marks[i + 1].start() if i + 1 < len(marks) else len(text))])
            for i, m in enumerate(marks)}


def _segments(text):
    """{n: answer} for "1 yes go on . 2 try ocr first ... 3. yes": markers must count up from 1, so "28 files" or a
    date inside an answer starts nothing."""
    marks, pos, k = [], 0, 1
    while m := re.compile(rf"(?<![\w.]){k}[.)]?\s+").search(text, pos):
        marks.append(m)
        pos, k = m.end(), k + 1
    return {i + 1: text[m.end():(marks[i + 1].start() if i + 1 < len(marks) else len(text))].strip(" .,;")
            for i, m in enumerate(marks)}


def _choice(question):
    """True when a y answer to this question is a decision: not routine work (push, run, deploy...), not "X or Y",
    not a fact or wh-question, and with an object (at least one word after the verb that is not filler)."""
    head = re.split(r"(?<=[.!?])\s", question.strip(), maxsplit=1)[0].lower().replace("’", "'")
    lead = head.split(":", 1)[0]
    if ":" in head and len(lead.split()) <= 4:
        head = head.split(":", 1)[1].strip(" -")  # "One question: approve X" -> "approve X"; a later colon is no lead
    if _OR.search(head) or _WH.search(head) or _AND_ROUTINE.search(head):
        return False
    words = re.findall(r"[\w'-]+", _FRAME.sub("", head))
    if not words or words[0] in _ROUTINE or words[0] in _FACT:
        return False
    if words[0] == "go" and words[1:2] != ["with"]:
        return False  # "go ahead" approves nothing in particular
    obj = re.search(r"approv\w*\s+((?:\S+\s+){0,3}\S+)", head)
    if obj and not _APPROVE_OBJ.search(obj[1]):
        return False  # approving edits or a restart is routine; a design, plan or spec is a decision
    return any(w not in _FILLER for w in words[1:])


def _free_answer(item, answer):
    """A free-text answer that makes a call: 5+ words, not y/n, not "idk" up front, and neither the question nor the
    answer is routine work ("Push main?", "Push: y ...")."""
    words = [w.strip(":.,").lower() for w in answer.split()]
    lead, _, rest = item.lower().partition(":")
    head = rest if rest and len(lead.split()) <= 4 else item.lower()  # "Open questions: - Is X" asks "Is X"
    first_q = (re.findall(r"[\w'-]+", head) or [""])[0]
    status = bool(words) and answer.split()[0].endswith(":") and words[0] in _ROUTINE  # "Push: y ..." answers a push, "Run the gate" is a call
    return (len(words) >= 5 and words[0] not in ("y", "yes", "n", "no") and not status and "idk" not in words[:5]
            and first_q not in _ROUTINE)


def _approvals(user_text, prev):
    """Questions the user answered with y/yes: "1. y 3 yes" answers items 1 and 3 of the nearest numbered list above;
    a lone "y" answers the only question there; "7 no" declines item 7. Only real choices are kept (see _choice).
    Returns [("Approved" or "Declined", question text)]."""
    user_text = _PASTE_TAG.sub("", user_text)  # answers are often pasted: "<pasted_content id=..>1. y. ..."
    if not (_START.match(user_text) or _FIRST.match(user_text)):
        return []
    items = _items(prev)
    # "2 try ocr first, if it fails we add ai": a free-text answer to a numbered question is Doan's call, so it skips
    # the conditional filter; only items that ask something ("?" in the item) count, and y/n answers are handled below
    raw = _items(prev, raw=True)
    free = [(n, "Answered", f"{items[n]} -> {_clean(a)}") for n, a in _segments(user_text).items()
            if "?" in raw.get(n, "") and _free_answer(items[n], a)]
    nums = [(int(m[1]), "Approved") for m in _ANS.finditer(user_text)] + \
        [(int(m[1]), "Declined") for m in _NO_ANS.finditer(user_text)]
    if (nums or free) and items:
        yn = [(n, how, items[n]) for n, how in dict.fromkeys(nums) if items.get(n) and _choice(items[n])]
        return [(how, q) for _, how, q in sorted(yn + free)]
    if not re.match(r"^\W*(?:y|yes)\b", user_text, re.I):
        return []  # a lone "no" is too vague to store
    asked = [s for s, _ in _sentences(prev, "assistant") if re.sub(r"\(y/n\)|[\s)*`\"']+$", "", s).endswith("?")]
    return [("Approved", _clean(asked[0]))] if len(asked) == 1 and _choice(_clean(asked[0])) else []


def _phrase_at(low):
    return next((m.start() for rx in (*_ACT, _WE, _I, _SUGGEST) if (m := rx.search(low))), 0)


# E9 (specs/e9-decisions.md, experiment, off by default): statement sentences are judged by bge-m3 similarity to
# these fresh examples instead of the phrase regexes. Never taken from an eval set.
E9_YES = (
    "We decided to use SQLite instead of Postgres.", "Going with the free tier for now.",
    "Final call: the default stays off.", "We dropped the cloud sync feature.", "From now on we deploy only from main.",
    "I chose bge-m3 as the embedding model.", "Let's go with option B.", "We switched the frontend from React to Svelte.",
    "Never push without asking me first.", "The plan is approved, build it.", "We will not support Windows 7.",
    "Decision: keep the regexes as the fallback.", "Approved: move the backups to the external drive.",
    "We agreed to ship on Friday.", "Use tabs, not spaces, in this repo.",
    "Решихме да използваме SQLite вместо Postgres.", "Избрахме безплатния план засега.", "Отиваме с вариант Б.",
    "Окончателно: функцията остава изключена.", "Махнахме синхронизацията с облака.",
    "Оттук нататък деплойваме само от main.", "Никога не пускай push без да ме питаш.", "Одобрявам плана, давай.",
    "Минаваме от React на Svelte.",
    "Reshihme da polzvame SQLite vmesto Postgres.", "Otivame s variant B.", "Izbrahme bezplatniya plan zasega.",
    "Mahnahme sinhronizaciyata s oblaka.", "Nikoga ne puskai push bez da me pitash.", "Odobryavam plana, davai.")
E9_NO = (
    "I fixed the typo in the README.", "The tests pass now.", "Here is the output of the build.",
    "I moved the helper function to utils.py.", "Let me check the logs first.",
    "This function reads the config file and returns a dict.", "The server returned a 500 error.",
    "I added a test for the parser.", "Thanks, that works.", "Running the full suite now.", "The file has 300 lines.",
    "Not sure which database to use yet.", "Maybe we could try a different model later.",
    "Here are three options to compare.", "I updated the docs and the changelog.",
    "Оправих грешката в README.", "Тестовете минават вече.", "Ето резултата от билда.", "Преместих функцията в utils.py.",
    "Сървърът върна грешка 500.", "Не съм сигурен коя база да ползваме.", "Може би ще пробваме друг модел по-късно.",
    "Благодаря, работи.", "Пускам всички тестове сега.",
    "Opravih greshkata v README.", "Testovete minavat veche.", "Eto rezultata ot builda.",
    "Ne sam siguren koya baza da polzvame.", "Mozhe bi shte probvame drug model po-kasno.", "Blagodarya, raboti.")
E9_THRESHOLD = 0.2  # margin, dev-split fit 2026-12-15 (scripts/e9_eval.py); E9 failed its keep rule, stays off


class E9:
    """margin(texts): max cosine to E9_YES minus max cosine to E9_NO, one embed call for all texts."""

    def __init__(self, emb, threshold=E9_THRESHOLD):
        self.emb, self.threshold, self._ex = emb, threshold, None

    def margin(self, texts):
        import numpy as np
        if self._ex is None:
            v = self._unit(self.emb.embed_docs(list(E9_YES + E9_NO)))
            self._ex = v[:len(E9_YES)], v[len(E9_YES):]
        if not texts:
            return np.zeros(0)
        v = self._unit(self.emb.embed_docs(list(texts)))
        return (v @ self._ex[0].T).max(1) - (v @ self._ex[1].T).max(1)

    @staticmethod
    def _unit(a):
        import numpy as np
        return a / np.maximum(np.linalg.norm(a, axis=1, keepdims=True), 1e-9)


def detector(cfg):
    """None (the rules, default) or an E9 detector for `[decisions] detector = "e9"`."""
    dc = cfg.get("decisions", {})
    if dc.get("detector", "rules") != "e9":
        return None
    from mozuk.forge.embed import cached
    return E9(cached(cfg), float(dc.get("e9_threshold", E9_THRESHOLD)))


def _mine_e9(source, msgs, det):
    """mine_doc with E9 for statements: language-neutral filters only (empty, "?"), approvals unchanged."""
    cand = [(i, sent) for i, m in enumerate(msgs) for sent, low in _sentences(m["text"], m["role"])
            if low and not low.endswith("?")]
    keep = det.margin([s for _, s in cand]) >= det.threshold
    fired = {}
    for (i, sent), k in zip(cand, keep):
        if k:
            fired.setdefault(i, []).append(sent)
    out = []
    for i, m in enumerate(msgs):
        prev = msgs[i - 1] if i else None
        out += [(m["line"], m["role"], "e9", s[:300], around(m["text"], s)) for s in fired.get(i, [])]
        if m["role"] == "user" and prev and prev["role"] == "assistant":
            for how, q in _approvals(m["text"], prev["text"]):
                out.append((m["line"], m["role"], "high", f"{how}: {q}",
                            " ".join(f"[question] {q} [answer] {m['text']}".split())[:AROUND]))
    return out


def mine_doc(source, msgs, det=None):
    """[(line, speaker, confidence, sentence, around)] for one chat or session; msgs are {line, role, text} in order.
    det: an E9 detector (experiment); when its embedder fails the rules below run instead."""
    if det is not None:
        from mozuk.forge.embed import EmbedError
        try:
            return _mine_e9(source, msgs, det)
        except EmbedError:
            pass
    out = []
    for i, m in enumerate(msgs):
        role, nxt, prev = m["role"], (msgs[i + 1] if i + 1 < len(msgs) else None), (msgs[i - 1] if i else None)
        for sent, low in _sentences(m["text"], role):
            if not low or low.endswith("?") or _REJECT.search(low):
                continue
            mine_i = role == "user" and len(m["text"]) <= 800  # a long user message is a pasted report
            moved = _FROMTO.match(sent.lstrip("-*>#• "))
            if moved and moved[0].split()[0] == "I":
                moved = None  # the assistant narrating its own edit
            if (any(rx.search(low) for rx in _ACT) or _WE.search(low) or moved
                    or (role == "user" and (_RULE.match(low) or _PURPOSE.search(low)))
                    or (mine_i and (_I.search(low) or _DECIDED_I.search(low)))):
                out.append((m["line"], role, "high", sent[:300], around(m["text"], sent)))
            elif _SUGGEST.search(low):
                if source == "claude-ai" and role == "assistant" and not (nxt and nxt["role"] == "user" and _CONFIRM.match(nxt["text"])):
                    continue  # an assistant suggestion nobody confirmed
                out.append((m["line"], role, "medium", sent[:300], around(m["text"], sent)))
        if role == "user" and prev and prev["role"] == "assistant":
            for how, q in _approvals(m["text"], prev["text"]):
                out.append((m["line"], role, "high", f"{how}: {q}",
                            " ".join(f"[question] {q} [answer] {m['text']}".split())[:AROUND]))
    return out


def mine(conn, skip=(), det=None):
    """{id: row} for every decision in the index; the same decision twice in one document is one row. Documents in
    skip (the held-out excluded chats, such as an eval report chat) are never mined."""
    docs = {}
    for c in conn.execute("SELECT source, doc_id, project, archive_path, line, part, ts, role, text FROM chunk WHERE role NOT IN ('summary', 'note') "
                          "ORDER BY source, doc_id, line, part"):
        d = docs.setdefault((c["source"], c["doc_id"]), {"meta": c, "msgs": []})
        if d["msgs"] and d["msgs"][-1]["line"] == c["line"] and d["msgs"][-1]["role"] == c["role"]:
            d["msgs"][-1]["text"] += "\n\n" + c["text"]  # a long message is stored in parts
        else:
            d["msgs"].append({"line": c["line"], "role": c["role"], "text": c["text"], "ts": c["ts"], "path": c["archive_path"]})
    out = {}
    for (source, doc_id), d in docs.items():
        if doc_id in skip:
            continue
        by_line = {m["line"]: m for m in d["msgs"]}
        for line, speaker, conf, text, ctx in mine_doc(source, d["msgs"], det):
            i = _did(source, doc_id, speaker, text)
            m = by_line[line]
            out.setdefault(i, {"id": i, "source": source, "doc_id": doc_id, "project": d["meta"]["project"],
                               "archive_path": m["path"], "line": line, "ts": m["ts"], "speaker": speaker,
                               "confidence": conf, "text": text, "around": ctx})
    return out


# Rule files: Doan's own written rules are decisions already made, so they skip the review file and count as real.
_BULLET = re.compile(r"^\s*(?:[-*+]|\d{1,2}[.)])\s+(.*)")
_RULE_LINE = re.compile(r"^\s*(?:never|always|do not|don't)\b", re.I)
_MD = re.compile(r"\*\*|__|`|\[([^\]]*)\]\([^)]*\)")


def rule_files(cfg):
    """[(label, project, path)]: the global CLAUDE.md, the playbook's CLAUDE.md and its .claude/rules/*.md
    (mind.md and model-routing.md among them). Files that are missing are skipped."""
    from mozuk.forge.playbook import playbook_root
    root = playbook_root(cfg)
    glob = Path(cfg.get("history", {}).get("global_claude_md") or Path(cfg.get("claude_home", "~/.claude")) / "CLAUDE.md").expanduser()
    out = [("~/.claude/CLAUDE.md", "global", glob), ("claude-playbook/CLAUDE.md", "claude-playbook", root / "CLAUDE.md")]
    out += [(f"claude-playbook/.claude/rules/{p.name}", "claude-playbook", p)
            for p in sorted((root / ".claude" / "rules").glob("*.md"))]
    return [f for f in out if f[2].is_file()]


def _line_dates(path):
    """{line number: ISO date of the commit that last changed it}; the file's mtime when it is not in git."""
    import datetime
    import subprocess
    fallback = datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.timezone.utc).isoformat()
    try:
        out = subprocess.run(["git", "-C", str(path.parent), "blame", "--line-porcelain", "--", path.name],
                             capture_output=True, text=True, encoding="utf-8", timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return {}, fallback
    dates, when = {}, None
    for ln in out.splitlines():
        if ln.startswith("committer-time "):
            when = datetime.datetime.fromtimestamp(int(ln.split()[1]), datetime.timezone.utc).isoformat()
        elif re.match(r"^[0-9a-f]{40} \d+ \d+", ln):
            n = int(ln.split()[2])
        elif ln.startswith("\t") and when:
            dates[n] = when
    return dates, fallback


def mine_rules(files):
    """{id: row} for every bullet or never/always line in the rule files, cited as file:line and dated by the commit
    that last changed that line. Code blocks, front matter, headings and tables are skipped."""
    out = {}
    for label, project, path in files:
        dates, fallback = _line_dates(path)
        fence = front = False
        for n, raw in enumerate(path.read_text("utf-8", errors="replace").splitlines(), 1):
            if raw.strip() == "---" and (n == 1 or front):
                front = n == 1
                continue
            if front:
                continue
            if raw.lstrip().startswith("```"):
                fence = not fence
                continue
            m = _BULLET.match(raw)
            text = m[1] if m else raw if _RULE_LINE.match(raw) else ""
            text = " ".join(_MD.sub(lambda x: x[1] or "", text).split())
            if fence or len(text.split()) < 4:
                continue
            i = _did("rules", label, "rules", text)
            out.setdefault(i, {"id": i, "source": "rules", "doc_id": label, "project": project, "archive_path": label,
                               "line": n, "ts": dates.get(n, fallback), "speaker": "rules", "confidence": "high",
                               "text": text[:300], "around": text[:AROUND]})
    return out


def propose(rows, decided):
    """Older/newer pairs of real decisions in one project that share a topic (2+ words, half the shorter one),
    leaving out pairs already answered. rows are newest last."""
    real = [r for r in rows if r["real"] == "y"]
    out = []
    for j, b in enumerate(real):
        for a in real[:j]:
            pid = f"{a['id']}>{b['id']}"
            if pid in decided or a["project"] != b["project"] or a["ts"] >= b["ts"]:
                continue
            if _similar(_toks(a["text"]), _toks(b["text"])):
                out.append({"pair": pid, "older_date": a["ts"][:10], "older_text": a["text"],
                            "newer_date": b["ts"][:10], "newer_text": b["text"], "supersede": ""})
    return out


def sync(cfg):
    """Mine, read both CSV files, apply the y answers, propose new pairs, rewrite both files. Counts only."""
    d = cfg["data_dir"]
    conn = open_db(d)
    try:
        from mozuk import heldout
        found = mine(conn, heldout.excluded(d), detector(cfg))
        from mozuk.history import history_config
        rules = mine_rules(rule_files(cfg)) if history_config(cfg)["sources"]["rules"] else {}
        found.update(rules)
        old = _read(review_path(d), "id")
        verdict = {i: _yn(r.get("real")) for i, r in old.items()} | {i: "y" for i in rules}
        advice = {i: _yn(r.get("suggested")) for i, r in old.items()}  # Claude's pre-mark: kept, never counted
        conn.execute("DELETE FROM decision")
        conn.executemany("INSERT INTO decision(id,source,doc_id,project,archive_path,line,ts,speaker,confidence,text,"
                         "real,valid_from) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         [(r["id"], r["source"], r["doc_id"], r["project"], r["archive_path"], r["line"], r["ts"],
                           r["speaker"], r["confidence"], r["text"], verdict.get(i) or None, r["ts"])
                          for i, r in found.items()])
        rows = [dict(r) for r in conn.execute("SELECT * FROM decision ORDER BY ts, line, id")]
        by_id = {r["id"]: r for r in rows}
        pairs = {p: r for p, r in _read(pairs_path(d), "pair").items()
                 if all(x in by_id for x in p.split(">"))}  # a pair whose decision left the index goes too
        applied = 0
        for p, r in sorted(pairs.items(), key=lambda kv: by_id[kv[0].split(">")[1]]["ts"]):
            old, new = (by_id[x] for x in p.split(">"))
            if _yn(r.get("supersede")) == "y" and old["real"] == new["real"] == "y":
                conn.execute("UPDATE decision SET valid_to=?, superseded_by=? WHERE id=?", (new["valid_from"], new["id"], old["id"]))
                applied += 1
        conn.commit()
        decided = {p for p, r in pairs.items() if _yn(r.get("supersede"))}
        pending_pairs = [r for p, r in pairs.items() if p not in decided]
        mined = [r for r in rows if r["source"] != "rules"]  # rule lines are never reviewed or paired
        new_pairs = propose(mined, set(pairs))
        _write(pairs_path(d), PAIR_COLS, [*pairs.values(), *new_pairs])
        _write(review_path(d), REVIEW_COLS,
               [{"id": r["id"], "source": r["source"], "date": r["ts"][:10], "title": r["project"],
                 "speaker": r["speaker"], "confidence": r["confidence"], "around": found[r["id"]]["around"],
                 "suggested": advice.get(r["id"], ""), "real": r["real"] or ""} for r in mined])
        by_source = {}
        for r in rows:
            by_source[r["source"]] = by_source.get(r["source"], 0) + 1
        return {"decisions": len(rows), **{f"from_{k}": v for k, v in sorted(by_source.items())},
                "real": sum(r["real"] == "y" for r in rows), "not_real": sum(r["real"] == "n" for r in rows),
                "to_review": sum(not r["real"] for r in rows), "superseded": applied,
                "pairs_to_review": len(pending_pairs) + len(new_pairs)}
    finally:
        conn.close()


def pending(data_dir):
    """(decisions without a y/n, pairs without a y/n) from the local files; (0, 0) when none exist."""
    rev = [r for r in _read(review_path(data_dir), "id").values() if not _yn(r.get("real"))]
    prs = [r for r in _read(pairs_path(data_dir), "pair").values() if not _yn(r.get("supersede"))]
    return len(rev), len(prs)


def follow_lines(n_rev, n_pairs):
    """Monthly report lines: numbers only, the lists stay in the local files."""
    if not (n_rev or n_pairs):
        return []
    return [f"decisions waiting for y or n: {n_rev}", f"supersede pairs waiting for y or n: {n_pairs}"]


def query(cfg, topic, project=None, include_history=False, skip=None):
    """Real decision rows naming the topic, newest first. Superseded rows only with include_history. Rows from the
    caller's own session are skipped (skip=None: history_index.own_docs)."""
    terms = hi.topic_terms(topic) or [w for w in topic.lower().split() if w]
    key = [" ".join(terms)] if 2 <= len(terms) <= 3 else terms
    conn = open_db(cfg["data_dir"])
    try:
        own = hi.own_docs(conn) if skip is None else set(skip)
        sql = "SELECT * FROM decision WHERE real='y'" + ("" if include_history else " AND superseded_by IS NULL") + \
              (" AND project LIKE ?" if project else "") + " ORDER BY ts DESC, line DESC, id"
        rows = [dict(r) for r in conn.execute(sql, [f"%{project}%"] if project else []) if r["doc_id"] not in own]
        for r in rows:  # a superseded row carries the row that replaced it, shown inline
            if r["superseded_by"]:
                b = conn.execute("SELECT id, ts, speaker, text FROM decision WHERE id=?", (r["superseded_by"],)).fetchone()
                r["by"] = dict(b) if b else None
    finally:
        conn.close()
    need = max(1, len(key) - len(key) // 3)
    hits = [r for r in rows if sum(hi._names(r["text"], t) for t in key) >= need]
    if not hits and key != terms:  # the phrase is absent: fall back to the words
        need = max(1, len(terms) - len(terms) // 3)
        hits = [r for r in rows if sum(hi._names(r["text"], t) for t in terms) >= need]
    return hits


def _restated(rows, terms):
    """{id: (label, first row)}: among rows still in force with the same stance on the topic, the earliest is the
    decision and later ones only reconfirm it."""
    first, out = {}, {}
    for r in sorted((r for r in rows if not r["superseded_by"]), key=lambda r: (r["ts"], r["line"], r["id"])):
        s = hi.stance(r["text"], terms) if terms else ""
        if not s:
            continue
        if s in first:
            out[r["id"]] = ("reconfirmed", first[s])
        else:
            first[s] = r
            out[r["id"]] = ("decided", r)
    return out


def format_rows(rows, budget=hi.HIT_TOKENS, topic=""):
    out = ["from approved decision rows (judged real), newest first"]
    used = hi._tokens(out[0])
    labels = _restated(rows, hi.topic_terms(topic) or topic.lower().split())
    for r in rows[:hi.MAX_HITS]:
        by = r.get("by")
        if r["superseded_by"]:
            state = (f" SUPERSEDED on {r['valid_to'][:10]} by: \"{by['text'][:200]}\" ({by['ts'][:10]}, {by['speaker']}, "
                     f"id={by['id']})" if by else f" SUPERSEDED on {r['valid_to'][:10]} by id={r['superseded_by']}")
        elif r["id"] in labels:
            lab, f = labels[r["id"]]
            state = " DECIDED" if lab == "decided" else f" reconfirmed (decided {f['ts'][:10]}, id={f['id']})"
        else:
            state = ""
        block = f"{r['ts'][:10]} {r['source']} {r['project']} {r['archive_path']}:{r['line']} {r['speaker']}{state}\n  {r['text']}"
        if used + hi._tokens(block) > budget:
            break
        out.append(block)
        used += hi._tokens(block)
    return "\n".join(out)


def forgotten(cfg, n=3, days=30, now=None):
    """The n oldest decisions still in force (not superseded, not judged n) that no chunk of the last `days` days names
    (at least half of the decision's topic words). Rows of the last sync; local output only."""
    cutoff = ((now or datetime.datetime.now(datetime.timezone.utc)) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    conn = open_db(cfg["data_dir"])
    try:
        rows = conn.execute("SELECT * FROM decision WHERE superseded_by IS NULL AND COALESCE(real,'')!='n' "
                            "ORDER BY ts, line, id").fetchall()
        recent = [r[0].lower() for r in conn.execute("SELECT text FROM chunk WHERE ts >= ?", (cutoff,))]
    finally:
        conn.close()
    out = []
    for r in rows:
        terms = hi.topic_terms(r["text"])
        if not any(sum(t in c for t in terms) >= (len(terms) + 1) // 2 for c in recent):
            out.append(r)
            if len(out) == n:
                break
    return out


def run_cli(cfg):
    for k, v in sync(cfg).items():
        print(f"{k}={v}")
    print(f"review files (local only): {review_path(cfg['data_dir'])} and {pairs_path(cfg['data_dir']).name}")
    return 0
