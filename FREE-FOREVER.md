# Free forever

Approved 2026-12-07.

Everything a solo developer needs to remember their own work is free, local and AGPL-3.0-or-later, and stays that way. A free
feature is never removed to make it paid. Mozuk works fully with no paid package installed.

## What is free

- **History search** over your Claude Code sessions, claude.ai chats and commit pointers: hybrid keyword and meaning
  search, Bulgarian, Bulgarian in Latin letters, and English
- **Grouped session results**: the top sessions for a question, each with its best excerpts
- **Session summaries** made by a local model (Ollama), shown with the results and searchable
- **Decision memory**: what you decided, when, and what a newer decision overturned
- **MCP tools**: `mozuk_history`, `mozuk_decisions`, `mozuk_get`, `mozuk_rules`
- **Archive and backup** of your sessions and chats to your own storage (restic: a local disk, NAS or your own S3
  bucket), including encrypted backups into your own OneDrive or SharePoint folder with `mozuk backup --to`
- **Choosing where your data lives** (`mozuk config data_dir`)
- **Cloud-session fetch** and **commit pointers** for claude.ai/code sessions
- **Forge**: learning from your sessions, with nothing applied without your approval
- **`mozuk q`** and the **eval harness**, so you can measure search on your own questions
- **Capture extension, basic** (if and when it ships): saves the claude.ai and claude.ai/code chats you open, locally
- **Rules pack**: history-first, receipts and verification, handoff

## How it runs

Search runs fully locally. Some optional features (chat labelling, eval judging) use your own claude CLI or a local
Ollama model, your choice. Mozuk never reads, stores or reuses Claude login tokens, and sends no telemetry.

| Feature | Runs on |
|---|---|
| History search, grouped results, decision memory, MCP tools | Local only (SQLite, bge-m3 embeddings through Ollama) |
| Session summaries | Local Ollama (qwen2.5:3b) by default; your claude CLI (Haiku) if you choose it |
| Query expansion (off by default) | Local Ollama (qwen2.5:3b) or your claude CLI (Haiku), your choice |
| Archive and backup | Local (restic) to storage you own |
| Chat labelling (work or personal, so personal chats stay out of the index) | Your claude CLI (Haiku) |
| Forge: labels, tags, skill drafts, judge checks | Your claude CLI (Haiku) |
| Eval answer judge | Your claude CLI (Haiku) |
| Cloud-session fetch | Your claude CLI (`--teleport`), which you are already signed in to |

Every claude CLI call goes through the `claude` program you installed and signed in to yourself. Text from your history is
scrubbed of secrets before it is sent; query expansion sends only the question you typed.

## What may cost money later

Only things that cost money to run (live sync between your machines, hosted cloud backup run by us) or that only a
team or company needs (shared team memory, merging memories between people, roles, SSO). None of these exist yet.
