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
<p>Трябват Python 3.11+ и <a href="https://docs.astral.sh/uv/">uv</a>. <a href="https://ollama.com/">Ollama</a> не е
задължителен: с него търсенето е по смисъл, без него е по ключови думи. <a href="https://restic.net/">restic</a>
също не е задължителен и трябва само за резервни копия.</p>
</div>

```bash
uv tool install mozuk
mozuk setup
```

`mozuk setup` пита преди всяка промяна, а `mozuk setup --dry-run` показва плана и не променя нищо. Ръчните стъпки са в [бързия старт](quickstart.md). Ръководства за честите проблеми: [Claude Code забравя между сесиите](https://aransok.github.io/mozuk/guides/claude-code-forgets-between-sessions/), [трие старите сесии](https://aransok.github.io/mozuk/guides/claude-code-deletes-old-sessions/), [търсене в стари разговори](https://aransok.github.io/mozuk/guides/search-old-claude-code-conversations/), [твърде голям CLAUDE.md](https://aransok.github.io/mozuk/guides/claude-md-too-big/).
