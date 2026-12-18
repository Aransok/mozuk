# SPDX-License-Identifier: AGPL-3.0-or-later
"""`mozuk secrets review` and `mozuk secrets list`. Review runs in a terminal only (R5): Claude cannot drive it.
No value is ever shown or read (R13): the user tells secrets apart by rule, project, name guess and date."""
import sys

from mozuk import secrets

HELP = "k = keep (label it), i = ignore (keep the marker, drop the parked copy), d = delete and never ask again, " \
       "s = skip for now, q = quit"


def is_tty(stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    try:
        return bool(stdin.isatty() and stdout.isatty())
    except (AttributeError, ValueError):
        return False


def review(cfg, ask=input, out=print, tty=None, backend=None):
    """Walk the queue one secret at a time. Returns 0, or 2 without a terminal."""
    if not secrets.config(cfg)["enabled"]:
        out("secret pointers are off: set enabled = true under [secrets] in the Mozuk config")
        return 2
    if not (is_tty() if tty is None else tty):
        out("mozuk secrets review needs a terminal (it never runs from Claude or a script)")
        return 2
    data_dir = cfg["data_dir"]
    secrets.sweep(data_dir, backend)
    q = secrets.queue(data_dir)
    if not q:
        out("no secrets waiting for review")
        return 0
    out(f"{len(q)} secret(s) waiting. {HELP}")
    done = {"kept": 0, "ignored": 0, "deleted": 0, "skipped": 0}
    for i, (mid, row) in enumerate(sorted(q.items(), key=lambda kv: kv[1]["first_seen"]), 1):
        out(f"\n[{i}/{len(q)}] rule {row['rule']}, project {row['project'] or '-'}, first seen {row['first_seen'][:10]}, "
            f"marker id {mid}, name guess {row['name']}" + ("  (WARNING: shares its id with another value)"
                                                            if row.get("collision") else ""))
        while True:
            try:
                a = ask("k/i/d/s/q? ").strip().lower()[:1]
            except EOFError:
                a = "q"
            if a == "q":
                break
            if a == "s":
                done["skipped"] += 1
                break
            if a == "i":
                secrets.ignore(data_dir, mid, backend)
                done["ignored"] += 1
                break
            if a == "d":
                secrets.ignore(data_dir, mid, backend, forever=True)
                done["deleted"] += 1
                break
            if a == "k":
                if row.get("collision"):
                    out("this id is shared by two different values, so a label could point at the wrong one: "
                        "choose i or d")
                    continue
                try:
                    name = ask(f"name [{row['name']}]: ").strip() or row["name"]
                except EOFError:
                    name = row["name"]
                try:
                    secrets.keep(data_dir, mid, name)
                except ValueError as e:
                    out(f"not kept: {e}")
                    continue
                out(f"kept: Claude now sees {secrets.label_text({'project': row['project'], 'name': name}, mid)}")
                done["kept"] += 1
                break
            out(HELP)
        if a == "q":
            break
    out("\n" + ", ".join(f"{k} {v}" for k, v in done.items()))
    return 0


def list_(cfg, out=print):
    """Labels and counts only."""
    if not secrets.config(cfg)["enabled"]:
        out("secret pointers are off")
        return 0
    d = cfg["data_dir"]
    c = secrets.counts(d)
    out(f"{c['pending']} pending review, {c['kept']} kept")
    for mid, row in sorted(secrets.labels(d).items()):
        out("  " + secrets.label_text(row, mid))
    return 0
