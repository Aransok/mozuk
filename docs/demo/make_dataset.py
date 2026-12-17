"""Write a synthetic Claude Code home for the demo recording. Nothing here is real.

Invented projects, sessions, skills and plugin; dates are relative to now so the
archive and backup age checks are honest on the day of recording.

    python make_dataset.py --home /home/demo --phase 1   # older sessions, skills, settings
    python make_dataset.py --home /home/demo --phase 2   # three sessions from today

Refuses to write anywhere that already holds a non-demo .claude folder.
"""
import argparse
import json
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

MARKER = ".mozuk-demo-dataset"
PLUGIN = "shop-tools@demo-market"
PLUGIN_SKILLS = {
    "deploy-check": "Check a release before deploy: migrations applied, env vars set, health endpoint green.",
    "db-migrate": "Write and run a reversible schema migration with a rollback plan.",
    "release-notes": "Draft release notes from merged pull requests since the last tag.",
    "invoice-pdf": "Render an order invoice to PDF with the shop template.",
    "changelog-lint": "Check CHANGELOG.md entries for format, dates and missing links.",
}
USER_SKILLS = {
    "review-pr": "Review a pull request for correctness, tests and risky changes.",
    "test-first": "Write the failing test first, then the smallest fix that makes it pass.",
}
PROJECTS = ["demo-shop", "recipe-api", "trail-map"]
REQUESTS = {
    "deploy-check": ["check the release before we deploy the cart fix", "run the deploy check for the new search page",
                     "is the checkout branch ready to deploy?", "deploy check for the price filter",
                     "run deploy-check on the promo banner change"],
    "review-pr": ["review the pull request for the coupon codes", "review the PR that adds trail difficulty",
                  "look over the recipe tags pull request", "review the rate limit PR"],
    "db-migrate": ["add a nullable column for the delivery slot", "migrate the recipes table to use slugs",
                   "split the address field into street and city"],
    "release-notes": ["draft release notes for 0.4.0"],
    "test-first": ["the stock counter goes negative, fix it test first", "elevation totals are off by one, test first"],
}
CORRECTIONS = {"db-migrate": ["no, that migration is wrong, it drops the old column", "still failing on the rollback, try again"]}


def ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Session:
    def __init__(self, rnd, project, start):
        self.rnd, self.sid, self.t = rnd, str(uuid.UUID(int=rnd.getrandbits(128), version=4)), start
        self.cwd, self.lines, self.parent = f"/home/demo/code/{project}", [], None

    def add(self, type_, message, **extra):
        self.t += timedelta(seconds=self.rnd.randint(8, 90))
        u = str(uuid.UUID(int=self.rnd.getrandbits(128), version=4))
        d = dict(parentUuid=self.parent, isSidechain=False, type=type_, message=message, uuid=u,
                 timestamp=ts(self.t), sessionId=self.sid, version="2.1.0", cwd=self.cwd,
                 gitBranch="main", userType="external", entrypoint="cli")
        d.update(extra)
        self.lines.append(d)
        self.parent = u

    def user(self, text):
        self.add("user", {"role": "user", "content": [{"type": "text", "text": text}]})

    def tool(self, name, inp, result, error=False):
        tid = "toolu_" + uuid.UUID(int=self.rnd.getrandbits(128)).hex[:20]
        self.add("assistant", {"model": "claude-demo", "id": "msg_" + tid[6:], "type": "message", "role": "assistant",
                               "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}],
                               "stop_reason": "tool_use", "usage": self.usage()})
        self.add("user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid,
                                                       "content": result, "is_error": error}]})

    def reply(self, text):
        self.add("assistant", {"model": "claude-demo", "id": "msg_" + uuid.UUID(int=self.rnd.getrandbits(128)).hex[:20],
                               "type": "message", "role": "assistant", "content": [{"type": "text", "text": text}],
                               "stop_reason": "end_turn", "usage": self.usage()})

    def usage(self):
        return {"input_tokens": self.rnd.randint(800, 4000), "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": self.rnd.randint(0, 20000), "output_tokens": self.rnd.randint(100, 900)}

    def write(self, projects_root):
        folder = projects_root / ("-home-demo-code-" + self.cwd.rsplit("/", 1)[1])
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{self.sid}.jsonl"
        path.write_text("".join(json.dumps(x) + "\n" for x in self.lines), encoding="utf-8")
        os.utime(path, (self.t.timestamp(), self.t.timestamp()))


