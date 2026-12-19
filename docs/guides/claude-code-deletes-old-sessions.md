---
description: "Claude Code deletes old session transcripts after a cleanup period. How cleanupPeriodDays works, how to change it, and how to keep a copy."
---

# Claude Code deletes old sessions: cleanupPeriodDays explained

You go looking for a conversation from last month, the one where you worked out why the import job failed, and it is gone. You did not delete it. Claude Code did.

## What happens

Claude Code stores each session as a JSONL file at `~/.claude/projects/<project>/<session-id>.jsonl`, as the [sessions documentation](https://code.claude.com/docs/en/sessions) describes. The same page warns that the entry format is internal and changes between versions.

Those files do not stay forever. The [directory reference](https://code.claude.com/docs/en/claude-directory) says Claude Code deletes the files in its cleanup paths once they are older than `cleanupPeriodDays`. The default is 30 days and the minimum is 1, and setting `0` fails with a validation error. The cleanup covers transcripts and also subagent transcripts, saved tool results and file history. Auto memory files are excluded, according to the [memory page](https://code.claude.com/docs/en/memory).

Files past the limit are simply removed, so a session can be there one day and gone the next, and `claude --resume` cannot open what is no longer on disk ([sessions](https://code.claude.com/docs/en/sessions)).

## Check your setting

Open `~/.claude/settings.json`. If there is no `cleanupPeriodDays` key, you are on the [default](https://code.claude.com/docs/en/claude-directory).

## Keep sessions longer

Set a larger number in your user settings:

```json
{
  "cleanupPeriodDays": 3650
}
```

That is about ten years. The official pages state the default and the minimum but no upper limit, so treat the value as a practical choice, not a documented maximum.

The trade-off is disk space and privacy. Transcripts contain everything you typed and everything tools printed, including file contents and sometimes secrets. Keeping them for years means keeping that for years.

Claude Code's own session files stay unscrubbed, so a token pasted by mistake can sit there in plain text for as long as this setting allows. Sessions Mozuk has archived are kept whatever the value is, so a shorter value (30 to 90 days) is fine while archiving runs. `mozuk setup` asks for a number of days; `y` keeps 3650 and `n` skips.

## Keep a copy outside Claude Code's control

Raising the number protects you from the cleanup. It does not protect you from a disk failure, a reinstall, or a settings file that gets reset. If the history matters, keep a second copy:

- Copy `~/.claude/projects` to a backup folder on a schedule. Simple, but the copy is as large as the originals and as sensitive.
- Use a tool that archives transcripts as they appear. [Mozuk](../index.md) does this: it stores every transcript in a compressed, append-only archive on your own disk, so sessions stay available after Claude Code cleans them up. Before writing, it replaces secrets it recognizes (API keys, tokens, private keys, connection strings, passwords) with a marker. The matching is pattern based and can miss some, so do not treat the archive as safe to share.

Mozuk's `mozuk doctor` command also checks `cleanupPeriodDays` and prints the exact line to add when the value is low.

## What archiving does not do

An archive is a safety net, not a way to resume. Claude Code can only resume sessions it still has. To use old history, you search the archive for the decision or the fix and bring that text into a new session. See [searching old conversations](search-old-claude-code-conversations.md).

## Short version

1. Check `~/.claude/settings.json` for `cleanupPeriodDays`.
2. Raise it if you want older sessions to stay resumable.
3. Keep a second copy somewhere Claude Code does not clean.
4. Remember that long-lived transcripts hold sensitive text.

Mozuk is an alpha, tested on Windows and Linux; macOS is untested. The [quickstart](../quickstart.md) shows how to start archiving.
