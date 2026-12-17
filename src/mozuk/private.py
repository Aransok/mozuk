# SPDX-License-Identifier: AGPL-3.0-or-later
"""Personal values of this machine (home path, user name, global git email). Shared by
scripts/check_private.py (pre-commit) and Forge's packet privacy pass (F22)."""
import os
import re
import subprocess

# account names of CI runners, containers and cloud sessions (HOME=/root, /home/runner ...): words in code, not people
GENERIC_USERS = {"root", "user", "runner", "ubuntu", "admin", "vscode", "codespace", "node"}
ALLOWED_EMAIL = re.compile(r"(noreply|no-reply)@|@example\.(com|org)$|@users\.noreply\.github\.com$")


def personal_needles():
    home = os.path.expanduser("~")
    user = os.path.basename(home)
    needles = {home, home.replace("\\", "/")}
    if len(user) >= 4 and user.lower() not in GENERIC_USERS:  # a CI or cloud account name is a common word, not a person
        needles.add(user)
    try:
        email = subprocess.run(["git", "config", "--global", "user.email"],
                               capture_output=True, text=True).stdout.strip()
    except OSError:
        email = ""
    if email and not ALLOWED_EMAIL.search(email):
        needles.add(email)
    return {n.lower() for n in needles if n}
