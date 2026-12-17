# SPDX-License-Identifier: AGPL-3.0-or-later
"""Honest mode: the generic rules pack `mozuk install` writes to <claude_home>/rules/ (on by default).

Each file lands as `mozuk-<name>.md`, so the user's own rules are never touched. `--no-honest` removes them."""
from pathlib import Path

from ..config import load_config

PREFIX = "mozuk-"
SESSION_START = "\n## Session start\n"  # last section of history-first.md; dropped when [handoff] enabled = false


def files():
    return sorted(Path(__file__).parent.glob("*.md"))


def install(claude_home, honest=True, handoff=None):
    """Write (honest=True) or remove (False) the pack. Returns the paths written or removed.

    handoff=None reads `[handoff] enabled` from the config; False leaves the session-start section out."""
    if handoff is None:
        handoff = load_config().get("handoff", {}).get("enabled", True)
    rules = Path(claude_home) / "rules"
    done = []
    for f in files():
        dest = rules / (PREFIX + f.name)
        if honest:
            rules.mkdir(parents=True, exist_ok=True)
            text = f.read_text("utf-8")
            if not handoff:
                text = text.split(SESSION_START)[0].rstrip("\n") + "\n"
            dest.write_text(text, "utf-8")
            done.append(dest)
        elif dest.exists():
            dest.unlink()
            done.append(dest)
    return done
