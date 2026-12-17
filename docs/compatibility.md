---
description: "Mozuk with the context-mode plugin: why mozuk_history answers stay under its size limit, and how to check the setting."
---

# Compatibility

## context-mode

[context-mode](https://github.com/mksglu/context-mode) is a Claude Code plugin that keeps big tool output out of the
chat. Its hook ([source](https://github.com/mksglu/context-mode)) replaces any tool result over **4,096 bytes** with a short `ctx_search` stub, and that includes MCP
tools such as `mozuk_history`. The model then sees the stub, not the hits.

Checked against context-mode 2.2.11 (its README and hook code): there is **no per-tool exclude or passthrough
setting**, so there is no key to set. Mozuk handles it from its own side:

- `mozuk_history` answers are compact by default: per hit the date, project, source, id, the file paths the hit
  mentions, and a snippet of at most 300 characters ([code](https://github.com/Aransok/mozuk/blob/main/src/mozuk/history_index.py)). The whole answer is capped at 500 bytes per wanted
  hit plus 48 ([code](https://github.com/Aransok/mozuk/blob/main/src/mozuk/history_index.py)): 2,048 bytes for `k=4`, under 4,096 for any `k`.
- Read one hit in full with `mozuk_get(id)`. It answers in pages under 4,000 bytes ([code](https://github.com/Aransok/mozuk/blob/main/src/mozuk/history_index.py)); the first line says
  "page N of M" and how to ask for the next one (`page=2`). Pages break between messages.
- `mozuk doctor` shows a `context-mode` line. It warns only if context-mode is installed and you turned the cap off.

To turn the cap off (for example, without context-mode), put this in the Mozuk config:

```toml
[history]
compact = false
```
