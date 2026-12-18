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
<p>Needs Python 3.11+ and <a href="https://docs.astral.sh/uv/">uv</a>. Search by meaning needs
<a href="https://ollama.com/">Ollama</a>; without it, search is keyword only. Backups need
<a href="https://restic.net/">restic</a>:</p>
<ul>
<li><b>Windows</b> <code>winget install restic.restic</code></li>
<li><b>macOS</b> <code>brew install restic</code></li>
<li><b>Linux</b> <code>sudo apt install restic</code> (Debian, Ubuntu)</li>
</ul>
</div>

```bash
uv tool install git+https://github.com/Aransok/mozuk
mozuk doctor
mozuk archive
ollama pull bge-m3
mozuk history index
```

Then connect it to Claude Code:

```bash
claude plugin marketplace add Aransok/mozuk
claude plugin install mozuk@mozuk
claude mcp add --transport stdio --scope user mozuk -- mozuk-mcp
mozuk install
```

The [quickstart](quickstart.md) walks through each step. Guides on common problems: [Claude Code forgets between sessions](guides/claude-code-forgets-between-sessions.md), [it deletes old sessions](guides/claude-code-deletes-old-sessions.md), [searching old conversations](guides/search-old-claude-code-conversations.md), [CLAUDE.md too big](guides/claude-md-too-big.md).
