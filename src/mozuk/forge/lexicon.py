# SPDX-License-Identifier: AGPL-3.0-or-later
"""Frustration lexicon and scorer (specs/frustration.md R1 to R3).

All words live in lexicon.toml; config ([[forge.lexicon]]) adds or overrides entries. score() is pure.
"""
import re
import tomllib
from pathlib import Path

from mozuk.config import load_config
from mozuk.forge.parse import _compile

KINDS = ("reject", "annoy", "swear", "insult")
AIM_WINDOW = 4  # words either side of an insult, same sentence
BARE_EXTRA_WORDS = 2  # words allowed next to a "wtf" for it to count as bare
NEAR_WORDS = 5  # a swear word at most this far from a word for the work is about the work
LONG_BLOCK = 8  # consecutive non-blank lines that make a pasted block

_FENCE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.S)
_LOG_LINE = re.compile(
    r"^(?: {4}|\t|\s*>)"                                       # indented code, quoted line
    r"|^\s*(?:Traceback \(most recent|File \"|at \S+ ?\(|at \S+:\d+|\$ |PS [A-Z]:|E  |FAILED |npm ERR)"
    r"|^\s*\[?\d{4}-\d\d-\d\d[ T]\d\d:\d\d"                    # timestamped log line
    r"|^\s*\[?(?:ERROR|WARN|WARNING|INFO|DEBUG|FATAL)\b"
    r"|^\s*[\w.]*(?:Error|Exception|Warning|error|warning)(?:\[\w+\])?:"
    r"|^\s*\S+\.\w+:\d+:")
_WORD = re.compile(r"[\w']+")


def _word_list(words):
    return [rx for _, rx in _compile({"": words})]


def load_lexicon(cfg=None, data_dir=None):
    """data_dir: apply the calibration marks stored there (R9); without it the lexicon is as written."""
    cfg = cfg if cfg is not None else load_config()
    data = tomllib.loads((Path(__file__).parent / "lexicon.toml").read_text("utf-8"))
    entries = {}
    for e in [*data["entry"], *cfg.get("forge", {}).get("lexicon", [])]:
        pattern = str(e.get("pattern", "")).strip().lower()
        if not pattern.lstrip("^") or e.get("kind") not in KINDS or e.get("severity") not in range(1, 11):
            raise ValueError(f"bad lexicon entry {pattern!r}: need pattern, kind in {KINDS}, severity 1 to 10")
        entries[pattern] = {**e, "pattern": pattern, "rx": _word_list([pattern])[0]}
    entries = list(entries.values())
    if data_dir is not None:
        from mozuk.forge import calibrate  # calibrate imports this module
        entries = calibrate.apply(entries, calibrate.marks(data_dir))
    return {"entries": entries, "claude": set(data["claude_words"]),
            "praise": _word_list(data["praise_words"]), "target": _word_list(data["target_words"])}


def scorable(text):
    """The text the user wrote: no code blocks, quoted lines or pasted logs."""
    text = _FENCE.sub("\n", text.replace("\u2019", "'").replace("\r", ""))
    out, run = [], []
    for ln in [*text.split("\n"), ""]:
        if ln.strip():
            run.append(ln)
            continue
        # shortcut: of a long block only the lead-in line is kept; refine if check-in marks show lost complaints
        out += [x for x in (run[:1] if len(run) >= LONG_BLOCK else run) if not _LOG_LINE.search(x)]
        run = []
    return re.sub(r"[ \t]+", " ", "\n".join(out)).strip()


def _hits(low, lex):
    return [(e, m) for e in lex["entries"] if (m := e["rx"].search(low))]


def _aimed(low, lex):
    for e in lex["entries"]:
        if e["kind"] != "insult":
            continue
        for sentence in re.split(r"[.!?\n]+", low):
            for m in e["rx"].finditer(sentence):
                near = _WORD.findall(sentence[:m.start()])[-AIM_WINDOW:] + _WORD.findall(m[0]) \
                    + _WORD.findall(sentence[m.end():])[:AIM_WINDOW]
                if lex["claude"].intersection(near):
                    return True
    return False


