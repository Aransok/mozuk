---
description: "Install Mozuk, connect it to Claude Code and search your past sessions in five steps. It works without Ollama, by keyword."
---

# Quickstart

Mozuk v0.1.0a4 is an alpha, developed on Windows. CI passes on Windows, macOS and Linux. It has not been tried on a real Mac yet.

## What you need

- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Claude Code, with transcripts in `~/.claude/projects/`
- Optional: [Ollama](https://ollama.com/) for search by meaning (keyword search works without it)
- Optional: [restic](https://restic.net/) for backups (on Windows: `winget install restic.restic`)

## One command

```bash
uv tool install mozuk
mozuk setup
```

Prefer pip? `pip install mozuk` works too (Python 3.11+).

`mozuk setup` goes through the steps below in one run and asks before every change; the default answer is No.
`mozuk setup --dry-run` shows the whole plan and changes nothing; `mozuk setup --yes` answers yes to everything, for
scripted installs. It also offers two things the steps below leave to you: raising Claude Code's
`cleanupPeriodDays` (backup of `settings.json` first, diff shown), and `ollama pull bge-m3` when Ollama is installed.
A rerun skips what is already set.

## The same, in five steps by hand

1. Install the program:
   ```bash
   uv tool install mozuk
   ```
2. Connect it to Claude Code. The plugin adds the hooks (archive and handoff at session start, the live index after
   each turn); the MCP server gives Claude the `mozuk_history` tool.
   ```bash
   claude plugin marketplace add Aransok/mozuk
   claude plugin install mozuk@mozuk
   claude mcp add --transport stdio --scope user mozuk -- mozuk-mcp
   ```
3. Archive your sessions and import them into the search index. It also writes the honest-mode rules to
   `~/.claude/rules/`. With little free RAM the import still runs, by keyword only, or waits for a later session start.
   ```bash
   mozuk install
   ```
4. Check the setup. Every failed row comes with the exact command that fixes it. WARN rows are advice; SKIP rows
   are features you have not set up yet, such as backups.
   ```bash
   mozuk doctor
   ```
5. Optional, search by meaning. The first index needs 3.8 GB of free RAM ([why](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md)).
   Works without Ollama (keyword search). Install Ollama for semantic search, then run `mozuk history index` to upgrade.
   ```bash
   ollama pull bge-m3
   mozuk history index
   ```

Then open a new Claude Code session and ask "what did we do last week?".

**Memory and disk (conservative floors).**
`mozuk install` wants 1 GB of free RAM; below that it waits and finishes at a later session start. ([measured](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
Embedding, which gives search by meaning, wants 3.8 GB free. ([measured](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
With less, or with Ollama not running, Mozuk indexes by keyword only and says so (`mozuk doctor` shows an `embeddings` line).
The next `mozuk history index` with enough RAM adds the embeddings.
The floors are set above what was measured: about 1.3 GB in total (Mozuk plus the Ollama model) to embed a small archive of 80 sessions. ([measured](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
A keyword-only import took about 0.1 GB. ([measured](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
Disk: the data folder was about 14 times the size of the transcripts in that small test, mostly the embedding vectors. ([measured](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
A keyword-only index was about 2 times. ([measured](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md)) Keep a few GB free for a large history.

## Try it without your own data

`mozuk demo` builds a small made-up history (three fake projects, a reversed decision, an old bug fix) in its own folder
and runs a few example questions and a session handoff on it. It never reads or writes your real history.

```bash
mozuk demo
mozuk demo ask "what did we decide about the cart database?"
mozuk demo handoff trail-map
mozuk demo clean
```

## More

**Archive by hand.** `mozuk archive` copies new transcript bytes into the archive; the session-start hook already
runs it in the background. `--since YYYY-MM-DD` limits a run to files changed on or after a date.

**Keep old sessions.** Claude Code deletes transcripts after `cleanupPeriodDays` ([30 by default](https://docs.claude.com/en/docs/claude-code/settings)). `mozuk doctor`
warns when it is low; set `"cleanupPeriodDays": 3650` in `~/.claude/settings.json`.
**Warning:** Claude Code's own session files stay unscrubbed, so a token pasted by mistake can sit there in plain text
for as long as this setting allows. Sessions Mozuk has archived are kept whatever the value is, so a shorter value
(30 to 90 days) is fine while archiving runs. `mozuk setup` asks for a number of days (`y` keeps 3650, `n` skips), and
`mozuk doctor --fix-cleanup` shows the same warning.

**Back up.** Backups need [restic](https://restic.net/) (optional):

- **Windows** `winget install restic.restic`
- **macOS** `brew install restic`
- **Linux** `sudo apt install restic` (Debian, Ubuntu)

The first `mozuk backup` creates the restic password entry in your credential store.
Each run snapshots the databases and the archive into an encrypted restic repository, a local
folder by default.

```bash
mozuk backup
```

**Restore.** Restore the latest snapshot into an empty folder. Mozuk runs an integrity check on
every database, compares archive file counts and prints a pass or fail table.

```bash
mozuk restore --to <empty-folder>
```

## Forge (in progress)

Forge needs the `forge` extra and a local Ollama with `bge-m3`:

```bash
uv tool install "mozuk[forge]"
ollama pull bge-m3
mozuk forge status
```

`mozuk forge status` shows skill usage, outcomes and flags. The `mozuk_rules` MCP tool runs as a
stdio server with `python -m mozuk.mcp_server`. The other Forge commands (`label`, `tune`,
`judge-check`, `report`, `mine`) are described in the [Architecture](architecture.md) page.

## Configuration

Config lives in `~/.mozuk/config.toml` (or the path in `MOZUK_CONFIG`). The data folder defaults
to `~/.mozuk/data/` and can be moved with `MOZUK_DATA`.

### Handoff notes (opt-in)

Some sessions write a note for the next one, such as `HANDOFF.md`. Mozuk can make those notes searchable:

```toml
[history]
note_files = ["HANDOFF.md", "NOTES.md", "DECISIONS.md"]
```

The next `mozuk history index` picks them up from the archive. What to know:

- Only the Write tool counts: the full file a session wrote. Edits are partial diffs and stay out.
- Each hit starts with `note snapshot from <date>: <file>; the file on disk may be newer`. A note is what a session
  wrote that day, not the file as it is now.
- A note is model-written, so it never ranks above your own messages or a decision. When a note and a chat line or a
  decision disagree, the answer shows both with dates and a `NOTE CONFLICT` line, and picks no winner; only a decision
  you confirmed is listed first.
- Notes go through the same scrubber as every chunk, but a secret written as a plain sentence or an email address is
  not caught. Each note is cut at 20 KB ([`NOTE_CAP`](https://github.com/Aransok/mozuk/blob/main/src/mozuk/history.py)).
- Up to 20 file names ([`NOTE_FILES_MAX`](https://github.com/Aransok/mozuk/blob/main/src/mozuk/history.py)), matched on the file name only, any case. `mozuk doctor` warns about entries it ignores.
