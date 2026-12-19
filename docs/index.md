---
template: home.html
title: Mozuk
seo_title: "Mozuk: local Claude Code memory, offline and open source"
description: "Claude Code memory that runs locally: search past sessions, decisions and fixes offline. Open source, no cloud, no account."
hide:
  - navigation
  - toc
---

<div class="mz-prereq">
<p>Needs Python 3.11+ and <a href="https://docs.astral.sh/uv/">uv</a>. <a href="https://ollama.com/">Ollama</a> is
optional: with it search works by meaning, without it search is by keyword. <a href="https://restic.net/">restic</a>
is optional too, and only for backups.</p>
</div>

```bash
uv tool install mozuk
mozuk setup
```

`mozuk setup` asks before every change, and `mozuk setup --dry-run` shows the plan and changes nothing. The manual
steps are in the [quickstart](quickstart.md). Guides on common problems: [Claude Code forgets between sessions](guides/claude-code-forgets-between-sessions.md), [it deletes old sessions](guides/claude-code-deletes-old-sessions.md), [searching old conversations](guides/search-old-claude-code-conversations.md), [CLAUDE.md too big](guides/claude-md-too-big.md).
