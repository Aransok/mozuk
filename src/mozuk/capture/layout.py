# SPDX-License-Identifier: AGPL-3.0-or-later
"""The capture extension's layout report: "ok" when claude.ai replies are read, "broken" when a reply selector matches
nothing. It holds only the state, the selector name, the file to fix and the date. Never chat text."""
import json
from datetime import datetime, timezone

from mozuk import capture

STATES = ("ok", "broken")
SELECTOR = "assistantText"  # the selector name in extension/selectors.js
FILE = "selectors.js"


def path(data_dir):
    return capture.state_dir(data_dir) / "layout.json"


def save(cfg, obj):
    """obj is already validated: {"state", "selector", "file"}. Writes the record in one step."""
    rec = {"state": obj["state"], "selector": obj["selector"], "file": obj["file"],
           "date": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
    p = path(cfg["data_dir"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec), encoding="utf-8")
    tmp.replace(p)
    return {"ok": True}


def read(cfg):
    """The last record, or None when there is none or it is not one we wrote."""
    try:
        rec = json.loads(path(cfg["data_dir"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("state") in STATES else None


API_REASONS = ("http", "timeout", "shape")  # why the extension fell back to reading the page alone


def api_path(data_dir):
    return capture.state_dir(data_dir) / "apistate.json"


def read_api(cfg):
    """The last claude.ai-data state {"state", "reason"?, "date"}, or None."""
    try:
        rec = json.loads(api_path(cfg["data_dir"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("state") in ("ok", "fallback") else None


def save_api(cfg, obj):
    """obj is already validated. Writes the state; True when it differs from the last one (state or reason)."""
    rec = {"state": obj["state"], **({"reason": obj["reason"]} if "reason" in obj else {}),
           "date": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
    last = read_api(cfg)
    p = api_path(cfg["data_dir"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec), encoding="utf-8")
    tmp.replace(p)
    return not last or (last["state"], last.get("reason")) != (rec["state"], rec.get("reason"))
