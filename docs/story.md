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

A reader of that post suggested the right next test: give the models thin task descriptions, the way real work often arrives, and see what closes the gap. So I took 15 hard tasks that had beaten both models before and ran them four ways.

**First run (15 tasks):**

| Setup | Passed |
|---|---|
| Opus, no memory | 5 of 15 |
| Haiku, no memory | 3 of 15 |
| Haiku with Mozuk | 3 of 15 |

Memory made no difference. The logs showed why: the agent searched its history in only 3 of 15 sessions, and when it did, it got short fragments of the right session instead of the part that mattered. The memory was there. It just wasn't reaching the model.

**Second run, partial (the same 11 tasks across every setup):** when the relevant history was pushed into the prompt instead of waiting for the agent to search, Haiku passed 5, Opus 4, and plain Haiku 3.

All of this runs on one laptop: a consumer gaming laptop, three sessions at a time, in the evenings and before work. That is why the runs come in pieces. It takes longer, but we are getting there.

That is a difference of one or two tasks, so I am not calling it a result. It is a direction. The next run tests **task recall**: on the first prompt of a session, Mozuk injects one connected stretch of the right earlier session. In a dry check it reached the model on 15 of 15 tasks, against 2 of 15 before. Whether that turns into more passed tasks is what the run will show. I will publish the numbers either way, here.

## Honest limits

- This is an alpha. Tested on Windows and Linux; macOS not yet.
- Search by meaning needs about 3.8 GB of free RAM for the first index.
- Secret scrubbing is pattern based, so it can miss some.
- 0.1 does not make Claude better at building. It keeps, finds and hands over what you decided. The experiment above is about the next step.

## Try it

The [quickstart](quickstart.md) takes about two minutes. If the install breaks, please [open an issue](https://github.com/Aransok/mozuk/issues): that is the most useful thing you can give me right now.

Mozuk is free and AGPL-3.0, and it stays free. If it saves you time, a star on [GitHub](https://github.com/Aransok/mozuk) helps, and you can [support it](support.md) if you like. No perks: everyone gets the same Mozuk.
