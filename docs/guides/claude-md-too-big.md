---
description: 'CLAUDE.md getting huge? Why a bloated file costs context, what "Autocompact is thrashing" really means, and how to keep history out of it.'
---

# CLAUDE.md too big: keep it small and the history searchable

A CLAUDE.md starts as five useful lines. A few months later it holds build notes, past decisions, a changelog of fixes, and a list of things that went wrong in March. Every session now starts by reading all of it.

## What the file costs

Claude Code does not pick the relevant lines. The [memory documentation](https://code.claude.com/docs/en/memory) says all discovered files are concatenated into context rather than overriding each other. User, project and local files all load at the start.

The [same page](https://code.claude.com/docs/en/memory) gives a target: under 200 lines per CLAUDE.md file. It also describes a startup warning for files above a character threshold, so very large files are flagged by Claude Code itself.

Two things help before you cut anything:

- `/memory` lists the CLAUDE.md files and other memory files that are loaded, so you can see what is actually there.
- Subdirectory CLAUDE.md files load on demand, not at launch, so rules that apply to one part of a repo can live next to that part.

Imports with `@path/to/file` can split a big file into pieces, but imported files are loaded too, up to four hops deep, as the same page explains. Splitting helps you organize. It does not make the content free.

## About "Autocompact is thrashing"

If you have seen this message, it is tempting to blame CLAUDE.md. The [troubleshooting page](https://code.claude.com/docs/en/troubleshooting) gives a more specific cause. The message appears when automatic compaction worked, but a file or tool output immediately refilled the context window several times in a row, and Claude Code stops retrying.

So the usual culprit is a large file read or a large command output, not the memory files. The fixes the documentation lists are about the big input:

- read the large file in smaller chunks
- run `/compact` with instructions that drop the large output
- move the work to a subagent
- check the `/autocompact` setting
- run `/clear` and start fresh

Keep CLAUDE.md small anyway. It is the one part of the context you pay for every single time.

## What belongs in CLAUDE.md, and what does not

Keep:
- how to build, test and run
- conventions that never change (style, naming, forbidden actions)
- pointers to where things live

Move out:
- the history of decisions and why you made them
- bug fixes and their causes
- "last time we tried X it failed"
- long reference material you need once a month

The second group is not rules. It is history, and history is better searched when needed than loaded every time. The built-in `/init` command generates a starting CLAUDE.md, and if one exists it suggests improvements rather than overwriting it.

## Where the history goes instead

If decisions and fixes are not in CLAUDE.md, they still exist: in your past sessions. The trouble is finding them, and that old sessions are deleted after a cleanup period (see [Claude Code deletes old sessions](claude-code-deletes-old-sessions.md)).

[Mozuk](../index.md) covers this part. It archives transcripts locally, prints a short handoff at session start (last task, newest decisions, next step), and lets Claude search past sessions with the `mozuk_history` tool when a question needs them. Your CLAUDE.md can stay short because the history is one search away. See [searching old conversations](search-old-claude-code-conversations.md).

## Limits

Search finds what was said. If a decision was never discussed in a session, Mozuk cannot recall it, and a rule you want followed every time still belongs in CLAUDE.md. Mozuk is an alpha, tested on Windows and Linux; macOS is untested. The [quickstart](../quickstart.md) has the install steps.