def _close(low, hits, lex):
    """A swear word that shares a sentence with a complaint word, or sits near a word for the work (R14)."""
    for sentence in re.split(r"[.!?\n]+", low):
        kinds = {e["kind"] for e, _ in _hits(sentence, lex)}
        if "swear" in kinds and kinds & {"reject", "annoy"}:
            return True
    at = lambda m: len(_WORD.findall(low[:m.start()]))  # noqa: E731
    targets = [at(m) for rx in lex["target"] if (m := rx.search(low))]
    return any(abs(at(m) - t) <= NEAR_WORDS for e, m in hits if e["kind"] == "swear" for t in targets)


def _bare_insult(low, hits):
    """An insult with next to nothing around it ("idiot"): nothing else it could be about."""
    words = len(_WORD.findall(low))
    return any(e["kind"] == "insult" and words - len(_WORD.findall(m[0])) <= BARE_EXTRA_WORDS for e, m in hits)


def bare_short(text, lex):
    """A "wtf" (an entry marked bare) with next to nothing around it."""
    low = scorable(text).lower()
    words = len(_WORD.findall(low))
    return any(e.get("bare") and words - len(_WORD.findall(m[0])) <= BARE_EXTRA_WORDS for e, m in _hits(low, lex))


def score(text, earlier_corrections=(), lex=None, after_action=False):
    """(score 0..10, reasons). earlier_corrections: texts of the session's earlier corrections, oldest first.
    after_action: the assistant used a tool in the turn right before this message.
    The reason "unclear" marks a case the lexicon cannot settle alone."""
    lex = lex or load_lexicon()
    clean = scorable(text)
    low = clean.lower()
    hits = _hits(low, lex)
    kinds = {e["kind"] for e, _ in hits}
    total = max((e["severity"] for e, _ in hits), default=0)
    reasons = [f"{e['kind']}:{e['pattern']}={e['severity']}" for e, _ in hits]
    # shortcut: acronyms count as caps words; require lower-case context if check-in marks show false hits
    caps = sum(w.isupper() for w in re.findall(r"[^\W\d_]{2,}", clean)) >= 3
    bang = "!!!" in clean
    patterns = {e["pattern"] for e, _ in hits}
    repeats = min(2, sum(bool(patterns & {e["pattern"] for e, _ in _hits(scorable(t).lower(), lex)})
                         for t in earlier_corrections)) if patterns else 0
    for add, name in ((int(caps), "caps"), (int(bang), "exclaim"), (repeats, "repeat")):
        if add:
            total += add
            reasons.append(f"{name}+{add}")
    total = min(total, 10)
    aimed = "insult" in kinds and _aimed(low, lex)
    about = any(rx.search(low) for rx in lex["target"]) or lex["claude"].intersection(_WORD.findall(low))
    praised = any(rx.search(low) for rx in lex["praise"])
    alone = not praised and any(e.get("judgment") == "noun"
                                and len(_WORD.findall(low)) <= len(_WORD.findall(m[0])) + 2 for e, m in hits)
    judged = alone or not praised and any(e.get("judgment") and any(rx.search(low) for rx in lex["target"])
                                          for e, _ in hits)
    complaint = bool(kinds & {"reject", "annoy"}) or judged
    swear_only = kinds == {"swear"} and not judged
    praise = swear_only and praised
    wtf = swear_only and not praise and after_action and bare_short(text, lex)
    if aimed:
        total = 10
    elif wtf or ("swear" in kinds and complaint):
        total = min(max(total, 7), 9)
        reasons += ["bare:after-action"] if wtf else ["judgment"] if judged else []
    elif swear_only and total > 3:
        total = 3
        reasons.append("cap:praise" if praise else "cap:no-complaint")
    elif total > 9:
        total = 9
        reasons.append("cap:not-aimed")
    if total > 6 and not aimed:
        if "insult" in kinds and "swear" not in kinds and not _bare_insult(low, hits):
            total = 6
            reasons.append("cap:unaimed")
        elif "insult" not in kinds and not (wtf or alone or _close(low, hits, lex)):
            total = 6
            reasons.append("cap:far")
    if ("insult" in kinds and not aimed) or (swear_only and not praise and not wtf and not about) \
            or (not hits and (caps or bang)):
        reasons.append("unclear")
    return total, reasons
