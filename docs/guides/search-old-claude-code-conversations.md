---
description: 'How to search old Claude Code conversations: the built-in resume picker, grep over the transcript files, and local indexed search with Mozuk.'
---

# How to search old Claude Code conversations

You remember that Claude Code and you solved something a few weeks ago. You do not remember which project, which session, or the exact words. Here are the options, from simplest to most capable.

## 1. The resume picker

Run `claude --resume`, or `/resume` inside a session. The [sessions documentation](https://code.claude.com/docs/en/sessions) describes both: the first opens a session picker and the second switches to another session from inside the current one.

This is the right tool when you know roughly when the session happened and what it was called. It is a poor search tool: it lists sessions, not what was said inside them, and it only shows sessions Claude Code still has. By default those are removed after a cleanup period; see [Claude Code deletes old sessions](claude-code-deletes-old-sessions.md).

## 2. grep the transcript files

Sessions are JSONL files under `~/.claude/projects/<project>/`, per the [sessions documentation](https://code.claude.com/docs/en/sessions). Plain text search works on them.

On Linux or macOS:

```bash
grep -ril "refund" ~/.claude/projects | head
```

On Windows PowerShell:

```powershell
Get-ChildItem $HOME\.claude\projects -Recurse -Filter *.jsonl | Select-String -Pattern "refund" -List | Select-Object Path
```

This finds the files, and it is free. The weaknesses are real, though:

- Each line is one JSON event, so a hit is a huge line with escaped quotes and newlines.
- Tool output (file contents, command results) is in the same files, so common words match everywhere.
- There is no ranking. The file with the decision and the file that merely mentions the word look the same.
- The format is internal and can change between versions, so scripts that parse it can break.
- It only covers transcripts that still exist.

For a single known keyword it is often enough. For "what did we decide about X", it is slow.

## 3. A local index with ranking

An index reads the transcripts once, stores the text in chunks, and answers queries fast, ranked by relevance. The index can combine two methods: keyword matching, which finds exact terms, and embeddings, which find text with the same meaning but different words, such as "refund" and "money back".

[Mozuk](../index.md) does this on your machine:

1. `mozuk archive` stores your transcripts in a compressed archive, with recognized secrets replaced by a marker.
2. `mozuk history index` builds the search index. Keyword search works right away. Search by meaning needs [Ollama](https://ollama.com/) with the `bge-m3` model, and Mozuk says so when it is missing instead of failing.
3. In Claude Code, the `mozuk_history` MCP tool lets Claude search while you work. Ask "what did we decide about refunds?" and it returns short hits with a date, a project and an id. `mozuk_get` reads one hit in full, in pages.

When a match is weak, the answer says it is weak instead of guessing.

## Which one to use

| Situation | Use |
|---|---|
| You know the session and it is recent | the resume picker |
| You know one exact word and need to find the file | grep |
| You need the decision or fix, in your own words, from any project | an index such as Mozuk |
| The session is older than the cleanup period | an archive, since the original is gone |

## Limits

Mozuk is an alpha, tested on Windows and Linux. macOS is untested. Search quality depends on what was said in the sessions, and the scrubber can miss secrets, so keep the archive private. The [privacy page](../privacy.md) lists what is stored where, and the [quickstart](../quickstart.md) gets you running.
