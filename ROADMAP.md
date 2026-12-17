# Roadmap

What Mozuk does today and what comes next. Order can change; nothing here is a promise of a date.
No release has been published yet.

**Now: versions, scope and dates live in `RELEASES.md` (lab only)** (single source of truth): v0.1 alpha on Thu
17 Dec 2026, v0.2 big launch on Tue 19 Jan 2027. The phases below are the specs; RELEASES.md says which version ships
each. New ideas go to `BACKLOG.md` (lab only), with no new specs until the big launch ships.

## Phase 1: Archive and safety (built)

- Append-only, compressed archive of Claude Code transcripts, subagent runs and tool results
- Secret scrubbing before anything is written
- Delegation linking and definition snapshots
- Encrypted restic backups and restore with integrity checks
- `mozuk doctor`

Verified in `specs/phase1-verification.md` (lab only). Still open: checking the
SessionStart hook in a real session, and the `mozuk setup` recovery sheet.

## Phase 2: Forge, learning from sessions (closed 2026-12-04)

Built:

- Transcript parser, session and delegation scoring, local embeddings
- Pattern mining, skill and rule drafting, approval in plain words with rollback
- `mozuk_rules` MCP tool
- Usage and plugin statistics, monthly numbers-only report
- claude.ai export import
- A first small A/B benchmark with hidden tests
- Ranking how frustrated a correction sounds, with a monthly check you answer (weighting stays off until it
  proves precise enough)
- A delegation report and a model pick log
- Reusable code proposals
- Scheduled monthly report
- A history router that suggests tools: built, then turned off because replaying real prompts showed no usable
  precision

Closed 2026-12-04 (verifier: specs/phase2-verification.md).

Carried into Phase 3:

- F26 and F32: prompt improvements agreed or not, recheck in the 2027-01 report ("needs more runs")
- R14 and R15: frustration weighting waits for human labels (precision 0.8 or higher); the monthly check is built
- M2 to M8: model routing proposals wait for pick-log data (review March 2027); redesigned 2026-12-08 as a per-user
  model advisor, built after Phase 6 F3 (see specs/model-routing.md)

Dropped: H7 (router report section), with the history router hook.

## Phase 3: Brain, searching your history

- Search over past sessions and imported chats, English and Bulgarian
- Decisions that know when a newer one replaced an older one
- Code search with a project map: built as a prototype, parked (the gate showed about 5% fewer tokens, not half)
- A history router that suggests tools: replayed on real prompts, precision 0.18, no hook

Closed 2026-12-07 (report: eval/results/2026-12-07-phase3-report.md). Search quality, honest numbers: in-sample
20/21 (tuned on), held-out 5/7 finds the right session but only 1/7 the right place.

Carried into Phase 4: P7 review (the 60% real y/n check of claude.ai decisions, not yet recorded); the five fixes in specs/mozuk-phase3.md (stemming, sub-chunks, time-aware queries,
within-session rerank, cloud-session coverage), measured on a new 15-question held-out set. Still carried from
Phase 2: F26 and F32 (2027-01), R14 and R15 (human labels), M2 to M8 (March 2027).

## Phase 4: Linked loop

- Skills and rules that search the brain instead of preloading files
- A full A/B benchmark from small to complex apps, with published results
- Vault v2, tested templates (logged 2026-12-07, not built; after the Phase 4 search fixes, may move to Phase 5):
  - Turn vault snippets into templates: small tested units with {{slots}}, a when-to-use note and metadata
    (source project, date, dependencies, test status)
  - First candidates, from work that repeats: courier integration (Speedy, Pigeon), Docker and Caddy deploy on
    Hetzner, Django and React shop features, a GitHub Actions pipeline, a scraper, an OCR pipeline, a Three.js
    game system
  - Gate before building: 5 small build tasks, each done by Haiku and by a local Ollama coder model, with and
    without the vault. Build it only if the vault clearly raises the pass rate

## Phase 4b: Search experiments (logged 2026-12-07, after synth-100-v1 is scored)

