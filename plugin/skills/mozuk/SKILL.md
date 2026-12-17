---
name: mozuk
description: Mozuk offline memory layer and Forge drafts. Use when the user asks about Mozuk, the session archive, archive health, or says "show forge skills", "approve forge skills", "approve <name>", "reject <name> because ...".
---

Mozuk archives your Claude Code sessions automatically in the background at session start. Run `mozuk doctor` to check archive health. There are no search tools yet.

## Forge drafts (skills, rules, agents)

The session start line `mozuk: N new skills ready (...)` means Forge drafts wait. React to plain phrases; the user types no slash command.

- "show forge skills": run `mozuk forge show`. For each draft, read the file at the printed path and give its name, kind and a one-line summary. Mention any draft with problems above 0.
- "approve <name>": run `mozuk forge approve <name>`. Report the printed name, path and commit.
- "approve forge skills": run `mozuk forge show`, list the names, then run `mozuk forge approve <name>` once per draft with problems=0.
- "reject <name> because <reason>": run `mozuk forge reject <name> <reason>`.

If approve prints that the forge plugin is not installed, run `mozuk forge setup` and show its steps to the user. Do not run those steps yourself.
Never push the playbook. Never edit files under the playbook's `plugins/forge/` or `.claude/rules/` by hand for this.
