# SPDX-License-Identifier: AGPL-3.0-or-later
"""Secret pointers (0.3, spec: specs/secret-pointers.md). Off by default: `[secrets] enabled = true`.

With the flag on, a value the scrubber replaces is also parked once in the OS keyring as `mozuk-pending/<id>`
(id = the marker's 8 hex). `mozuk secrets review` (terminal only) keeps it under a name, ignores it or deletes it.
A kept secret shows to Claude as a pointer label instead of its marker; the value never does.

Hard rules (R12, R13): there is no command that returns a value, and nothing in this package ever reads a value back
from any store. Queue, labels and the never-again list hold hashes and metadata only.
"""
import datetime
import json
import os
import re
import sys
from pathlib import Path

SERVICE = "mozuk-pending"
EXPIRE_DAYS = 14
WARN_DAYS = 10
_ID = re.compile(r"^[0-9a-f]{8}(-[0-9]+)?$")
NO_KEY = "00000000"  # markers made with no marker key all share this: never captured, never labelled
_NAME_BEFORE = re.compile(r"""([A-Za-z_][A-Za-z0-9_.-]{1,63})\\?["']?\s*[:=]\s*\\?["']?\s*$""")  # also JSON-escaped


def config(cfg):
    return {"enabled": bool(cfg.get("secrets", {}).get("enabled", False))}


def folder(data_dir):
    return Path(data_dir) / "secrets"


def _now(now=None):
    return now or datetime.datetime.now(datetime.timezone.utc)


# ---------------------------------------------------------------- state files (hashes and metadata, never values)

