---
template: home-bg.html
title: Mozuk
seo_title: "Mozuk: локална памет за Claude Code, офлайн и с отворен код"
description: "Памет за Claude Code, която работи локално: търси в минали сесии, решения и поправки офлайн. С отворен код, без облак."
hide:
  - navigation
  - toc
---

<div class="mz-prereq">
<p>Трябват Python 3.11+ и <a href="https://docs.astral.sh/uv/">uv</a>. За търсене по смисъл трябва
<a href="https://ollama.com/">Ollama</a>; без него търсенето е само по ключови думи. За резервни копия трябва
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

После го свържи с Claude Code:

```bash
claude plugin marketplace add Aransok/mozuk
claude plugin install mozuk@mozuk
claude mcp add --transport stdio --scope user mozuk -- mozuk-mcp
mozuk install
```

[Бързият старт](quickstart.md) минава през всяка стъпка. Ръководства за честите проблеми: [Claude Code забравя между сесиите](https://aransok.github.io/mozuk/guides/claude-code-forgets-between-sessions/), [трие старите сесии](https://aransok.github.io/mozuk/guides/claude-code-deletes-old-sessions/), [търсене в стари разговори](https://aransok.github.io/mozuk/guides/search-old-claude-code-conversations/), [твърде голям CLAUDE.md](https://aransok.github.io/mozuk/guides/claude-md-too-big/).
