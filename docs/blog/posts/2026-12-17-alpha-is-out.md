---
date: 2026-12-17
categories:
  - Releases
description: "Mozuk 0.1 alpha is out: what it does, how to install it, and what does not work yet."
slug: alpha-is-out
sources:
  - CHANGELOG.md
  - docs/release-0.1.0.md
---

# 0.1 alpha is out

Mozuk 0.1.0a1 is out. It is a local memory for Claude Code. It keeps your past sessions on your disk, finds what you decided before, and hands the next session the last task and the next step.

## What it does

- Searches your history with the `mozuk_history` tool: keyword search, plus meaning search through local embeddings. Weak matches are marked as weak.
- Hands off between sessions: at the start, Claude gets the last task, the newest decisions and the next step for the repo you are in.
- Keeps a compressed archive of every transcript, with passwords and keys removed before anything is written.
- Backs up with encrypted restic snapshots and checks itself with `mozuk doctor`.

## Install

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), and for meaning search, [Ollama](https://ollama.com/). The [release notes](https://aransok.github.io/mozuk/release-0.1.0/) have the full command list. The short version:

```bash
uv tool install git+https://github.com/Aransok/mozuk
claude plugin marketplace add Aransok/mozuk
claude plugin install mozuk@mozuk
claude mcp add --transport stdio --scope user mozuk -- mozuk-mcp
ollama pull bge-m3
mozuk install
mozuk doctor
```

From 0.2, this becomes one command: `mozuk setup`.

## What does not work yet

- It is an alpha. I develop it on Windows, and test it on Windows and Linux. macOS was not part of the testing before the release. CI found the macOS bug the same day and the fix landed the same day.
- Meaning search needs about 3.8 GB of free RAM for the first index. Without Ollama, search is keyword only.
- Secret removal works on patterns, so it can miss a secret in an unusual format.

Bug reports are welcome on [GitHub](https://github.com/Aransok/mozuk/issues/new). Do not paste transcripts or secrets into them.

## What's next

Fixes for what alpha users report, then 0.2. See the [roadmap](https://aransok.github.io/mozuk/roadmap/).
