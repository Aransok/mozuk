<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/mozuk-logo-animated.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/brand/mozuk-logo-on-light-512.png">
    <img alt="Mozuk logo" src="docs/assets/brand/mozuk-logo-on-light-512.png" width="260">
  </picture>
</p>

<h1 align="center">Mozuk: offline memory for Claude Code</h1>

<!-- mcp-name: io.github.Aransok/mozuk -->

<p align="center">
  <b>Mozuk is an offline memory for Claude Code: it keeps every session on your own disk, scrubbed of secrets, lets Claude search it through an MCP server, and tells each new session where you left off.</b>
</p>

<p align="center"><b>Alpha (v0.1.0a4, 18 December 2026).</b> Tested on Windows and Linux (fresh install and full suite). macOS is untested. Something broke? <a href="https://github.com/Aransok/mozuk/issues/new/choose"><b>Report a bug</b></a>. See the <a href="CHANGELOG.md">changelog</a>.</p>

<p align="center">
  <a href="https://github.com/Aransok/mozuk/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Aransok/mozuk/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: AGPL-3.0-or-later" src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue.svg"></a>
  <a href="pyproject.toml"><img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-blue.svg"></a>
  <a href="https://github.com/sponsors/Aransok"><img alt="GitHub Sponsors" src="https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white"></a>
  <a href="https://buymeacoffee.com/doanidriz"><img alt="Buy Me a Coffee" src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black"></a>
  <a href="https://paypal.me/doancheto"><img alt="PayPal" src="https://img.shields.io/badge/PayPal-Donate-003087?logo=paypal&logoColor=white"></a>
  <a href="https://revolut.me/doantfot2"><img alt="Revolut" src="https://img.shields.io/badge/Revolut-Donate-0666EB?logo=revolut&logoColor=white"></a>
</p>

<p align="center">
  <img alt="Terminal demo on an invented project: a new Claude Code session says hi and Mozuk's handoff shows the last task, decisions and next step." src="docs/assets/handoff-demo.gif" width="760">
</p>
<p align="center"><sub>Recorded on an invented project, not real history.</sub></p>

The same handoff as text, as `mozuk demo handoff` prints it at the start of a session (invented data):

```text
mozuk handoff: last worked 2026-12-14
history indexed until 2026-12-16
last task: add a coupon code field to checkout
decision: We decided to switch the cart from SQLite to Postgres.
decision: We decided to use SQLite for the cart: one server, no extra service to run.
more: mozuk_history
```

<p align="center"><a href="https://aransok.github.io/mozuk/">Docs</a> | <a href="#quickstart">Quickstart</a> | <a href="#support">Support</a> | <a href="#license">License</a></p>

## What it does

- **Searches your history**: the `mozuk_history` MCP tool finds past sessions by keyword and
  local embeddings, and marks weak matches as weak instead of guessing.
- **Hands off between sessions**: at session start, Mozuk prints the last task, the newest
  decisions and the next step for the repo you are in. No command needed.
- **Indexes as you go**: a background Stop hook adds each new turn to the keyword index, so the
  next session can find it before the daily embedding run.
- **Archives** every Claude Code transcript, subagent run and tool result into a
  compressed, append-only archive, so nothing is lost when Claude Code cleans up old sessions.
- **Scrubs secrets** (API keys, tokens, private keys, connection strings, passwords)
  from text before it is written to disk. It is pattern based, so it can miss some. Binary files are not stored.
- **Links delegations**: each subagent run is tied to the prompt that started it and the
  report it returned.
