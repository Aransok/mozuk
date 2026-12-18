---
date: 2026-12-18
categories:
  - Build log
description: "The first day after the Mozuk 0.1 alpha: a dev.to conversation, a correction about the contradiction test, and what the comments changed."
slug: the-first-24-hours
sources:
  - CHANGELOG.md
  - docs/roadmap.md
---

# The first 24 hours after the alpha

Launch post: [0.1 alpha is out](2026-12-17-alpha-is-out.md).

Mozuk 0.1.0a1 went out on 17 December. Here's how the first day went, honestly.

## What happened

- A dev.to post about Claude Code deleting sessions after 30 days started a real conversation: six people, all asking hard questions. That's worth more than any star count.
- Hacker News didn't happen. New accounts can't post Show HN right now, so that waits for the 0.2 launch.

## A correction

In one reply I said the contradiction-warning test was "mined from real sessions, mostly". When I counted, my history has only a handful of real decision reversals, far too few to measure anything. So the test is now split and labelled: 28 real decisions with written test prompts (easier than real wording, and the report will say so), 500+ real everyday prompts for the false-warning rate, and the few real reversals reported on their own. The feature doesn't ship on by default unless it passes both.

## What the comments changed

- A reader showed that a plain HANDOFF.md note carried 8 of 8 decisions into a fresh session. Mozuk couldn't find notes like that, because it only indexes what's said in the chat. Next: opt-in note indexing, with the date it was captured, and a note never outranks a decision you confirmed.
- Another asked how Mozuk tells approved decisions apart from the agent's own conclusions. In the next release, the session handoff carries only decisions you confirmed. The rest stay searchable, labelled "unconfirmed".

## Built since launch (not released yet)

- Protection against instructions hidden in old transcripts (fake system tags and the like), with hostile-transcript tests.
- Every decision line shows where it came from: date, source and id.
- The search index records its embedding model, so a model change can't silently mix vectors.
- Full test suite: 1759 passed.

## What's next

`mozuk setup`: one command that picks your data folder, offers to stop Claude Code's 30-day cleanup, archives the sessions still on disk, connects the plugin, and helps you set up Ollama with bge-m3 for meaning search. It asks before every change.
