---
description: "Answers about Mozuk: whether it sends transcripts anywhere, if you need Ollama or a GPU, which systems work, and if it is ready."
---

# FAQ

**Does Mozuk send my transcripts anywhere?**
No. The archive, index and embeddings stay on your machine. The only data that can leave is an
encrypted restic backup if you set a remote, short scrubbed summaries if you run the optional Haiku
commands, and a numbers-only monthly report if you push it. See [Privacy](privacy.md).

**Why keep transcripts at all?**
Claude Code removes old sessions after its cleanup period. Mozuk keeps an append-only copy, and
`mozuk doctor` warns you if your `cleanupPeriodDays` setting is too short.

**Can I use it with claude-context, Serena or repomix?**
Yes. Those tools give the agent code context; Mozuk works on session history. They don't overlap.
Serena also keeps Markdown memories across sessions, written by you and the agent; Mozuk instead
archives the full transcripts and learns from their outcomes.

**Do I need Ollama or a GPU?**
Not for the archive, scrubbing and backup: those need Python 3.11+ and restic. Forge needs Ollama with
the bge-m3 model and the `forge` extra. Embeddings can run on the CPU.

**Which operating systems are supported?**
Mozuk is developed on Windows. A fresh install and the full test suite were also run on Linux, and CI runs the tests on Windows and Ubuntu. macOS is not tested yet.

**What if a secret gets past the scrubber?**
The rules are pattern-based (adapted from gitleaks) and live in `src/mozuk/scrub/rules.toml`, so you
can add your own. The archive never leaves your disk unless you set a remote backup. If you find a
pattern Mozuk misses, report it privately as described in
[SECURITY.md](https://github.com/Aransok/mozuk/blob/main/SECURITY.md).

**Can Forge change my skills on its own?**
No. Skill usage stats only flag skills that look unused or need an update. Skill drafting and approval
are not built yet; when they are, a draft reaches your playbook only after you approve it.

**Is it ready to use?**
Not yet. Phase 1 is built and verified, Forge is in progress, and the first release will be v0.1.
See the [Roadmap](roadmap.md).
