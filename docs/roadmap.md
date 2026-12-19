---
description: "Mozuk roadmap: what ships in 0.1 alpha, 0.2 (error to fix memory, a demo dataset, note indexing; setup shipped in 0.1.0a3), 0.3 (ChatGPT, Codex and Cursor history) and 1.0."
---

# Roadmap

Mozuk is memory for your AI coding tools, starting with Claude Code. Each release adds one clear reason to try it.
Dates are targets: a release ships when its checks pass, not because the date arrived.

## Now: 0.1 alpha (17 Dec 2026)

Out today. What you get:

- Every Claude Code session archived on your own disk, with passwords and keys scrubbed before anything is written
- Search over your history from inside Claude Code (`mozuk_history`, `mozuk_get`), English and Bulgarian, with dates
- A short handoff at the start of each session: last task, decisions, next step
- Honest not-found: when the evidence is weak, Mozuk says there is no clear record instead of guessing
- Decisions that know when a newer one replaced an older one
- Honest-mode rules for Claude Code (on by default, `mozuk install --no-honest` turns them off)
- Works offline: SQLite FTS5 plus bge-m3 through Ollama, or keyword-only without Ollama

Shipped in 0.1.0a3 (18 Dec 2026): `mozuk setup`, one interactive command from install to a healthy `mozuk doctor`. It asks before every change.

Fixed since the alpha: the free-RAM check crashed on macOS; it now reads `vm_stat`.

## Next: 0.1.x fixes

- **Task recall** (opt-in): put the most relevant past session in front of the model on the first prompt of a
  session. It is being tested in the thin-brief experiment described in [the story](story.md). It ships only if the
  repeated runs show it helps.
- **Past chats cannot give orders.** Text in your archive that tries to instruct Claude (fake system tags, "ignore
  previous instructions") is neutralised and marked when Mozuk shows it, tested with hostile transcripts
- **Decisions show where they came from**: date, source and id on every decision line, and "unconfirmed" until you
  confirm it. A newer decision is shown as newer, not as automatically right
- The search index records which embedding model built it and refuses to mix two
- CI on Python 3.13, and macOS CI has to pass
- Fixes for whatever alpha users report. [Open an issue](https://github.com/Aransok/mozuk/issues).

## 0.2 "Claude Code remembers" (target: early January 2027)

- **Error to fix memory**: "you saw this error before, the fix was X", with the project and the date. On by default
  only if it passes its one test on a sealed set of errors it has never seen
- `mozuk demo` with a built-in demo dataset, so you can try it without your own history
- **Note indexing** (opt-in): handoff notes such as HANDOFF.md become searchable, with the date they were captured;
  a note never outranks a decision you confirmed
- Task recall that actually fires in Claude Code, fast enough to stay on
- **claude.ai chats in true order** (browser capture, done): every message keeps claude.ai's own id and time, so a saved chat reads in the order it happened, with no duplicates. A file sent alone shows as an "[attachment: name]" line, never the file

If the demo or the error memory is not ready, the release waits rather than shipping without it.

## 0.3 "More of your history" (target: Tue 16 Feb 2027)

- If it passes its accuracy test: a **contradiction warning**, off by default. Claude is told when you are about to
  undo something you decided earlier, and asks you first
- `mozuk ui`, a read-only dashboard that runs only on your machine
- Reading your memory from Cursor and Codex
- Skill drafts show the sessions they came from and any that contradict them
- Search quality improvements, each kept only if it measurably helps
- Import ChatGPT exports, Codex CLI sessions and Cursor chat history (read-only)
- Coverage health, and a warning before Claude Code deletes old sessions you have not archived
- `mozuk archive verify`: check the archive on its own and fence off a damaged part
- Better scrubbing: a detector for random-looking secrets, the scrubber version on every record, a measured rate of
  wrongly hidden text, and opt-in masking of emails and IBANs
- `mozuk memory show` and `supersede`: inspect and correct what Mozuk learned
- Skill rules with a scope (project, task or temporary) and a test against real tasks before you approve them

## 1.0 "Stable" (target: Tue 16 Mar 2027)

- Frozen config, MCP tool names and data format, with tested automatic migrations
- Windows, macOS and Linux tested in CI, and a run on a real Mac; install in under 2 minutes on a clean machine
- A schema version in every database and crash tests that cut writes at random points
- Being explored, not promised: the same memory read by other AI tools, one at a time, each named only once it is tested (lab notes: ideas/mozuk-universal.md)
- Security review of scrubbing and the no-credentials rule; complete docs

## Always

- The core stays free and open source (AGPL). See [support](support.md) if you want to help.
- No release may lose your data: every format change ships with a backup and a tested migration.
- Results are published honestly, including the ones that did not work.
