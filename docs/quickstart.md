---
description: "Install Mozuk, connect it to Claude Code and search your past sessions in five steps. It works without Ollama, by keyword."
---

# Quickstart

Mozuk v0.1.0a2 is an alpha, developed on Windows. CI passes on Windows, macOS and Linux. It has not been tried on a real Mac yet.

## What you need

- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Claude Code, with transcripts in `~/.claude/projects/`
- Optional: [Ollama](https://ollama.com/) for search by meaning (keyword search works without it)
- Optional: [restic](https://restic.net/) for backups (on Windows: `winget install restic.restic`)

## Five steps

1. Install the program:
   ```bash
   uv tool install git+https://github.com/Aransok/mozuk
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

## More

**Archive by hand.** `mozuk archive` copies new transcript bytes into the archive; the session-start hook already
runs it in the background. `--since YYYY-MM-DD` limits a run to files changed on or after a date.

**Keep old sessions.** Claude Code deletes transcripts after `cleanupPeriodDays` ([30 by default](https://docs.claude.com/en/docs/claude-code/settings)). `mozuk doctor`
warns when it is low; set `"cleanupPeriodDays": 3650` in `~/.claude/settings.json`.

**Back up.** The first `mozuk backup` creates the restic password entry in your credential store.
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
uv tool install "mozuk[forge] @ git+https://github.com/Aransok/mozuk"
ollama pull bge-m3
mozuk forge status
```

`mozuk forge status` shows skill usage, outcomes and flags. The `mozuk_rules` MCP tool runs as a
stdio server with `python -m mozuk.mcp_server`. The other Forge commands (`label`, `tune`,
`judge-check`, `report`, `mine`) are described in the [Architecture](architecture.md) page.

## Configuration

Config lives in `~/.mozuk/config.toml` (or the path in `MOZUK_CONFIG`). The data folder defaults
to `~/.mozuk/data/` and can be moved with `MOZUK_DATA`.
