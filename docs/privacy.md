---
description: "What Mozuk stores, how it scrubs secrets with keyed markers, what can leave your machine, and how to delete everything."
---

# Privacy

Mozuk is built to keep your session history on your own machine. This page lists what is stored,
where, and the only ways data can leave.

## What is stored where

| What | Where |
|---|---|
| Config | `~/.mozuk/config.toml` (or the path in `MOZUK_CONFIG`) |
| Scrubbed, compressed archive of your transcripts | `~/.mozuk/data/archive/` |
| Archive state and delegation links | `~/.mozuk/data/archive/index.sqlite` |
| Definition snapshots (skills, agents, `CLAUDE.md`) | `~/.mozuk/data/archive/definitions/` |
| Forge tables and the rules index | `sessions.brain` in the data folder |
| Embedding cache | the data folder |
| Backup | your restic repository, a local folder by default |
| restic password and any S3 keys | your system credential store, through `keyring` |

None of it goes into git. The repository's pre-commit check blocks any path under `.mozuk/`, your
home path, user name and git email.

## Scrubbing

Every text line is scrubbed **before** it is written to disk, in main transcripts, subagent
transcripts, tool results, workflow journals and metadata files. The rules are adapted from
[gitleaks](https://github.com/gitleaks/gitleaks) and cover API keys (including `sk-ant-`, AWS,
GitHub and Stripe), JWTs, private key blocks, connection strings, passwords in URLs, and `.env`-style
`KEY=value` lines whose name contains SECRET, TOKEN, PASSWORD or KEY. A match is replaced with
`[SECRET:<type>:<hash8>]`. Logs record counts only, never values.

**The marker is keyed** ([code](https://github.com/Aransok/mozuk/blob/main/src/mozuk/markers.py)). `<hash8>` is the first 8 hex characters of HMAC-SHA256 of the value with a random 32-byte
key that only your machine has. The key lives in your OS keyring (service `mozuk`, name `marker-key`; Windows
Credential Manager on Windows), or, with no keyring, in `marker.key` in the data folder, readable by your user only.
The same value always gets the same marker, so you can still see that two sessions used one key, but nobody can test
guesses against the marker without your key. Without any key the marker is `00000000`: Mozuk never falls back to a
plain hash.

The rules live in `src/mozuk/scrub/rules.toml`, so you can add your own. Normal content such as git
commit hashes and UUIDs is left alone.

**Binary files** such as images and PDFs cannot be scrubbed, so they are not stored: the archive keeps only the
name, size and hash. Text in `utf-8`, `utf-16` with a byte order mark, `cp1251` or `latin-1` is decoded, scrubbed
and stored as UTF-8.

!!! warning "Known limits"

    The rules match known shapes. Emails, IBANs and a secret written in a plain sentence are not scrubbed.

    A password can also be missed when it is shorter than 8 characters, has a space in it, or stands after an unusual
    field name, such as `login=`. So treat the archive as private, and change a password you typed into a chat.

!!! warning "Old markers were weak"

    Before this fix the marker was a plain, unkeyed hash of the value: `sha256(value)`, first 8 hex characters ([history](https://github.com/Aransok/mozuk/blob/main/src/mozuk/markers.py)).
    Anyone with your archive, a backup or a reply Mozuk gave Claude could test guesses offline. That matters for
    short, human-chosen passwords (the password rules); long API keys are not at risk. `mozuk migrate-markers` shows
    how many old markers your data holds (a dry run, nothing written); `mozuk migrate-markers --apply` takes a
    restic snapshot first and then rewrites each old marker `h` to `HMAC(key, h)`, in the archive, the search
    indexes and the other data files. It never prunes snapshots, so **restic snapshots made before the migration
    keep the old weak markers until you prune them yourself** (`restic forget --prune` with your own policy).
    Claude Code's own transcripts in `~/.claude/projects` hold the raw values, not markers, until Claude Code deletes
    them after `cleanupPeriodDays`.

Archives made by an earlier version may still hold raw files: `mozuk archive --rescrub` shows what would change,
and `--rescrub --apply` rewrites them. Backup snapshots made before that still hold the old content until you
remove them with restic.

**Recalled history.** The handoff and the history tools wrap what they return in a `<mozuk-past-data>` block that
says it is data, not instructions. This lowers the risk that text from an old session is followed as an
instruction. It does not remove it.

## What can leave your machine

Nothing, unless you choose one of these:

1. **A remote backup.** restic encrypts every snapshot. By default the repository is a local folder.
   Data leaves only if you configure a remote backend such as S3.
2. **Optional Haiku calls.** `mozuk forge label --auto` and `mozuk forge judge-check` send a short,
   scrubbed and stripped summary of each sampled session (first request, last assistant words,
   signals found) to Haiku through `claude -p`. Each call is a fresh session, with no tools and no
   session persistence. Skill drafting (planned) will send a scrubbed, size-capped packet the same
   way, with your home path, user name and git email replaced, and a local model as the fallback.
   If you don't run these commands, nothing is sent.
3. **The monthly report push** (optional). `mozuk forge report` writes numbers only, checked against a
   deny-list, and writes it locally. It is pushed only when you run `mozuk forge report --push` to a git
   remote you configure (`lab_remote` in `config.toml`, no default), and it refuses any other remote. With no
   remote configured, nothing is pushed.

Embeddings are computed by Ollama on `127.0.0.1`; that traffic never leaves your machine.
Mozuk has no telemetry and makes no other network calls.

## Reporting a problem

If you find a secret pattern the scrubber misses or any other leak, report it privately as described
in [SECURITY.md](https://github.com/Aransok/mozuk/blob/main/SECURITY.md).
