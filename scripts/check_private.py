# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pre-commit check: block personal data in staged files.

Nothing personal is hardcoded here (this file is public): the values come
from the machine running the check (home path, user name, global git email).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from mozuk.private import ALLOWED_EMAIL, personal_needles  # noqa: E402, F401  one source; tests read both


def check(paths, needles):
    bad = []
    for p in paths:
        norm = p.replace("\\", "/")
        if "/.mozuk/" in "/" + norm or norm.startswith(".mozuk/"):
            bad.append(f"{p}: path under .mozuk/ (data never goes in git)")
            continue
        try:
            text = open(p, encoding="utf-8", errors="ignore").read().lower()
        except OSError:
            continue
        for n in needles:
            if n in text:
                bad.append(f"{p}: contains personal value ({len(n)} chars, hidden)")
    return bad


def main(argv=None):
    paths = argv if argv is not None else sys.argv[1:]
    bad = check(paths, personal_needles())
    for b in bad:
        print(b)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