- **Snapshots definitions**: the skills, agents and `CLAUDE.md` files that were active in each session.
- **Backs up** with encrypted [restic](https://restic.net/) snapshots and restores with an integrity check.
- **Checks itself** with `mozuk doctor`, which prints the exact fix command for anything wrong.
- **Forge (in progress)**: scores session outcomes, finds repeated requests, serves your
  playbook rules to the agent through the `mozuk_rules` MCP tool, and will draft skills
  that only land after you approve them.

Everything runs on your machine. See [Privacy](#privacy).

## Quickstart

> **Alpha.** Needs Python 3.11+, [uv](https://docs.astral.sh/uv/) and Claude Code. Search by meaning needs
> [Ollama](https://ollama.com/); without it, search works by keyword only.

Two commands:

```bash
uv tool install mozuk
mozuk setup
```

Prefer pip? `pip install mozuk` works too (Python 3.11+).

`mozuk setup` walks through every step and asks before each change (`--dry-run` shows the plan and changes nothing,
`--yes` answers yes for scripted installs): where the data folder lives, Claude Code's `cleanupPeriodDays` (Claude
Code deletes sessions after 30 days by default ([settings](https://docs.anthropic.com/en/docs/claude-code/settings)); setup offers 3650, backs up `settings.json` and shows the diff), the
honest-mode rules, the plugin and the MCP server, Ollama and `bge-m3` for search by meaning (optional), archiving the
sessions still on disk, and last `mozuk doctor`.

The same steps by hand, in order:

```bash
claude plugin marketplace add Aransok/mozuk
claude plugin install mozuk@mozuk
claude mcp add --transport stdio --scope user mozuk -- mozuk-mcp
mozuk install
mozuk doctor
```

A healthy `mozuk doctor` line looks like this one, copied from a real run:

```text
archive age         OK      newest 0.0 days old
```

Every line should read OK. WARN lines are advice, SKIP lines are features you have not set up (backups, for
example), and each FIX line gives the exact command to run. With little free RAM, `mozuk install` still runs the
import by keyword only, or waits for a later session start; nothing fails.

**Optional, search by meaning** (needs 3.8 GB of free RAM for the first index[^3]).
Works without Ollama (keyword search). Install Ollama for semantic search, then run `mozuk history index` to upgrade:

```bash
ollama pull bge-m3
mozuk history index
```

Then open a new Claude Code session and ask "what did we do last week?".

**Memory and disk (conservative floors).**
`mozuk install` wants 1 GB of free RAM; below that it waits and finishes at a later session start.[^3]
Embedding, which gives search by meaning, wants 3.8 GB free.[^3]
With less, or with Ollama not running, Mozuk indexes by keyword only and says so (`mozuk doctor` shows an `embeddings` line).
The next `mozuk history index` with enough RAM adds the embeddings.
The floors are set above what was measured: about 1.3 GB in total (Mozuk plus the Ollama model) to embed a small archive of 80 sessions.[^3]
A keyword-only import took about 0.1 GB.[^3]
Disk: the data folder was about 14 times the size of the transcripts in that small test, mostly the embedding vectors.[^3]
A keyword-only index was about 2 times.[^3] Keep a few GB free for a large history.

- `mozuk doctor` checks Python, restic, the credential store entry, your Claude Code cleanup
  setting, archive and backup age, free disk space, and that the hooks can find the `mozuk` command.
- `mozuk install` copies and scrubs your transcripts into `~/.mozuk/data/archive/` (`mozuk archive` does only that part); `mozuk history index` builds the search index.
- The plugin adds the hooks: the archive and the handoff at session start, and the live index after each turn.
- The MCP server gives Claude the `mozuk_history` tool.
- `mozuk install` writes the honest-mode rules to `~/.claude/rules/`: Claude checks your history
  before answering questions about past work and says so when the record is weak.

More in the [docs](https://aransok.github.io/mozuk/quickstart/).

**Switches** in `~/.mozuk/config.toml`:

- Honest mode is on by default. `mozuk install --no-honest` removes the rules.
- The session-start handoff is on by default. Turn it off with `enabled = false` under `[handoff]`.
- F7 (0.2, off by default): set `enabled = true` under `[f7]` and Mozuk catches each compaction: it indexes the session first and tells Claude, after the compact, where it left off.
- Embedding new turns right after they happen is off by default. Turn it on with `live_embed = true` under `[history]`;
  it needs Ollama with `bge-m3` and skips itself when less than `live_embed_min_ram_gb` (default 2.0) is free. ([default](src/mozuk/config.py))

**Optional reranker** (Windows with Ollama and an NVIDIA GPU). `mozuk rerank start` downloads
[bge-reranker-v2-m3 Q8_0](https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF) once (636 MB, Apache-2.0) into `~/.mozuk/data/models/`, starts the
llama-server that ships with Ollama on the CUDA backend at `http://127.0.0.1:8799` and checks it.
Turn it on by adding `rerank_url = "http://127.0.0.1:8799"` under `[history]` in
`~/.mozuk/config.toml`. If the server is slow (CPU) or down, search runs as before without it.

## How Mozuk differs from built-in or pack-based session memory

Compared with the session memory in [ECC](https://github.com/affaan-m/ECC) (affaan-m's agent harness for Claude Code, Codex and Cursor):

1. Capture: ECC's `/save-session` writes a summary when you run it. Mozuk archives every transcript on its own, so nothing depends on remembering to save.
2. Recall: ECC's vault and `/resume-session` read only what was written on purpose. Mozuk searches the raw history by keyword and local embeddings, and marks weak matches as weak.
3. Start of session: ECC loads the last saved file when you run `/resume-session`. Mozuk prints the last task, newest decisions and next step at session start in any repo with history, with no command.
4. Learning: ECC's instincts and `/learn-eval` turn patterns into skill files. Mozuk keeps the record (decisions with stance and contradiction flags) and proposes Forge skill drafts that you approve.
5. Privacy: both keep data on your machine. ECC's vault refuses known credential shapes on write, and Mozuk scrubs secrets before indexing. Mozuk has no team-sharing path yet; ECC's vault has a team scope meant for git.

## Architecture

```mermaid
flowchart TB
    T["Claude Code transcripts<br/>~/.claude/projects"] --> A["mozuk archive<br/>scrub secrets, compress,<br/>append-only"]
    A --> H["history index<br/>keyword + embeddings"]
    T -.->|"Stop hook,<br/>each turn"| H
    H --> M["mozuk_history MCP tool"]
    H --> SS["session-start handoff"]
    A --> I["sessions.brain index<br/>parser, embeddings"]
    I --> F["Forge<br/>outcome scoring,<br/>pattern mining"]
    F --> R["mozuk_rules MCP tool"]
    F --> D["skill drafts"]
    D --> P{"your approval"}
    P --> PB["playbook plugin"]
    PB -.-> R
    A --> B[("restic backup<br/>local folder or<br/>your own remote")]
```

1. **Archive.** A SessionStart hook starts `mozuk archive` in the background. New bytes of
   each transcript are scrubbed line by line, compressed with zstd and appended. A source file
   that disappears never removes anything from the archive.
2. **Search.** `mozuk history index` splits the archive into chunks with a keyword index and
   local `bge-m3` embeddings. The `mozuk_history` tool runs hybrid search and labels weak
   evidence; an optional local reranker reorders the top hits. The Stop hook appends new turns to
   the keyword index in a detached process, so Claude never waits on it.
3. **Hand off.** At session start the hook prints the last task, newest decisions and next step
   for the current repo, with the date the history was indexed until.
4. **Forge index.** Forge parses the archive (never the live transcripts) into `sessions.brain`:
   sessions, requests, corrections, outcome signals, decisions and delegations. Embeddings
   come from a local Ollama model on localhost.
5. **Learn.** Forge scores each session from outcome signals (commit made, tests passed,
   rollback, error loop, abandoned) and clusters repeated requests into patterns.
6. **Use.** The `mozuk_rules` MCP tool returns the few playbook rule sections that fit the
   current task. Skill drafts wait for your approval before they reach your playbook.
7. **Back up.** `mozuk backup` snapshots the databases and archive into an encrypted restic repository.

Details: [Architecture](https://aransok.github.io/mozuk/architecture/).

## Numbers

Measured on the author's own archive and test runs. Counts are rounded and aggregate.

- F5 auto-recall (built on `next`, not in 0.1): p95 349 ms in one warm session, 19 cue prompts. The 300 ms gate is not met, so it stays off by default for 0.2.[^6]
- History search, alpha: 42 of 45 answers correct (93%, hand-graded) when the answer was in the tool output; Sonnet answering from `mozuk_history` on 50 saved searches.[^5]
- 0 invented answers on 20 held-out questions that have no answer in the history (English and Bulgarian), run once.[^5]
- Real-world scale: ~900 sessions and ~360 subagent runs; ~4.7 GB of transcripts kept in a ~1.0 GB archive (~4.8x smaller).[^1]
- Secret scrubbing: 20 of 20 planted secrets replaced, no false positives on normal transcripts.[^2]
- Delegation linking: 354 of 354 completed subagent runs linked to their prompt and report; nothing guessed.[^2]
- A second archive run with no changes took 1.8 s at most (target under 10 s).[^2]
- Phase 1 test suite at sign-off: 116 passed, 0 failed, no test removed or weakened.[^2]
- Embedder: bge-m3 is the chosen default because it had the best Bulgarian and English cross-language score, 1.00, at 154.5 ms per text.[^3]
- Request and correction extraction, checked by a Haiku judge on 20 sessions (provisional): requests precision 0.85, recall 1.00; corrections precision 0.89, recall 0.74.[^4]

## Comparison

Mozuk works on your **session history**: it archives it, scrubs secrets before writing, and drafts skills and rules
from repeated requests that land only after your approval (Forge, in progress). Other tools work on code context or
on session memory in other ways. Each description below comes from that project's own README.

| Tool | Design | Source |
|---|---|---|
| **Mozuk** | Archives every Claude Code session; history search, session-start handoff; Forge drafts skills and rules for your approval (in progress) | [docs](https://aransok.github.io/mozuk/architecture/) |
| **claude-context** | Semantic code search over your codebase, as an MCP plugin. Needs an embedding provider and a vector database. | [repo](https://github.com/zilliztech/claude-context) |
| **Serena** | Symbol-level code retrieval and editing through language servers. Has a memory system. | [repo](https://github.com/oraios/serena) |
| **repomix** | Packs a repository into one file for an AI tool. Can also run as an MCP server. | [repo](https://github.com/yamadashy/repomix) |
| **claude-mem** | A second agent takes notes while you work; the next session starts with an index of past observations. SQLite storage, MCP search tools. | [repo](https://github.com/thedotmack/claude-mem) |
| **Project Intelligence** | Archives sessions, writes summaries, synthesizes project skills automatically every 2 sessions, and commits and pushes the knowledge to git. Uses the Anthropic API. | [repo](https://github.com/theaichimera/claude-code-project-intelligence) |
| **skill-distill** | A teacher model turns a good session into a skill for a student model, reruns the student (three trials per version), and the skill is done when you accept it. | [repo](https://github.com/sybil-solutions/skill-distill) |
| **skilldistill** | Reads Claude Code and Cursor transcripts, scores them, and drafts SKILL.md candidates for review. Offline by default. | [repo](https://github.com/palasht75/skilldistill) |
| **skill-molt** | A skill that reflects on a session with 5 questions, writes or updates a SKILL.md, runs 6 pass/fail checks, and saves nothing without your approval. | [repo](https://github.com/konippi/skill-molt) |
| **self-improving-agent** | Reviews Claude Code auto-memory and, after you approve, promotes lessons to CLAUDE.md or rules; can extract a pattern into a skill. | [repo](https://github.com/alirezarezvani/claude-skills/tree/main/engineering-team/self-improving-agent) |
| **pskoett-ai-skills** | Skills that collect learnings across sessions, write selected rules into CLAUDE.md after human approval, and turn them into regression eval cases. | [repo](https://github.com/pskoett/pskoett-ai-skills) |
| **SkillTrace** | Observability for skill usage: shows which skill files an agent read and how it attributed its work. | [repo](https://github.com/hideya/skilltrace) |

Checked on 2026-12-14; each line with a quote from its source is in [docs/_research/comparison.md](docs/_research/comparison.md).

## Privacy

- **Local only.** All data lives under `~/.mozuk/data/` (archive, history index,
  `sessions.brain`, embedding cache) and config in `~/.mozuk/config.toml`. None of it goes into git.
- **Scrubbed before write.** API keys (including `sk-ant-`, AWS, GitHub, Stripe), JWTs,
  private key blocks, connection strings, passwords in URLs and `.env`-style secrets are
  replaced with `[SECRET:<type>:<hash8>]` before a line reaches disk. Logs hold counts only.
  A fake password before and after, the second line copied from running the scrubber:
  ```text
  psql postgres://demo:not-a-real-password@localhost:5432/shop
  psql postgres://demo:[SECRET:connection-string:b3e5b90b]@localhost:5432/shop
  ```
  Binary files (images, PDFs and the like) cannot be scrubbed, so only their name, size and hash are kept.
  Emails, IBANs and a secret written in a plain sentence are not caught.
  After an upgrade, `mozuk archive --rescrub` shows what today's rules would change in an old archive.
- **Embeddings and search stay on your machine.** Mozuk talks only to Ollama and the optional
  reranker on `127.0.0.1`. The handoff and `mozuk_history` read the local index.
- **Backups are encrypted.** restic writes to a local folder by default. Data leaves your
  machine only if you configure a remote backend (S3 is optional). The restic password and any
  S3 keys live in your system credential store through `keyring`, never in config files or logs.
- **Optional Haiku calls.** `mozuk forge label --auto` and `mozuk forge judge-check` send a
  short scrubbed and stripped summary of each sampled session (first request, last assistant
  words, signals found) to Haiku through `claude -p`, in a fresh session with no tools and no
  session persistence. Planned skill drafting will send a scrubbed, size-capped packet the same
  way. Don't run these commands and nothing is sent.
- **No telemetry.** Mozuk makes no network calls of its own besides the ones above.

More detail: [Privacy](https://aransok.github.io/mozuk/privacy/). Found a leak? See [SECURITY.md](SECURITY.md).

## Roadmap

The alpha ships the archive, history search, the live index and the session-start handoff.
Forge (learning from sessions) is in progress. The full list is in [ROADMAP.md](ROADMAP.md).

## FAQ

**Does Mozuk send my transcripts anywhere?**
No. The archive, index and embeddings stay on your machine. The only data that can leave is an
encrypted restic backup if you set a remote, and short scrubbed summaries if you run the
optional Haiku commands. See [Privacy](#privacy).

**Why keep transcripts at all?**
Claude Code removes old sessions after its cleanup period. Mozuk keeps an append-only copy, and
`mozuk doctor` warns you if your cleanup setting is too short.

**Can I use it with claude-context, Serena or repomix?**
Yes. Those tools give the agent code context; Mozuk works on session history. They don't overlap.

**Do I need Ollama or a GPU?**
Not for the archive, scrubbing and backup: those need Python 3.11+ and restic. Building the
history index needs Ollama with the bge-m3 model; embeddings can run on the CPU. The optional
reranker needs an NVIDIA GPU. Forge also needs the `forge` extra.

**Which operating systems are supported?**
Mozuk is developed on Windows. A fresh install and the full test suite were also run on Linux, and CI runs the tests on Windows, macOS and Linux (Ubuntu). macOS is not tested yet.

**What if a secret gets past the scrubber?**
The rules are pattern-based (adapted from gitleaks) and live in `src/mozuk/scrub/rules.toml`,
so you can add your own. The archive never leaves your disk unless you set a remote backup.
If you find a pattern Mozuk misses, report it privately as described in [SECURITY.md](SECURITY.md).

**Can Forge change my skills on its own?**
No. Skill usage stats only flag skills that look unused or need an update. Skill drafting and
approval are not built yet; when they are, a draft reaches your playbook only after you approve it.

**Is it ready to use?**
It is an alpha. The archive, history search and handoff are tested on Windows and Linux; Forge is in progress.

## Troubleshooting

Run `mozuk doctor` first: it prints the fix command for what it finds.

**"restic not found".** restic is only needed for `mozuk backup` and `mozuk restore`. Install it with
`winget install restic.restic`, then open a new terminal. Until you set up backups, `mozuk doctor` only warns.

**`cleanupPeriodDays` warning.** Claude Code deletes old transcripts after this many days ([30 by default](https://docs.claude.com/en/docs/claude-code/settings)). Add
`"cleanupPeriodDays": 3650` to `~/.claude/settings.json`. Sessions Mozuk has already archived are kept either way;
sessions deleted before they were archived cannot be recovered.

**Low RAM, "history import deferred" or "keyword only".** `mozuk install` needs 1 GB of free RAM ([limits](src/mozuk/ram.py)).
With less, it installs the rules, exits without an error, and imports in the background at a later session start.
Between 1 GB and 3.8 GB[^3] it imports by keyword only: search works, search by meaning waits. Free some RAM, start Ollama
and run `mozuk history index` to add the embeddings. `--ignore-ram` embeds anyway, but the machine may start swapping
and become very slow.

**Ollama not running, "embedder unavailable: keyword results only".** Search still works, by keyword only. Start
Ollama, then run `ollama pull bge-m3` and `mozuk history index`.

## Uninstall

```bash
mozuk uninstall
```

It removes the honest-mode rules, the plugin and its hooks, the MCP server, any hook in `~/.claude/settings.json`
that runs Mozuk (a backup is saved next to it) and the monthly task, then prints the last command,
`uv tool uninstall mozuk`, which removes the program itself. It never runs a history import.

Your data stays. `mozuk uninstall --purge` also deletes the data folder (`~/.mozuk/data`), and only after you type
`delete` to confirm. **This cannot be undone**: the archive may be the only copy of sessions Claude Code has already
cleaned up. Backups (`C:/mozuk-backup` unless you changed it), the restic password in Windows Credential Manager and
the `bge-m3` model (`ollama rm bge-m3`) are never touched.

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first: you sign a short
[CLA](CLA.md) once. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md), and report
security issues privately as described in [SECURITY.md](SECURITY.md). Changes are listed in
[CHANGELOG.md](CHANGELOG.md).

## Support

- Something broke: run `mozuk doctor`, then [open a bug report](https://github.com/Aransok/mozuk/issues/new/choose)
  with its output (remove private paths first).
- A security problem: report it privately, see [SECURITY.md](SECURITY.md).
- An idea: [open a feature request](https://github.com/Aransok/mozuk/issues/new/choose).

Mozuk is free for everyone. Donations are optional and don't change what you get:
[GitHub Sponsors](https://github.com/sponsors/Aransok), [Buy Me a Coffee](https://buymeacoffee.com/doanidriz),
[PayPal](https://paypal.me/doancheto), [Revolut](https://revolut.me/doantfot2). A star or a bug report helps too.

## License

Mozuk is free software under the [GNU AGPL-3.0-or-later](LICENSE).

- Free to use, for yourself and at work. You do not have to publish anything if you only use it.
- Contributions are welcome. You keep your copyright and sign the [CLA](CLA.md) once.
- If you distribute a modified Mozuk, or let other people use a modified Mozuk over a network (a hosted service), you
  must publish your source code under the AGPL too.
- Commercial licenses without the AGPL conditions are available on request: open an issue.
- The name and the logo are trademarks, see [TRADEMARKS.md](TRADEMARKS.md). A fork must be renamed.

See [NOTICE](NOTICE) for third-party notices.

[^1]: Rounded aggregate counts from read-only queries on the author's archive (compression from raw bytes): [docs/_research/numbers.md](docs/_research/numbers.md), section "Archive scale".
[^2]: Phase 1 verification table, rows R2, R4, R5 and "Other checks": [docs/_research/numbers.md](docs/_research/numbers.md), section "Verification status".
[^3]: Embedding bake-off: [docs/_research/numbers.md](docs/_research/numbers.md), section "Embedding bake-off". The bake-off's own speed-weighted rule ranked a faster model first; bge-m3 was chosen for its cross-language score.
[^4]: Judge check, provisional: [docs/_research/numbers.md](docs/_research/numbers.md), section "Judge check".
[^6]: One-session F5 latency run: [docs/_research/numbers.md](docs/_research/numbers.md), section "F5 auto-recall latency".

[^5]: Alpha end-to-end check, counts only: [docs/_research/numbers.md](docs/_research/numbers.md), section "History search, alpha".
[^3]: Memory and disk: [docs/_research/numbers.md](docs/_research/numbers.md), section "Memory and disk". The 1 GB and 3.8 GB floors are limits set above those measurements, not measurements.
