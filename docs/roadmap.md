---
description: "Mozuk roadmap: what ships in 0.1 alpha, 0.2 (contradiction warnings, error to fix memory), 0.3 (ChatGPT, Codex and Cursor history) and 1.0."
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

Fixed since the alpha: the free-RAM check crashed on macOS; it now reads `vm_stat`.

## Next: 0.1.x fixes

- **Task recall** (opt-in): put the most relevant past session in front of the model on the first prompt of a
  session. It is being tested in the thin-brief experiment described in [the story](story.md). It ships only if the
  repeated runs show it helps.
- Fixes for whatever alpha users report. [Open an issue](https://github.com/Aransok/mozuk/issues).

## 0.2 "Claude Code remembers" (target: Tue 19 Jan 2027)

- **Contradiction warning**: Claude is told when you are about to undo something you decided earlier
- **Error to fix memory**: "you saw this error before, the fix was X", with the project and the date
- `mozuk demo` with a built-in demo dataset, so you can try it without your own history
- Search quality improvements, each kept only if it measurably helps
- Reading your memory from Cursor and Codex

If the contradiction warning or the error memory is not accurate enough by 12 Jan, the release moves one or two weeks
rather than shipping without it.

## 0.3 "More of your history" (target: Tue 16 Feb 2027)

- Import ChatGPT exports, Codex CLI sessions and Cursor chat history (read-only)
- Coverage health, and a warning before Claude Code deletes old sessions you have not archived

## 1.0 "Stable" (target: Tue 16 Mar 2027)

- Frozen config, MCP tool names and data format, with tested automatic migrations
- Windows, macOS and Linux tested in CI; install in under 2 minutes on a clean machine
- Security review of scrubbing and the no-credentials rule; complete docs

## Always

- The core stays free and open source (AGPL). See [support](support.md) if you want to help.
- No release may lose your data: every format change ships with a backup and a tested migration.
- Results are published honestly, including the ones that did not work.
