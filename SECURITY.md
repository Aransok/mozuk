# Security policy

## Report a vulnerability

Please report privately. Do not open a public issue.

Use "Report a vulnerability" in GitHub Security Advisories:
https://github.com/Aransok/mozuk/security/advisories/new

Include the version or commit, your operating system, steps to reproduce and
the impact. Do not attach real transcripts or real secrets; use made-up data.

## Supported versions

| Version | Security fixes |
|---|---|
| 0.1.x (latest) | yes |
| older, or unreleased branches such as `next` | no |

## What Mozuk stores locally

Mozuk reads your Claude Code data and writes copies on your own machine.

| What | Default place | Protection |
|---|---|---|
| Archived transcripts, subagent traces and tool output | `~/.mozuk/data/archive/` | zstd compressed, secrets scrubbed from text files before writing. Compression is not encryption |
| Binary files from sessions (for example images and PDFs) | not stored | only their name, size and hash are kept |
| Index, definition snapshots (agents, skills, `CLAUDE.md`) and logs | `~/.mozuk/data/` | not encrypted |
| Session database built by `mozuk forge` | `~/.mozuk/data/sessions.brain` | not encrypted |
| Settings | `~/.mozuk/config.toml` | plain text |
| Backups made by `mozuk backup` | a local restic repository (S3 is optional) | encrypted by restic |
| restic password and any S3 keys | the operating system keyring | handled by the keyring |
| Secret-marker key (32 random bytes) | the operating system keyring, else `~/.mozuk/data/marker.key` (user only) | never leaves the machine |

Secret scrubbing is pattern based and can miss a secret. Treat the data folder
as sensitive.

Some `mozuk forge` labelling and checking commands send session summaries to
Claude through your own `claude` command line tool. An S3 backup backend, if
you set one up, sends encrypted backups to that storage.