def _load(data_dir, name, default):
    try:
        return json.loads((folder(data_dir) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(data_dir, name, obj):
    d = folder(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, d / name)


def _valid_rows(rows, label=False):
    """Only rows with a real id and plain fields: a hand-edited or injected file cannot smuggle text to Claude."""
    if not isinstance(rows, dict):
        return {}
    out = {}
    for k, v in rows.items():
        if not (isinstance(k, str) and _ID.match(k) and isinstance(v, dict)):
            continue
        if label and not (_NAME_OK.match(str(v.get("name", ""))) and _PROJECT_OK.match(str(v.get("project", "")))):
            continue
        out[k] = v
    return out


_PROJECT_OK = re.compile(r"^[^\x00-\x1f<>\[\]]{0,200}$")


def queue(data_dir):
    """{id: {rule, project, name, first_seen, expires, collision}} of pending secrets."""
    return _valid_rows(_load(data_dir, "queue.json", {}))


def labels(data_dir):
    """{id: {name, project, entry, kept}} of kept secrets. Rows that fail the checks are ignored."""
    return _valid_rows(_load(data_dir, "labels.json", {}), label=True)


def never(data_dir):
    return set(_load(data_dir, "never.json", []))


# ---------------------------------------------------------------- the keyring, write and delete only (R13)

MAX_VALUE = 1200  # Windows Credential Manager caps a secret at 2,560 bytes of UTF-16; longer values are not parked


class TooLong(ValueError):
    pass


def entry_name(entry):
    """One keyring service per secret, "mozuk-pending/<id>": on Windows that is exactly the name Credential Manager
    shows, and no write ever touches (or reads back) another entry."""
    return f"{SERVICE}/{entry}"


class Backend:
    """The OS keyring through `keyring`. Only set and delete: this class has no way to read a value."""

    def __init__(self, kr=None):
        if kr is None:
            import keyring as kr
        self._kr = kr

    def put(self, entry, value):
        if len(value) > MAX_VALUE:
            raise TooLong
        self._kr.set_password(entry_name(entry), "mozuk", value)

    def drop(self, entry):
        try:
            self._kr.delete_password(entry_name(entry), "mozuk")
        except Exception:  # noqa: BLE001 - already gone, or the backend refuses: the queue row goes either way
            pass


def label_text(row, entry_id):
    return f"[secret: {row['project']}/{row['name']} in OS keyring, entry {entry_name(entry_id)}]"


# ---------------------------------------------------------------- capture (called by the archive, after scrubbing)

class Collector:
    """Gathers (rule, id, value, name guess) while the scrubber runs. Values live only in this object, in memory,
    until flush() hands each new one to the keyring once."""

    def __init__(self):
        self.project = ""
        self.found = {}  # id -> (rule, value, name, project)
        self.collisions = 0

    def __call__(self, rule, mhash, value, text, start):
        if mhash == NO_KEY:
            return
        m = _NAME_BEFORE.search(text[max(0, start - 80):start])
        name = m.group(1) if m else rule
        if name != rule and check_name(name):  # the text before a value can be another secret: never store it
            name = rule
        seen = self.found.get(mhash)
        if seen is None:
            self.found[mhash] = (rule, value, name, self.project)
        elif seen[1] != value:  # two values, one 8-hex id: kept apart, flagged in review
            n = 2
            while f"{mhash}-{n}" in self.found and self.found[f"{mhash}-{n}"][1] != value:
                n += 1
            if f"{mhash}-{n}" not in self.found:
                self.found[f"{mhash}-{n}"] = (rule, value, name, self.project)
                self.collisions += 1

    def flush(self, data_dir, backend=None, now=None):
        """Park each value not seen before in the keyring and queue it. Never raises; returns the number queued."""
        try:
            q, lab, nev = queue(data_dir), labels(data_dir), never(data_dir)
            new = {k: v for k, v in self.found.items() if k not in q and k not in lab and k.split("-")[0] not in nev}
            if not new:
                return 0
            backend = backend or Backend()
            t = _now(now)
            added = 0
            for mid, (rule, value, name, project) in sorted(new.items()):
                row = {"rule": rule, "project": project or "", "name": name, "first_seen": t.isoformat(timespec="seconds"),
                       "expires": (t + datetime.timedelta(hours=1)).isoformat(timespec="seconds"), "state": "writing",
                       "collision": "-" in mid or any(k.startswith(mid + "-") for k in new)}
                q[mid] = row
                _save(data_dir, "queue.json", q)  # the row exists before the value does: a crash is swept, not lost
                try:
                    backend.put(mid, value)
                except TooLong:  # one long value (a private key) never stops the others
                    del q[mid]
                    _save(data_dir, "queue.json", q)
                    print(f"mozuk: secrets: a {rule} value is too long for the OS keyring; marker kept", file=sys.stderr)
                    continue
                except Exception as e:  # noqa: BLE001 - locked or missing keyring: the marker stays, nothing queued
                    del q[mid]
                    _save(data_dir, "queue.json", q)
                    print(f"mozuk: secrets: keyring unavailable ({type(e).__name__}); marker kept", file=sys.stderr)
                    break
                row.pop("state")
                row["expires"] = (t + datetime.timedelta(days=EXPIRE_DAYS)).isoformat(timespec="seconds")
                added += 1
            if added:
                _save(data_dir, "queue.json", q)
            return added
        except Exception as e:  # noqa: BLE001 - capture never breaks the archive
            print(f"mozuk: secrets: capture warning: {type(e).__name__}", file=sys.stderr)
            return 0
        finally:
            self.found.clear()


def collector_for(cfg, data_dir):
    """A Collector when the flag is on in this cfg, the archive writes into cfg's own data folder, and that folder is
    not a demo folder. Else None."""
    try:
        if not config(cfg)["enabled"]:
            return None
        d = Path(data_dir).resolve()
        if d != Path(cfg["data_dir"]).resolve() or (d.parent / ".mozuk-demo").exists():
            return None
        return Collector()
    except Exception:  # noqa: BLE001
        return None


def collector_if_enabled(cfg=None):
    try:
        if cfg is None:
            from mozuk.config import load_config
            cfg = load_config()
        return Collector() if config(cfg)["enabled"] else None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- expiry, review actions, purge

def sweep(data_dir, backend=None, now=None):
    """Delete pending entries older than 14 days from the keyring and the queue. Returns the number removed."""
    q = queue(data_dir)
    t = _now(now)
    old = [k for k, v in q.items() if datetime.datetime.fromisoformat(v["expires"]) <= t]
    if not old:
        return 0
    backend = backend or Backend()
    for k in old:
        backend.drop(k)
        del q[k]
    _save(data_dir, "queue.json", q)
    return len(old)


_NAME_OK = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def check_name(name):
    """None if the name can be a label, else why not (R9)."""
    from mozuk.scrub import scrub_text
    if not _NAME_OK.match(name or ""):
        return "use 1 to 64 letters, digits, _ . -"
    if scrub_text(name)[0] != name:
        return "that looks like a secret itself"
    return None


def keep(data_dir, mid, name, now=None):
    """Label a pending secret. The keyring entry is not touched (no get, no set, no delete: R6)."""
    err = check_name(name)
    if err:
        raise ValueError(err)
    q, lab = queue(data_dir), labels(data_dir)
    row = q[mid]
    if row.get("collision"):
        raise ValueError("two different values share this id; a label would point at the wrong one")
    lab[mid] = {"name": name, "project": row["project"], "entry": entry_name(mid), "rule": row["rule"],
                "kept": _now(now).isoformat(timespec="seconds")}
    _save(data_dir, "labels.json", lab)  # label first: a failed write leaves the entry pending
    del q[mid]
    _save(data_dir, "queue.json", q)


def ignore(data_dir, mid, backend=None, forever=False):
    q = queue(data_dir)
    (backend or Backend()).drop(mid)
    q.pop(mid, None)
    _save(data_dir, "queue.json", q)
    if forever:
        nev = never(data_dir)
        nev.add(mid.split("-")[0])
        _save(data_dir, "never.json", sorted(nev))


def purge_pending(data_dir, backend=None):
    """Uninstall --purge: drop every pending entry; kept ones are only listed (R10). Returns (removed, kept rows)."""
    q = queue(data_dir)
    if q and backend is None:
        backend = Backend()
    for k in list(q):
        backend.drop(k)
    if q:
        _save(data_dir, "queue.json", {})
    return len(q), [label_text(v, k) for k, v in sorted(labels(data_dir).items())]


def counts(data_dir, now=None):
    q, t = queue(data_dir), _now(now)
    ages = [(t - datetime.datetime.fromisoformat(v["first_seen"])).days for v in q.values()]
    return {"pending": len(q), "kept": len(labels(data_dir)), "oldest_days": max(ages) if ages else 0}


# ---------------------------------------------------------------- output: markers of kept secrets become labels (R7)

_MARK = re.compile(r"\[SECRET:([a-z-]+):([0-9a-f]{8})\]")
_cache = {"key": None, "labels": {}}


def apply_labels(text, cfg=None):
    """Swap the marker of each kept secret for its pointer label. A no-op with the flag off or nothing kept."""
    if not text or "[SECRET:" not in text:
        return text
    try:
        if cfg is None:
            from mozuk.config import load_config
            cfg = load_config()
        if not config(cfg)["enabled"]:
            return text
        p = folder(cfg["data_dir"]) / "labels.json"
        st = p.stat() if p.is_file() else None
        key = (str(p), st.st_mtime_ns, st.st_size) if st else None
        if key != _cache["key"]:
            _cache["key"], _cache["labels"] = key, labels(cfg["data_dir"]) if st else {}
        lab = _cache["labels"]
        if not lab:
            return text
        return _MARK.sub(lambda m: label_text(lab[m.group(2)], m.group(2)) if m.group(2) in lab else m.group(0), text)
    except Exception:  # noqa: BLE001 - a label is a nicety; the marker is always safe to show
        return text
