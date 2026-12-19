---
date: 2026-12-19
categories:
  - Experiments
description: "I tested Mozuk on 15 hard tasks with one-line briefs. Haiku with memory passed 3 of 15, because it searched its history in only 3 sessions. What I learned."
slug: memory-used-3-of-15
sources:
  - eval/results/2026-12-16-e14-thin-brief.md
  - eval/results/2026-12-17-e14-thin-brief-stage2.md
  - docs/_research/numbers.md
---

# My memory tool was used 3 times out of 15. Here's what that taught me

I build [Mozuk](https://github.com/Aransok/mozuk), a free, local memory for Claude Code. It archives your sessions, lets Claude search what you decided before, and hands each new session your last task.

A few days ago Samir Eldirini left a comment on my last post that I couldn't stop thinking about. My test had used clearly written tasks, and on clear tasks the cheap and expensive models scored almost the same. His point: the gap shows up when the task is described badly, because that's the work you actually get. Test that.

So I did. This is the honest result, including the part where my own tool barely helped.

## The test

- **15 hard tasks**.
- Each task got only a **one-line description**, the kind of thin brief you type when you're tired.
- Every run was scored by **hidden tests** the model never saw. A task passes only if those tests pass.
- One run each. That matters, and I'll come back to it.

The question: can a cheap model with memory of past sessions match an expensive model without it?

## The result

| Setup | Passed (of 15) |
|---|---|
| Haiku, no memory | 3 |
| Opus, no memory | 5 |
| Haiku with Mozuk | **3** |

Memory didn't help. Not even a little.

## Why

The logs answered it in five minutes. Haiku called `mozuk_history`, the tool that searches past sessions, in **3 of the 15 tasks**. In the other 12 it never looked. And when it did look, the result showed only 3 to 10 lines of the right session.

A memory the model doesn't ask for is decoration. Agentic Affairs said it better in my comments than I did: call rate belongs next to accuracy in every eval report. I hadn't been measuring it.

## What happened when the history was simply there

To check whether the memory itself was useful, I ran an experiment: instead of waiting for Haiku to search, I **pushed the right history straight into the prompt**.

Haiku passed **5 of 15**. The same as Opus.

So the information was worth something. The failure was the decision to look for it.

Two honest caveats before anyone quotes that 5:

1. **That arm is an experiment, not something Mozuk ships.** The shipped version scored 3. A later build scored 4.
2. **One run each, 15 tasks.** The statistical test (McNemar) gives p = 1.0 between pushed-history Haiku and Opus. That means "no detectable difference", not "proven equal". It's an early sign, not a result.

For scale: with the **full task description**, Haiku passes 13 of 15. The thin brief is the real problem, and memory only claws back part of it.

## What's next

The fix is to stop relying on the model to ask. Mozuk has an **auto-recall** mode that searches when your prompt points back to earlier work ("last time", "what did we decide"), or on every prompt in `all` mode, and adds the matching history before Claude even starts.

It's built, and it's **off by default**. My own gate for turning it on is that it adds less than 300 ms per prompt at the 95th percentile, and right now it's at 349 ms. A memory that slows every single prompt is a tax, not a feature. So it stays off until it's fast enough, and I'll post the numbers when it is, good or bad.

I'm also adding the metric I was missing: **unwanted surfacing**. Every time recall shows something irrelevant, that costs attention and tokens, even if the model ignores it. That gets counted separately from the times the model acts on a wrong memory, which is the worse failure.

## What I took from it

- Test with the briefs people actually write, not the ones you wish they wrote.
- Measure whether your tool gets **used**, not just whether it's right when it is.
- Publish the 3 when you hoped for the 5. Several of the most useful comments I've had came from people reacting to honest numbers.

Mozuk is free, open source and still an alpha. It installs with two commands:

```
uv tool install mozuk
mozuk setup
```

`mozuk setup` asks before every change and has `--dry-run`. If you try it, tell me what breaks. And if it saves you from re-explaining your project one morning, a star on [GitHub](https://github.com/Aransok/mozuk) really helps a solo project get seen.

Thanks to Samir for the push that made this test happen.
