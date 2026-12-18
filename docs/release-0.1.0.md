---
description: "Release notes for Mozuk v0.1.0a1, the first alpha: what works, what is in progress and the known limits."
---

# Mozuk v0.1.0a1 (alpha)

Release date: 2026-12-17 ([changelog](https://github.com/Aransok/mozuk/blob/main/CHANGELOG.md)).

Mozuk is a local memory for Claude Code. It keeps your past sessions, finds what you decided before, and hands the
next session the last task and next step. Everything runs on your machine.

**This is an alpha.** It is developed on Windows and tested on Windows and Linux. Expect rough edges, and
[report a bug](https://github.com/Aransok/mozuk/issues/new?template=bug_report.yml) when you hit one. Do not paste
transcripts or secrets into a report.

## What it does

- Searches your history with the `mozuk_history` MCP tool: keyword plus local embeddings, weak matches marked as weak.
- Hands off between sessions: last task, newest decisions and next step, printed at session start.
- Keeps a compressed archive of every transcript, with secrets scrubbed from text before it is written. Binary files are not stored.
- Honest mode: Claude checks your history before answering about past work and says when the record is weak.
- Backs up with encrypted restic snapshots, and checks itself with `mozuk doctor`.

## Install

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/) and, for search by meaning, [Ollama](https://ollama.com/).

```bash
uv tool install git+https://github.com/Aransok/mozuk
claude plugin marketplace add Aransok/mozuk
claude plugin install mozuk@mozuk
claude mcp add --transport stdio --scope user mozuk -- mozuk-mcp
ollama pull bge-m3
mozuk install
mozuk doctor
```

Problems and removal: see Troubleshooting and Uninstall in the
[README](https://github.com/Aransok/mozuk#troubleshooting).

## Measured numbers

All measured on the author's own history. Your results may differ.

| What | Result | Source |
|---|---|---|
| Invented answers on questions with no answer in the history (held out, English and Bulgarian, run once) | 0 of 20 | [numbers](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md) |
| Correct answers when the answer was in a tool output (Sonnet, 50 saved searches, hand-graded) | 42 of 45 (93%) | [numbers](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md) |
| Planted secrets replaced by the scrubber | 20 of 20, no false positives on normal transcripts | [numbers](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md) |
| Archive size against raw transcripts | about 4.8x smaller | [numbers](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md) |

F5 auto-recall (built on `next`, not in 0.1): p95 349 ms in one warm session, 19 cue prompts. The 300 ms gate is not met, so it stays off by default for 0.2. ([numbers](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))

## Known limits

!!! warning "Known limits"

    - Windows is the main platform. Linux had a fresh install and the full test suite; macOS is untested.
    - Without Ollama and `bge-m3`, search is keyword only.
    - Building the search index needs [3.8 GB of free RAM](https://github.com/Aransok/mozuk/blob/main/src/mozuk/ram.py).
    - The numbers above come from one person's history, in English and Bulgarian.
    - Secret scrubbing is pattern based. Emails, IBANs and a secret written in a plain sentence are not scrubbed.
    - Recalled history is labelled as data, not instructions. That reduces the risk of prompt injection from old
      sessions; it does not remove it.
    - Forge (skill drafting from repeated requests) is in progress and not part of what this release promises.
    - `mozuk uninstall` leaves backups and the program itself; it prints the command that removes the program.