Spec: specs/phase-4b-experiments.md. All tuning happens on a separate dev set (synth-dev-100), never on
synth-100-v1. Each change is kept only if McNemar p < 0.05 against the current system and it adds less than 1 s p95.
- Reranker (bge-reranker-v2-m3 or the best local multilingual one that fits next to bge-m3), top 30 before grouping
- Rocchio pseudo-relevance feedback on the vector side
- Fusion weights fitted on dev, replacing the hand-set 1.5 keyword boost
- Context headers on chunks (project, session title, date, the user message answered), for search only
- Overlap between sub-chunks (previous 1-2 lines)
- Chunk size 400 vs 700 vs 1000, with headers and small-to-big output inside the 1,500-token budget
- E9 (logged 2026-12-08): language-agnostic decision detection, embedding similarity to ~30 fresh example decision
  statements (English and Bulgarian) instead of phrase lists, threshold fitted on dev, phrase lists kept as the
  fallback when Ollama is down
- E10 (logged 2026-12-08, runs right after E1): decay off vs on (hiding old assistant replies costs 1-2 dev hits);
  E1 also reranks chunks inside the chosen sessions
- Later eval sets stratify gold sessions by their own language (en / bg / mixed), so Bulgarian -> Bulgarian is
  tested too
- Local search trace (built 2026-12-08): one JSON line per search in `<data>/logs/search-trace.jsonl`, no query text,
  rotated, never uploaded
- Then synth-85-v1 (was synth-100-v1) is scored once more with the kept changes: the final number
- Later: when 40+ code sessions exist that no eval has used (checked monthly), build a code-only dev/test set and
  rerun the kept 4b changes on it

## Phase 4c: Model choice and public comparison (logged 2026-12-08, spec only, after 4b)

Spec: `specs/phase-4c-model-choice.md` (lab only).
- Presets free / balanced / max, with per-step overrides (embedding, reranker, summary, answer, judge); Claude only
  through the user's own CLI or API key
- Benchmark matrix (accuracy, cost per 100 searches, p50 and p95) on the public demo data, synth-85-v1 privately;
  baselines: no memory, and a grep agent like B0; a Pareto chart for the README and landing page
- Per-step model assignment from the benchmark; an optional cascade (local, then Haiku, then Sonnet on low
  confidence), measured against the fixed presets. Not prompt-based routing

## Phase 5: Your own sources

- Mail, documents and scans, notes, search across all of them
- Capture extension (logged 2026-12-07, spec only: `specs/capture-extension.md` (lab only)):
  a Chrome MV3 content script reads the claude.ai and claude.ai/code chats Doan opens (ChatGPT later) and sends
  them to Mozuk through native messaging, with no localhost port and no claude.ai internal API calls. Mozuk scrubs,
  classifies, archives and indexes them. Pause button, per-chat "don't save", visible "saved" badge, page HTML
  snapshot tests. First task: check whether Beacon's extension writes a local log Mozuk could ingest instead.

- Data location and synced folders (logged 2026-12-08, spec only):
  - `mozuk config data_dir <path>` moves the data location (free).
  - Guard: if data_dir is inside a synced folder (OneDrive, Dropbox, Google Drive, iCloud; found by known paths and
    env vars such as `OneDrive`, `OneDriveCommercial`), Mozuk refuses with "live data must be local; use
    `mozuk backup --to <folder>` for OneDrive". An expert override flag exists and prints a warning.
  - `mozuk backup --to <folder>` writes encrypted restic snapshots with the user's own key, safe in OneDrive or
    SharePoint. A restore is tested.
  - Unencrypted chat text and the live index are never written into a synced folder.
  - Tests: each provider's path and env var is detected (including nested folders and case differences on
    Windows), a normal local folder passes, the override warns, and a backup into a synced folder holds no plain
    chat text (a known synthetic marker string is not found in any file).
- Entity layer (logged 2026-12-08): projects, people, files and tools extracted per chunk, the base for a decision
  knowledge graph.

## Phase 5b: Multi-tool (logged 2026-12-08, spec only, after 4b)

- Read side: setup snippets and a history-first rule file for Cursor (.cursor/rules and MCP config), Codex CLI
  (AGENTS.md and config), Windsurf, Cline and Claude Desktop. `mozuk install --tool cursor|codex|...` writes them.
  Check ChatGPT desktop MCP support and document what works.
