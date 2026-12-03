"""Pre-commit check: block personal data in staged files.

Nothing personal is hardcoded here (this file is public): the values come
from the machine running the check (home path, user name, global git email).
"""
import os
import re
import subprocess
import sys

ALLOWED_EMAIL = re.compile(r"(noreply|no-reply)@|@example\.(com|org)$|@users\.noreply\.github\.com$")


def personal_needles():
    home = os.path.expanduser("~")
    user = os.path.basename(home)
    needles = {home, home.replace("\\", "/")}
    if len(user) >= 4:
        needles.add(user)
    try:
        email = subprocess.run(["git", "config", "--global", "user.email"],
                               capture_output=True, text=True).stdout.strip()
    except OSError:
        email = ""
    if email and not ALLOWED_EMAIL.search(email):
        needles.add(email)
    return {n.lower() for n in needles if n}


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
