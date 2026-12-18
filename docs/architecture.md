---
description: "How Mozuk is built: the archive, the history index, the hooks and the MCP server, and where its data lives on disk."
---

# Architecture

<svg class="mz-flow" viewBox="0 0 780 668" role="img" aria-labelledby="ar-title"><title id="ar-title">Transcripts go to mozuk archive, which feeds the sessions.brain index and restic backups. Forge reads the index, serves rules through the mozuk_rules MCP tool and drafts skills that reach the playbook plugin only after your approval.</title><defs><marker id="ar-ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto"><path class="ah" d="M0 0L10 5L0 10z"/></marker></defs><rect class="box" x="200" y="0" width="300" height="64" rx="10"/><text class="t" x="350.0" y="28.0" text-anchor="middle">Claude Code transcripts</text><text class="s" x="350.0" y="48.0" text-anchor="middle">~/.claude/projects</text><rect class="box" x="200" y="104" width="300" height="64" rx="10"/><text class="t" x="350.0" y="132.0" text-anchor="middle">mozuk archive</text><text class="s" x="350.0" y="152.0" text-anchor="middle">scrub secrets, compress, append-only</text><rect class="box" x="540" y="104" width="220" height="64" rx="10"/><text class="t" x="650.0" y="132.0" text-anchor="middle">restic backup</text><text class="s" x="650.0" y="152.0" text-anchor="middle">local folder or your remote</text><rect class="box" x="200" y="208" width="300" height="64" rx="10"/><text class="t" x="350.0" y="236.0" text-anchor="middle">sessions.brain index</text><text class="s" x="350.0" y="256.0" text-anchor="middle">parser, embeddings</text><rect class="box" x="200" y="312" width="300" height="64" rx="10"/><text class="t" x="350.0" y="340.0" text-anchor="middle">Forge</text><text class="s" x="350.0" y="360.0" text-anchor="middle">outcome scoring, pattern mining</text><rect class="box box-end" x="20" y="416" width="280" height="56" rx="10"/><text class="t" x="160.0" y="450.0" text-anchor="middle">mozuk_rules MCP tool</text><rect class="box" x="440" y="416" width="280" height="56" rx="10"/><text class="t" x="580.0" y="450.0" text-anchor="middle">skill drafts</text><rect class="box" x="440" y="512" width="280" height="56" rx="10"/><text class="t" x="580.0" y="546.0" text-anchor="middle">your approval</text><rect class="box" x="440" y="608" width="280" height="56" rx="10"/><text class="t" x="580.0" y="642.0" text-anchor="middle">playbook plugin</text><path class="a" d="M350 64 L350 100" fill="none" stroke-width="2" marker-end="url(#ar-ah)"/><path class="a" d="M500 136 L536 136" fill="none" stroke-width="2" marker-end="url(#ar-ah)"/><path class="a" d="M350 168 L350 204" fill="none" stroke-width="2" marker-end="url(#ar-ah)"/><path class="a" d="M350 272 L350 308" fill="none" stroke-width="2" marker-end="url(#ar-ah)"/><path class="a" d="M300 376 L180 412" fill="none" stroke-width="2" marker-end="url(#ar-ah)"/><path class="a" d="M400 376 L560 412" fill="none" stroke-width="2" marker-end="url(#ar-ah)"/><path class="a" d="M580 472 L580 508" fill="none" stroke-width="2" marker-end="url(#ar-ah)"/><path class="a" d="M580 568 L580 604" fill="none" stroke-width="2" marker-end="url(#ar-ah)"/><path class="a" d="M440 636 L160 636 L160 476" fill="none" stroke-width="2" stroke-dasharray="6 6" marker-end="url(#ar-ah)"/></svg>

Mozuk has two layers. The **archive** (Phase 1, built) keeps a safe, scrubbed copy of every
session. **Forge** (Phase 2, in progress) reads only that archive and learns from it.

## Archive

`mozuk archive` copies every file under `~/.claude/projects/` (main transcripts, `subagents/`,
`workflows/` and `tool-results/`) into `~/.mozuk/data/archive/<yyyy>/<mm>/<session-id>/`, keeping
the same relative paths, compressed with zstd.

- **Incremental and append-only.** State lives in `archive/index.sqlite`. A transcript that grew is
  archived by appending only its new bytes as a new zstd frame. A file that was rewritten (not
  appended) is stored as a new version; the old one is never overwritten. A source file that
  disappears never removes anything from the archive.