- Capture side: importers for the ChatGPT export (conversations.json), Codex CLI sessions, and Cursor chat history
  (read-only from its local DB, version-checked, fails safe if the format changes). Each chunk is tagged with its
  source tool, then scrubbed and classified as usual. Never reads any tool's auth tokens (the same rule as for Claude).
- Eval: per-tool sources in the eval breakdown.
- README positioning: "one memory across your AI tools", vs Beacon (lessons you approve) and claude-mem (Claude Code
  only).

## Phase 6: Memory that acts (logged 2026-12-08, spec only, after 4b and 5)

Spec: `specs/phase-6-memory-that-acts.md` (lab only). Mozuk helps on its own, without nagging
and with few tokens. Every feature has an off switch and is measured before it is on by default.
- 6a core: F0 magic first run (one-command install, auto-import, a surprise summary in under 2 minutes; highest
  priority), F1 short handoff at session start (~300 tokens, merged with the existing handoff plugin), F2 contradiction
  warning against current decisions (local, < 150 ms, precision >= 80% gate, never blocks), F3 big moments memory
  (error -> fix, big and UI decisions, delight and frustration signals in English and Bulgarian) and a suggested
  working guide applied only on y/n
- 6b quality of life: F4 coverage health and session-deletion warning in `mozuk doctor`, F5 offline `mozuk ask` with a
  local model and sources
- 6c growth: F6 synthetic "solo developer" demo data (landing page, `mozuk demo`, public benchmark), F7 Mozuk Wrapped
  card after launch; v1.1 candidates: "why is this code like this", time machine, auto DECISIONS.md, PR guard
  GitHub Action (Team, parked)
- Parked for Phase M (after the waitlist gate): team dashboard and whiteboard, brainstorm button, Telegram and Slack
  integrations

## Phase L: Launch (landing page and waitlist)

Plan: `specs/phase-l-m-launch-monetization.md` (lab only). Mozuk launches free only
(decided 2026-12-07). Built at launch time, not before:

- Landing page as the docs site's home page on GitHub Pages: hook, 30-second demo, three features, one-line install,
  honest held-out numbers, the free-forever list, a team waitlist section, privacy note
- Waitlist on Tally: email, solo or team, team size, what they would pay for, consent; nothing else, no tracking
- Launch checklist on the same 1 to 2 days: Show HN, Reddit, LinkedIn, awesome lists, MCP registries, one write-up

## Phase M: Monetization (parked until at least 50 waitlist signups)

Same plan. Buyer-based open core: what a solo developer needs stays free forever (FREE-FOREVER.md); paid is what
costs money to run or only a team needs (encrypted sync, shared team memory, more capture sites). Done now: M0
(FREE-FOREVER.md) and M1 (extension points with free local defaults). M2 onward waits for the
waitlist gate (at least 50 signups, or at least 10 people who would pay) and an OK from Doan.

## Phase 7: Evolution and launch (was Phase 6 until 2026-12-08)

- Launch rule: the public repo is created from a fresh, scrubbed export. Lab history is never pushed to it,
  because older lab commits hold eval question text.

- Model upgrades that must pass an evaluation gate first

## 0.3 candidate: secret pointers (idea, not built)

Opt-in `mozuk secrets review` moves a scrubbed secret into the user's own vault (OS keyring by default, Bitwarden
CLI optional, free backends only) and leaves a label like `[secret: shop-api/STRIPE_KEY in OS keyring]`. Values <!-- secret-gate: allow -->
never enter Claude's context. See `ideas/secret-pointers.md` (lab only).

## Later: starter kit

An opt-in set of editable files: a status file, a spec-first flow, a few behaviour rules and safe
defaults. See `specs/starter-kit.md` (lab only).

## Principles

- Local first. Your history stays on your machine.
- Mozuk never reads, stores or reuses Claude OAuth tokens or credentials. Claude-powered features run only through
  your own installed `claude` CLI or an API key you provide; the public release defaults to local Ollama.
  A test fails if any code touches Claude credential files.
- Nothing learned is applied without your approval.
- Claims about improvement come from benchmarks and evaluation results.
