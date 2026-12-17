---
description: "Why Claude Code starts every session with a blank memory, what it does keep, and four ways to carry decisions and fixes from one session to the next."
---

# Claude Code forgets between sessions: what to do about it

You spent an afternoon with Claude Code deciding how the billing module should handle refunds. Next morning you open a new session and ask a related question. Claude has no idea that any of it happened. It reads your code again, suggests the approach you already rejected, and you explain it all again.

This is how Claude Code works by default. A session is one conversation. When it ends, the conversation is saved to disk, but a new session does not read the old ones.

## What Claude Code does keep

Three things survive a restart, and they are worth knowing before you add anything.

**CLAUDE.md files.** Claude Code reads them at the start of every session, from your user folder, from the project, and from a local file you keep out of git. The [memory documentation](https://code.claude.com/docs/en/memory) lists the locations and says all discovered files are concatenated into context. This is the right place for rules that never change: how to run the tests, which style to use, what not to touch.

**Auto memory.** Claude Code can write its own notes into a memory folder with a `MEMORY.md` index. Per the same [memory page](https://code.claude.com/docs/en/memory), only the start of that index is loaded at session start, so it is a short list of pointers, not an archive.

**Resuming a session.** `claude --continue` reopens the most recent session in the current directory, and `claude --resume` opens a picker, as described in the [sessions documentation](https://code.claude.com/docs/en/sessions). The conversation history comes back. Some things do not, such as MCP servers and plugins, which you pass again. Resuming works for one conversation at a time. It does not help you find the decision you made in a session three weeks ago, in a different folder.

## What falls through

Everything that is not a standing rule and not in the session you resume:

- why you chose one design over another
- the fix for an error you hit last month
- the file Claude found after twenty minutes of searching
- what you meant to do next, when you stopped for the day

These are exactly the things you lose time re-deriving.

## Four ways to carry it forward

1. **Write it down in CLAUDE.md.** Cheap and reliable for rules. For history it backfires: the file grows, every session pays for it in context, and the important lines get buried. See [CLAUDE.md too big](claude-md-too-big.md).
2. **Resume the right session.** Good when you know which one it was and you are still inside that task.
3. **Print a handoff at session start.** Claude Code has a [SessionStart hook](https://code.claude.com/docs/en/hooks) that runs when a session begins or resumes. A script can print the last task and the next step for the folder you are in, so every session starts with that context.
4. **Search your past sessions on demand.** The transcripts are plain files, so a tool can index them and let Claude look things up when a question needs it. This keeps the context small. See [searching old conversations](search-old-claude-code-conversations.md).

## Where Mozuk fits

[Mozuk](../index.md) does options 3 and 4 locally. It archives your Claude Code transcripts into a compressed archive on your own disk. At session start it prints the last task, the newest decisions and the next step for the repo you are in. It also adds an MCP tool, `mozuk_history`, so you can ask "what did we decide about refunds?" and get the matching past turns, with a note when a match is weak.

Nothing is sent to a service. Search by meaning uses a local embedding model through [Ollama](https://ollama.com/); without Ollama, search still works by keyword.

## Honest limits

- Mozuk does not make the model smarter or give it real memory. It gives Claude text to read, and what it reads is only as good as what you actually discussed.
- It is an alpha, tested on Windows and Linux. macOS is untested.
- Secret scrubbing is pattern based, so it can miss some. The [privacy page](../privacy.md) explains what is stored.

To try it, follow the [quickstart](../quickstart.md).
