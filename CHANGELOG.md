# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0a6] - 2026-12-29

### Fixed

- Two processes writing the search index at once could leave the keyword index damaged ("database disk image is
  malformed" on some searches). `mozuk doctor` now finds this and `mozuk doctor --rebuild-search` repairs it. Run
  `mozuk doctor` once after updating: the update stops new damage but does not repair old damage.
- Browser captures arriving together now write the search index one at a time, and on Windows a capture no longer
  fails when another one is reading the lock file at the moment it is removed.
- `mozuk doctor` no longer tells you to just delete a damaged archive file. It says to rebuild it or restore a good
  copy first, and to delete only after you have a complete copy.

## [0.1.0a5] - 2026-12-28

### Security

- Some passwords were stored without being hidden. A value after a name with `key`, `secret`, `token` or `password` in it was taken for code when it began like a call, for example a word followed by `(`, or `@(`. A password of that shape stayed readable in the archive, the search index and the summaries.
- All earlier versions are affected: 0.1.0a1 to 0.1.0a4.
- What to do: update, then run `mozuk archive --rescrub` to see the counts, and `mozuk archive --rescrub --apply` to hide what it finds. `--apply` also rebuilds the search index and parsed sessions and removes the summaries of rewritten sessions (they are made again later).
- Not reached by this: backups made earlier (restic snapshots, copies of the data folder), set-aside copies in `archive/damaged/`, and reports, drafts or exports written earlier. They can still contain the text. Change any password that was stored this way.
- Still not hidden, for example: a value under 8 characters, one with a space in it, one of only digits or only letters (a long all-lowercase passphrase is hidden), one that starts with `$`, `%`, `{` or `<`, or one containing a word such as `example` or `dummy`.

### Fixed

- A damaged archive file no longer stops archiving. The short file is moved to `archive/damaged/` byte for byte and rebuilt from the original transcript; if the original is gone, the file stays where it is and is named. Every other file is archived in the same run.
- One writer at a time: a lock on `archive/write.lock` stops parallel runs from writing the same archive file, the cause of the damage.
- Parallel runs could also store parts of a session twice. a5 stops that; repairing files that already hold repeats comes in the next version. Nothing is missing from them.
- `mozuk doctor` fails with the first damaged file and the last good run; session start prints one line when files were set aside.
- Prices: `claude-opus-5-6` added, so its cost is no longer shown as unknown.
- Prices: `claude-sonnet-5-6` added. The aliases `opus` and `sonnet` now mean 5.6, the newest of each.

## [0.1.0a4] - 2026-12-18

- `mozuk mcp` starts the MCP server on stdio, the same server as `mozuk-mcp` (which keeps working). It is the launch command for the official MCP Registry entry (`server.json`, `uvx mozuk mcp`).
- A locked OS keyring (a macOS Keychain waiting for a click) no longer stalls Mozuk: key lookups give up after 10 s and use the key file in the data folder. The 10 s timeout is untested on a real Mac: the public CI sets keyring's fail backend on macOS, so it does not exercise it.
- `mozuk setup` and `mozuk doctor --fix-cleanup` now warn before asking about `cleanupPeriodDays`: Claude Code's own session files stay unscrubbed, so a token pasted by mistake can sit there in plain text for as long as the setting allows, while sessions Mozuk has archived are kept whatever the value is. The prompt takes `y` (3650), `n` (skip) or a number of days (a whole number above 0; under 30 gets a warning). Docs (EN and BG) carry the same warning.

## [0.1.0a3] - 2026-12-18

- Capture (browser extension for claude.ai, opt-in): messages keep their real order and times; a backfill matches existing records by id, then exact text, then start of text, and the host log counts each (`by_id`, `by_fp`, `by_head`); attachment-only messages are stored as `[attachment: name (kind)]` (names only, never file content); deduped archives keep line pointers correct.
- `mozuk forge report` no longer has a default remote and no longer pushes by default. It writes the numbers-only report locally; it pushes only with `--push` and a `lab_remote` in `config.toml` that matches `origin` (refused otherwise, with the way to configure it). The deny-list scan still runs on write and on push. `--no-push` is gone (not pushing is the default); the scheduled-task XML adds `--push` only when `lab_remote` is set.
- `mozuk doctor` has a `scrub rules` row: the archive keeps the hash of the scrub rules it was last scrubbed with (`archive/scrub-rules.json`, set by a first archive and by `mozuk archive --rescrub --apply`); when the rules change it warns and suggests `mozuk archive --rescrub`. An archive from before the record shows the same WARN (no record).
- Opt-in note indexing: `[history] note_files` makes handoff notes written with the Write tool searchable, each with its snapshot date; a note never ranks above chat or a decision, and a disagreement shows a `NOTE CONFLICT` line.
- `mozuk setup`: one interactive command from install to a healthy `mozuk doctor` (data folder, `cleanupPeriodDays` with backup and diff, rules, plugin and MCP, Ollama and `bge-m3`, archiving the sessions still on disk); asks before every change, `--dry-run` and `--yes`.
- Safety: archived text cannot give orders (role tags broken, order-like lines marked `[quoted]`); decision lines show date, source and id, `unconfirmed` without your yes; the index records its embedding model and refuses to mix (`mozuk history index --rebuild-vectors`); CI on Python 3.13 and macOS required.
- `mozuk decisions-md`: a project's decisions as DECISIONS.md (current, and reversed ones with what replaced them); `--write` only over a file Mozuk made.
- `mozuk why <file>`: why is this file like this, from the decisions that name it, its git commits and the sessions that mention it, newest first.

- `mozuk wrapped` behind `[wrapped] enabled` (off by default): a 1200x630 card of your month or year (sessions, streak, decisions, errors fixed, busiest hour). Counts only; you approve each line and each project name.

- F7: Mozuk survives compaction behind `[f7] enabled` (off by default): a PreCompact hook indexes the session and steers the summary; the handoff after a compact says so.
- Secret pointers behind `[secrets] enabled` (off by default): scrubbed values park in the OS keyring for `mozuk secrets review`; kept ones show to Claude as a name and a place, never the value.
- Forge G behind `[forge] guide` (off by default): finds what you liked, rejected and set as rules in your sessions, drafts a short working guide per project, and writes only the lines you approve into that project's CLAUDE.md. Runs weekly by itself.
- `mozuk demo`: try Mozuk on a bundled synthetic history in its own folder (F6).
- F4 coverage health behind `[f4] enabled` (off by default).
- `mozuk ask` behind `[ask] enabled` (off by default): answers from your history with a local Ollama model, citing its sources; uncited answers become "not found"; without Ollama it lists the closest records.
- Asset vault behind `[assets] enabled` (off by default): `mozuk assets add/find/get/uses/rebuild` and the `mozuk_assets` MCP tool. Parts (wheel, door) and assemblies (bus) with snap points, versions, compressed GLBs (never accepted if triangles are lost); backups keep scripts and skip GLBs.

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