- **Crash-safe.** Each step appends a frame, syncs it to disk, then commits the new offsets in one
  SQLite transaction. On start, any archive file longer than its recorded size is cut back, so a
  crash never loses, duplicates or corrupts lines. Only complete lines are read, so a line Claude
  Code is still writing waits for the next run.
- **Scrubbed first.** Every text line passes the secret scrubber before it is compressed and written. Binary files
  are not stored, only their name, size and hash.
  See [Privacy](privacy.md).
- **Delegation links.** Each subagent run is matched to the parent's `Agent` or `Task` call (the
  prompt) and to its report, and stored in a `delegation_link` table. A run that failed, was killed
  or was cut off is labelled `unknown`; nothing is guessed.
- **Definition snapshots.** Skills, agents and `CLAUDE.md` files are stored by content hash in
  `archive/definitions/`, and each session records which versions were active when it was first archived.
- **Hook.** The bundled plugin's SessionStart hook runs `mozuk hook session-start`, which starts the
  archive in the background and exits at once without failing the session.

## Backup and restore

`mozuk backup` takes a consistent `VACUUM INTO` snapshot of every database, copies the archive into
`snapshots/` and runs `restic backup` with the tag `mozuk`. Retention is 7 daily, 4 weekly and 12 monthly snapshots ([`RETENTION`](https://github.com/Aransok/mozuk/blob/main/src/mozuk/backup.py)).
The default repository is a local folder outside `~/.mozuk`; S3 is an optional backend. The restic
password and any S3 keys are kept only in the system credential store through `keyring`.

`mozuk restore --to <dir>` pulls the latest snapshot into an empty folder, runs
`PRAGMA integrity_check` on each database, compares archive file counts and prints a pass or fail table.

## Doctor

`mozuk doctor` checks Python, `zstandard`, restic, the credential store entry, the Claude Code
`cleanupPeriodDays` setting, the age of the last archive and backup, and free disk space. Each
failed row prints the command that fixes it.

## Forge (in progress)

Forge reads the archive, never the live transcripts, and writes its tables into `sessions.brain`.

**Parser.** Builds `session`, `request`, `correction`, `outcome_signal`, `decision` and `delegation`
rows. A request is a real user message that starts or redirects a task; approvals, tool results,
hook and system text, command wrappers and subagent messages are skipped. Corrections are user
messages that reject or fix the previous assistant turn. English and Bulgarian are both handled.
Parsing is incremental by archive file hash and versioned, so a parser change rebuilds cleanly.

**Embeddings.** An `Embedder` interface with an Ollama backend on localhost and a cache keyed by
model name, model digest and text. The default model is bge-m3, chosen for its cross-language
score in a Bulgarian and English bake-off ([numbers](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md)).

**Scoring.** Each session gets outcome signals: commit made, tests passed, clean finish, rollback,
abandoned and error loop. Sessions and delegations are scored from them.
`mozuk forge label` samples sessions for labels (Haiku pre-labels them, you confirm or flip),
`mozuk forge tune` fits the weights as advice only, and `mozuk forge judge-check` has Haiku check
the request and correction extraction. Results stay provisional until enough human labels or
monthly feedback calibrate them.

**Rules search.** The `mozuk_rules(task)` MCP tool indexes your playbook rules, skills, agents,
catalog and ideas by heading section. It fuses keyword search (SQLite FTS5) with vector search and
returns the few sections that fit the task, with file path and heading, not whole files.

**Skill usage.** `mozuk forge status` shows, per skill, how often it loaded, the outcome while it was
active against a baseline, and corrections. It flags skills that look unused or need an update. It
never changes a skill.

**Monthly report.** `mozuk forge report` writes a numbers-only report from a fixed template, with a
deny-list check so no text from sessions gets in. It is pushed only with `--push` to a remote you configure
(`lab_remote`, no default), and any other remote is refused.

**Pattern mining (under way).** `mozuk forge mine` clusters request embeddings with HDBSCAN, checks
which patterns existing skills already cover, ranks the rest and looks at what good delegation
prompts have in common. It prints counts only.

**Skill drafting and approval (planned).** For top patterns, Forge will build a scrubbed, size-capped
packet of good example sessions, corrections and relevant rules, and ask Haiku through `claude -p`
(or a local model) for a `SKILL.md` draft. Drafts are capped per week, and a rejected pattern is not
proposed again for a while. You approve or reject drafts in plain words in Claude Code; an approved
skill goes into your playbook's `forge` plugin, and can be rolled back.

## Where the specs are

- Phase 1 spec and its [verification table](_research/numbers.md#verification-status-spec)
- Phase 2 spec
