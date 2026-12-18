"""ChatGPT data export (zip only): conversations.json or sharded conversations-NNN.json. Each conversation holds a
message tree ("mapping"); the active branch (current_node up to the root) is archived in order. Zip members are read
in memory, never extracted, and their names are never printed."""
import datetime
import json
import zipfile

from mozuk.claude_ai import MAX_MEMBER, MAX_MEMBERS, MAX_TOTAL, Refused, _key
from mozuk.importers.base import record

SOURCE = "chatgpt"
ROLE = {"user": "human", "assistant": "assistant"}


def _iso(t):
    try:
        return datetime.datetime.fromtimestamp(float(t), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _text(content):
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return ""
    return "\n\n".join(p for p in parts if isinstance(p, str) and p.strip())  # image and file parts are dicts: skipped


def _branch(mapping, leaf):
    """Node ids from the root to the leaf; stops on a missing node or a loop."""
    out, seen = [], set()
    while isinstance(leaf, str) and leaf in mapping and leaf not in seen:
        seen.add(leaf)
        out.append(leaf)
        leaf = (mapping[leaf] or {}).get("parent")
    return out[::-1]


def _members(path, budget):
    with zipfile.ZipFile(path) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        budget[0] -= sum(i.file_size for i in infos)
        if len(infos) > MAX_MEMBERS or max((i.file_size for i in infos), default=0) > MAX_MEMBER or budget[0] < 0:
            raise Refused("zip is too large when uncompressed")
        if z.testzip() is not None:
            raise Refused("zip is corrupt (checksum mismatch)")
        for i in infos:
            base = i.filename.rsplit("/", 1)[-1].lower()
            if base.startswith("conversations") and base.endswith(".json"):
                yield json.loads(z.read(i).decode("utf-8-sig"))


def collect(paths):
    def run(sink):
        budget, found, names = [MAX_TOTAL], False, set()
        for path in paths:
            for data in _members(path, budget):
                for conv in data if isinstance(data, list) else [data]:
                    mapping = conv.get("mapping") if isinstance(conv, dict) else None
                    if not isinstance(mapping, dict):
                        sink.skipped += 1
                        if isinstance(conv, dict):
                            names.update(str(k) for k in conv)
                        continue
                    found = True
                    cid = conv.get("conversation_id") or conv.get("id") or _key(conv.get("create_time"), conv.get("title"))
                    title = conv.get("title") if isinstance(conv.get("title"), str) else ""
                    for node in _branch(mapping, conv.get("current_node")):
                        msg = (mapping[node] or {}).get("message") or {}
                        role = ROLE.get((msg.get("author") or {}).get("role"))
                        text = _text(msg.get("content")).strip()
                        if not role or not text:
                            sink.skipped += 1
                            continue
                        sink.add(_key(SOURCE, cid, node), record(SOURCE, str(cid), title, role, text,
                                                                 _iso(msg.get("create_time"))))
        if not found:
            raise Refused("no conversations found; top-level JSON keys: " + (ascii(sorted(names)[:50]) if names else "none"))
    return run
