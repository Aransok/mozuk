# SPDX-License-Identifier: AGPL-3.0-or-later
"""Secret scrubber: replaces secrets with [SECRET:<type>:<hash8>].

Only counts per type leave this module; matched values are never logged."""
import contextvars
import re
import time
import tomllib
from collections import Counter
from functools import lru_cache
from importlib.resources import files
from pathlib import Path

_CFG = tomllib.loads(files(__package__).joinpath("rules.toml").read_text(encoding="utf-8"))
RULES = [(r["id"], re.compile(r["regex"]), r.get("group", 0),
          re.compile(r["placeholder"]) if "placeholder" in r else None) for r in _CFG["rule"]]
_CODE = {r["id"]: re.compile(r["code"]) for r in _CFG["rule"] if "code" in r}
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*[=:][ \t]*")  # DB_PASSWORD=value or DB_PASSWORD: value
BINARY_SUFFIXES = {".png", ".pdf"}
_MARKER = re.compile(r"\[SECRET:[a-z-]+:[0-9a-f]{8}\]")  # a value that is exactly a marker is already scrubbed
_SINK = contextvars.ContextVar("mozuk_scrub_sink", default=None)  # secret pointers (0.3): set only by capture()


class capture:
    """`with capture(sink):` calls sink(rule, hash8, value, text, start) for each value replaced. The sink must only
    remember: no I/O inside the scrub (the keyring write happens after, in Collector.flush)."""

    def __init__(self, sink):
        self.sink = sink

    def __enter__(self):
        self.token = _SINK.set(self.sink)  # this thread or task only: a scrub elsewhere is never captured
        return self.sink

    def __exit__(self, *exc):
        _SINK.reset(self.token)


def marker(type_: str, value: str) -> str:
    """Keyed since 2026-12-14 (mozuk.markers): HMAC-SHA256 with the local marker key, or 00000000 with no key.
    Never the plain hash of the value, which let a short password be guessed offline."""
    from mozuk.markers import marker_hash
    return f"[SEC" f"RET:{type_}:{marker_hash(value)}]"  # split: a secret scanner reads the literal as a key


# No single regex call sees more than WINDOW characters (except to finish one very long match). Windows overlap by
# more than the longest bounded secret (a private key, ~20k), so a secret on a border is whole in the next window.
WINDOW = 50_000
OVERLAP = 21_000


class ScrubTimeout(Exception):
    """Scrubbing went over its time budget; the caller must drop the text, never store it half scrubbed."""


def _check(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise ScrubTimeout


def _finditer(rx, text, deadline):
    """rx.finditer(text), one window at a time. The budget is checked between calls."""
    size, step, done = len(text), WINDOW - OVERLAP, 0
    for pos in range(0, max(size, 1), step):
        end = min(pos + WINDOW, size)
        _check(deadline)
        for m in rx.finditer(text, max(pos, done), end):
            if end < size and m.start() >= pos + step:
                break  # the next window sees this one with room to spare
            start, reach = m.start(), end
            while m.end() == reach < size:  # cut off by the window: match again with more room
                reach = min(size, start + 2 * (reach - start))
                _check(deadline)
                m = rx.match(text, start, reach)
            done = m.end()
            yield m
        if end == size:
            return


# Structural id fields: their values link transcripts (parent/child, tool_use/tool_result,
# sessions) and are never secrets, so a rule must not rewrite them. A value that still
# trips a secret rule is scrubbed anyway: safety beats linking.
ID_FIELDS = (
    "uuid", "parentUuid", "leafUuid", "sourceToolAssistantUUID", "sessionId", "session_id",
    "promptId", "requestId", "agentId", "toolUseId", "toolUseID", "tool_use_id",
    "parent_tool_use_id", "sourceToolUseID", "messageId", "id", "turnKey",
    "turnAttributionKey", "shapeHash", "hash", "requestDigest",
)
_ID_VALUE = re.compile(
    r'(?P<pre>\\?"(?:' + "|".join(ID_FIELDS) + r')\\?"\s*:\s*\\?")(?P<val>[A-Za-z0-9_.:\-]{6,128})(?=\\?")')


@lru_cache(maxsize=65536)
def _is_clean(val: str) -> bool:
    return _scrub(val)[0] == val


def scrub_text(text: str, budget: float | None = None) -> tuple[str, dict[str, int]]:
    """budget: seconds this text may take; over it, raises ScrubTimeout."""
    deadline = None if budget is None else time.monotonic() + budget
    if "\x00" in text:
        return _scrub(text, deadline)
    kept = []

    def protect(m):
        val = m.group("val")
        if not _is_clean(val):
            return m.group(0)
        kept.append(val)
        return m.group("pre") + f"<\x00{len(kept) - 1}\x00>"  # leading "<" is a generic-rule placeholder

    out, counts = _scrub(_ID_VALUE.sub(protect, text), deadline)
    for i, val in enumerate(kept):
        out = out.replace(f"<\x00{i}\x00>", val)
    return out, counts


def _is_code(rid, m, grp) -> bool:
    """The value is a call or expression, not a secret: never in quotes, never in a .env line."""
    if rid not in _CODE or not _CODE[rid].match(m.group(grp)):
        return False
    before = m.string[m.start():m.start(grp)]
    return before[-1:] not in ("'", '"') and not _ENV_NAME.fullmatch(before)


def _scrub(text: str, deadline=None) -> tuple[str, dict[str, int]]:
    counts = Counter()
    for rid, rx, grp, placeholder in RULES:
        parts, last = [], 0
        for m in _finditer(rx, text, deadline):
            value = m.group(grp)
            if _MARKER.fullmatch(value) or placeholder and placeholder.match(value) or _is_code(rid, m, grp):
                continue
            counts[rid] += 1
            mk = marker(rid, value)
            sink = _SINK.get()
            if sink is not None:
                try:
                    sink(rid, mk[-9:-1], value, text, m.start(grp))
                except Exception:  # noqa: BLE001 - capture is optional, the scrub is not
                    pass
            parts += [text[last:m.start(grp)], mk]
            last = m.end(grp)
        if parts:
            text = "".join(parts) + text[last:]
    return text, dict(counts)


def scrub_file(path) -> dict[str, int]:
    """Scrub a text file in place. Binary or non-UTF-8 files are left untouched."""
    path = Path(path)
    if path.suffix.lower() in BINARY_SUFFIXES:
        return {"_skipped_binary": 1}
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"_skipped_binary": 1}
    out, counts = scrub_text(text)
    if counts:
        path.write_bytes(out.encode("utf-8"))
    return counts
