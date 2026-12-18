# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0a2] - 2026-12-18

### Fixed

- A damaged `models.lock` (for example zero-filled after a crash) made every new search query fail with `JSONDecodeError` in `mozuk_history` and auto-recall. The file is now rewritten instead.

### Changed

- CI runs on Python 3.11, 3.12 and 3.13, and macOS is a required job.
- Docs: launch post and "The first 24 hours after the alpha" on the blog (English and Bulgarian).

## [0.1.0a1] - 2026-12-17

Alpha: tested on Windows and Linux (fresh install and full suite). macOS is untested.

### Fixed

- `mozuk_history` answers are compact by default (date, project, source, id, file paths, snippet of at most 300 chars; 2 KB for k=4, under 4 KB always). context-mode replaces any tool result over 4,096 B with a search stub, so long answers never reached the model. `[history] compact = false` turns the cap off. `mozuk_get` answers in pages under 4,000 B (`page` parameter, "page N of M"). `mozuk doctor` has a context-mode line. See docs/compatibility.md.

### Added

- History search: the `mozuk_history` MCP tool (hybrid keyword and local `bge-m3` embeddings, optional local
  reranker) marks weak matches as weak instead of guessing.
- Session-start handoff: the last task, newest decisions and next step for the repo you are in, printed at session
  start. An optional `.claude/notes.md` adds manual notes.
- Live index: a background Stop hook adds each new turn to the keyword index (Claude never waits on it).
- Optional live embedding (`live_embed = true` under `[history]`): new turns are embedded in batches of 32 right
  after the Stop hook, the model unloads after each batch, and nothing happens when Ollama or the model is missing.
- Recency questions ("what were we doing?") list the repo's recent sessions.
- Honest mode: `mozuk install` writes the rules pack to `~/.claude/rules/`; `mozuk install --no-honest` removes it.
- `mozuk doctor` checks that the hooks can find the `mozuk` command.
- `mozuk-mcp` command, a root plugin marketplace (`claude plugin marketplace add Aransok/mozuk`).
- Public export script with secret, personal-data, eval-text and dead-link checks.
- claude.ai data export import (`mozuk import-claude-ai`).
- Forge pattern mining (`mozuk forge mine`, `mozuk forge patterns`).
- Community files: contributing guide with a CLA, security policy, code
  of conduct, issue and pull request templates.
- CI, CLA check and documentation site workflows.
- `mozuk install` imports your Claude Code history. On low RAM it never fails: the import is deferred and runs in the
  background at a later session start.
- A "Report a bug" link and issue templates.
- `mozuk uninstall` removes what Mozuk added to Claude Code and keeps your data; `--purge` deletes the data after
  you confirm.
- Troubleshooting in the README.
- `mozuk archive --rescrub`: apply the current scrub rules to an existing archive (dry run unless `--apply`).

### Security

- Secret markers are keyed: `[SECRET:<type>:<hash8>]` now uses HMAC-SHA256 with a random local key (OS keyring, or a
  user-only key file), never a plain hash of the value. Older markers were a plain hash, which let a short password
  be guessed offline. `mozuk migrate-markers` (dry run) and `--apply` (restic snapshot first, never a prune) rewrite
  old markers. Snapshots made before the migration keep the old markers until you prune them.
- Binary files are no longer stored in the archive, only their name, size and hash. Non-UTF-8 text is decoded and
  scrubbed; before, it was stored raw.
- Recalled history is wrapped in a block that says it is data, not instructions.
- New scrub rules: `Bearer` tokens, Hugging Face tokens, `pass`/`auth`/`credential` keys, long lowercase passwords.
- The optional reranker is started on `127.0.0.1` explicitly.
- `uv.lock` is committed and the pre-push hook runs `pip-audit` on it.

### Changed

- `numpy` and `mcp` are core dependencies: a plain install could not start without them.
- License is GNU AGPL-3.0-or-later (was Apache-2.0 in the pre-release skeleton). Contributions need a CLA instead of a
  DCO sign-off. The name and logo are trademarks (TRADEMARKS.md).

### Fixed

- `mozuk doctor`: a missing restic is a warning until backups are set up, a short `cleanupPeriodDays` is a warning
  with the exact line to set, and an empty archive on a fresh install is OK.
- Scrubbing already-scrubbed text changes nothing.
- Text injected by the browser extension is no longer counted as a request.
- Windows: the background workers (session-start archive, Stop-hook worker, router warm-up) no longer flash console
  windows; they start with a hidden console that the programs they run share.
- Windows: a repo opened through an 8.3 short path (`C:\Users\NAME~1\...`) or a junction is the same project as its
  long path: the handoff, the router hook and labelling match on the long form. `mozuk history fix-projects` rewrites
  old index rows once (dry run unless `--apply`).

### Known limits

- Memory floors: `mozuk install` needs 1 GB of free RAM, embedding needs 3.8 GB (conservative; about 1.3 GB measured on a
  small archive). With less RAM, or without Ollama, chunks are indexed by keyword only and a later
  `mozuk history index` embeds them; `mozuk doctor` shows how many are still keyword-only.
- Tested on Windows and Linux (fresh install and full suite). macOS is untested in this alpha.
- History search needs Ollama with `bge-m3` for embeddings; without it, search is keyword only. Building the index
  needs 3.8 GB of free RAM.
- Only Claude Code sessions and claude.ai exports are read. The Cursor, Codex and ChatGPT importers are on the `next`
  branch, not in 0.1; Cursor's `agentKv` store is not read even there.
- Secret scrubbing is pattern based and can miss a secret.
- The marker key is one per user account (keyring entry `mozuk/marker-key`), not one per data folder.


## [0.0.1] - 2026-12-03

Initial scaffold, not published as a release.

### Added

- Python package and `mozuk` command line skeleton.
- Pre-commit checks with gitleaks and a private-data check.
- Apache-2.0 license.