def session(rnd, skill, when, request, corrected=False, slash=False):
    s = Session(rnd, rnd.choice(PROJECTS), when)
    if slash:
        s.user(f"<command-name>/{skill}</command-name>\n<command-message>{skill}</command-message>")
        s.user(request)
    else:
        s.user(request)
        s.tool("Skill", {"skill": skill}, f"Launching skill: {skill}")
    s.tool("Read", {"file_path": s.cwd + "/README.md"}, "# demo project\n")
    s.tool("Edit", {"file_path": s.cwd + "/app/main.py", "old_string": "a", "new_string": "b"}, "updated")
    if corrected:
        for text in CORRECTIONS.get(skill, ["that's not what i asked, try again"]):
            s.user(text)
            s.tool("Bash", {"command": "pytest -q"}, "1 failed, 12 passed", error=True)
    s.tool("Bash", {"command": "pytest -q"}, "14 passed in 0.8s")
    s.tool("Bash", {"command": 'git commit -am "demo change"'}, "[main 1a2b3c4] demo change\n 2 files changed")
    s.reply("Done. Tests pass and the change is committed.")
    return s


def plain(rnd, when, request):
    s = Session(rnd, rnd.choice(PROJECTS), when)
    s.user(request)
    s.tool("Grep", {"pattern": "TODO"}, "app/main.py:12: TODO")
    s.reply("Here is what I found.")
    return s


def write_home(home):
    claude = home / ".claude"
    (claude / "settings.json").parent.mkdir(parents=True, exist_ok=True)
    (claude / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 3650}, indent=2) + "\n", encoding="utf-8")
    root = claude / "plugins" / "cache" / "demo-market" / "shop-tools" / "1.0.0"
    for name, desc in PLUGIN_SKILLS.items():
        f = root / "skills" / name / "SKILL.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n\nSteps go here.\n", encoding="utf-8")
    installed = datetime.now(timezone.utc) - timedelta(days=120)
    (claude / "plugins" / "installed_plugins.json").write_text(json.dumps(
        {"version": 2, "plugins": {PLUGIN: [{"scope": "user", "installPath": str(root), "version": "1.0.0",
                                             "installedAt": ts(installed), "lastUpdated": ts(installed)}]}},
        indent=2) + "\n", encoding="utf-8")
    for name, desc in USER_SKILLS.items():
        f = claude / "skills" / name / "SKILL.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n", encoding="utf-8")
    for p in PROJECTS:
        (home / "code" / p).mkdir(parents=True, exist_ok=True)


def phase1(rnd, now):
    out = [session(rnd, "release-notes", now - timedelta(days=84), REQUESTS["release-notes"][0])]
    for i, req in enumerate(REQUESTS["deploy-check"]):
        out.append(session(rnd, "deploy-check", now - timedelta(days=40 - 8 * i, hours=3), req))
    for i, req in enumerate(REQUESTS["review-pr"]):
        out.append(session(rnd, "review-pr", now - timedelta(days=33 - 7 * i, hours=5), req, slash=i % 2 == 1))
    for i, req in enumerate(REQUESTS["db-migrate"]):
        out.append(session(rnd, "db-migrate", now - timedelta(days=25 - 9 * i, hours=2), req, corrected=i < 2))
    out.append(session(rnd, "test-first", now - timedelta(days=18), REQUESTS["test-first"][0]))
    for i, req in enumerate(["where do we format prices?", "list the open TODOs in the map tiles",
                             "what does the recipe importer do with empty tags?", "explain the cart session cookie"]):
        out.append(plain(rnd, now - timedelta(days=30 - 6 * i, hours=1), req))
    return out


def phase2(rnd, now):
    return [session(rnd, "test-first", now - timedelta(hours=5), REQUESTS["test-first"][1]),
            session(rnd, "deploy-check", now - timedelta(hours=3), "deploy check for the trail export"),
            plain(rnd, now - timedelta(hours=1), "which endpoints still lack rate limits?")]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", required=True, type=Path)
    ap.add_argument("--phase", type=int, choices=[1, 2], required=True)
    a = ap.parse_args(argv)
    home = a.home
    if (home / ".claude").exists() and not (home / MARKER).exists():
        raise SystemExit(f"refusing: {home / '.claude'} exists and is not a demo dataset")
    home.mkdir(parents=True, exist_ok=True)
    (home / MARKER).write_text("synthetic demo data\n", encoding="utf-8")
    now = datetime.now(timezone.utc)
    rnd = random.Random(a.phase * 1000 + 7)
    if a.phase == 1:
        write_home(home)
        sessions = phase1(rnd, now)
    else:
        sessions = phase2(rnd, now)
    for s in sessions:
        s.write(home / ".claude" / "projects")
    print(f"demo dataset phase {a.phase}: {len(sessions)} sessions")


if __name__ == "__main__":
    main()
