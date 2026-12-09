<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-on-dark.svg">
    <img alt="Mozuk logo" src="docs/logo-on-light.svg" width="240">
  </picture>
</p>

<h1 align="center">mozuk</h1>

<p align="center"><b>Offline memory for Claude Code.</b></p>

<p align="center">
  <b>Alpha: 17 December 2026.</b> Star the repo to get notified. The code lands here with the alpha.
</p>

<p align="center">
  <img alt="Terminal demo on an invented project: a new Claude Code session says hi and Mozuk's handoff shows the last task, decisions and next step." src="docs/demo.gif" width="760">
</p>
<p align="center"><sub>Invented demo project, not real history.</sub></p>

## What it does

- **Keeps every Claude Code session on your disk**, compressed and append-only, with secrets (API keys, tokens,
  passwords) scrubbed before anything is indexed.
- **Lets Claude search your past work** through an MCP tool: what you decided, what you tried, where a chat was.
  Keyword plus local embeddings, newest decision first, and it marks weak matches instead of passing them off as answers.
- **Starts a new session where you left off**: in a repo with history, Claude sees the last task, the newest
  decisions and the next step, without being told.
- **Memory runs locally**: the archive, search and handoff need no cloud service; embeddings and summaries use local
  models through Ollama.

## License

[Apache-2.0](LICENSE)
