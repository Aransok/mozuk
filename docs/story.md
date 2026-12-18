---
description: "Why Mozuk exists, what 0.1 does, how it was tested, and the honest results of the next experiment: can memory make a cheap model as good as a big one?"
---

# The story behind Mozuk

*17 December 2026, Doan Idriz*

## The session that wasn't there

I went back to a Claude Code session from a few weeks earlier. It held the reason we had chosen one database setup over another, and I needed that reason again. The session was gone.

Claude Code deletes its transcripts after 30 days by default (the `cleanupPeriodDays` setting). Nobody tells you. And every new session starts from zero anyway, so you explain the project again, the decisions again, the dead ends again.

Mozuk is my answer to that: a memory for Claude Code that runs entirely on your own machine.

## What 0.1 does

- **Keeps everything.** A hook copies every session, subagent run and tool result into a compressed archive on your disk. Passwords, API keys, tokens and private keys are scrubbed before anything is written. On 20 planted secrets, it caught all 20.
- **Lets Claude search it.** An MCP tool answers questions like "what did we decide about the cache?" from your real history, with the date and the session it came from.
- **Picks up where you left off.** When a new session starts, Mozuk tells it the last task, the newest decisions and the next step for the repo you are in. You type "hi" and Claude is already caught up.
- **Stays local.** No cloud, no account, no API key. Search uses SQLite FTS5 for keywords and bge-m3 embeddings through Ollama, with an optional reranker. Without Ollama it falls back to keywords.

## The part I cared about most: saying "not found"

A memory that invents an answer is worse than no memory. So Mozuk marks weak matches as weak, and Claude is told to say when the record is thin.

I tested that on 20 held-out questions that have no answer in my history, in English and Bulgarian. It invented 0. Every time, it said it found nothing.

## Why memory, not a bigger model

Before building Mozuk, I ran Haiku against Opus on tasks from my own commits ([the write-up on dev.to](https://dev.to/doan_idriz/haiku-matched-opus-on-my-real-coding-tasks-then-the-test-showed-what-actually-matters-2j1g)). On clear tasks, Haiku matched Opus at a fraction of the price. On the hard ones, both failed in the same places: on things nobody had told them.

That pointed at context, not the model. Mozuk is a bet on that.

## Testing the bet: an experiment in progress

A reader of that post suggested the right next test: give the models thin task descriptions, the way real work often arrives, and see what closes the gap. So I took 15 hard tasks that had stumped both models before and ran them with different setups. Each setup ran each task once, so these are single runs, not averages.

**Results (15 tasks, one run each):**

| Setup | Passed |
|---|---|
| Opus, thin brief, no memory | 5 of 15 |
| Haiku, thin brief, no memory | 3 of 15 |
| Haiku with Mozuk (agent searches history itself) | 3 of 15 |
| Haiku with Mozuk, pushed history in the prompt | 5 of 15 |
| Haiku with Mozuk, task recall on the first prompt | 5 of 15 |
| Haiku, full brief, no memory (the ceiling) | 13 of 15 |

Haiku with memory matched Opus on 5 of 15, one run each. The full brief reaches 13, so most of the remaining gap is detail that the thin brief leaves out and that memory did not supply.

What memory missed: on the 8 tasks between 5 and 13, the relevant session reached the model on 4 tasks and the model still failed them. Recall timed out on 2 tasks and scored below the cut-off on 2. A pairwise test (McNemar) does not separate any of these setups from Opus or from plain Haiku. Fifteen tasks is too few for that.

Two things the earlier numbers got wrong, and the report now corrects. The dry check that said task recall reached the model on 15 of 15 tasks tested a different code path from the real run, which reached it on 9 of 15. The agent searched its history in only a few sessions, and when it did, it often got fragments of the right session. Full write-up: `eval/results/2026-12-17-e14-thin-brief-stage2.md`.

All of this runs on one laptop: a consumer gaming laptop, three sessions at a time, in the evenings and before work. That is why the runs come in pieces. It takes longer, but we are getting there.

That is a small difference, so it is a direction, not a result. The next step is to log the full size of each recalled session and to test on fresh tasks. I will publish the numbers either way, here.

## Honest limits

- This is an alpha. Tested on Windows and Linux; macOS not yet.
- Search by meaning needs about 3.8 GB of free RAM for the first index.
- Secret scrubbing is pattern based, so it can miss some.
- 0.1 does not make Claude better at building. It keeps, finds and hands over what you decided. The experiment above is about the next step.

## Try it

The [quickstart](quickstart.md) takes about two minutes. If the install breaks, please [open an issue](https://github.com/Aransok/mozuk/issues): that is the most useful thing you can give me right now.

Mozuk is free and AGPL-3.0, and it stays free. If it saves you time, a star on [GitHub](https://github.com/Aransok/mozuk) helps, and you can [support it](support.md) if you like. No perks: everyone gets the same Mozuk.
