# Mozuk numbers for the README

Collected 2026-12-04 from read-only sources. Rounded as noted. Aggregate
archive figures only: no project names, dates, paths or per-project splits.

Source keys used below:
- SPEC = `specs/phase1-verification.md` (table rows, line 8 to 26; other checks, line 29)
- BAKEOFF = `embed_bakeoff.json` in the local eval folder (`rows`)
- JUDGE = `judgecheck.json` in the local eval folder (`f7`, `f8`)
- LOG = project log, figures as given in the brief (no file)
- SCALE = read-only queries on the local archive (no paths shown)

## Verification status (SPEC)

| Number | Meaning | Source (file and key or line) |
|-|-|-|
| R1: PASS, 1 test | Every source file has an archive twin; fixture test passed | SPEC line 10, row R1 |
| R2: PASS, 2 tests | Archive is idempotent and append-only; no-change run is fast (1.8 s max, gate 10 s) | SPEC line 11, row R2 |
| R3: PASS, 1 test | Deleted source keeps its archive copy | SPEC line 12, row R3 |
| R4: PASS, 2 tests | 20 planted secrets all replaced; no false positives on normal text | SPEC line 13, row R4 |
| R5: PASS, 11 tests | Delegation links: 354 of 354 completed runs linked; 0 unlinked of 359 | SPEC line 14, row R5 |
| R6: PASS, 5 tests | Definitions | SPEC line 15, row R6 |
| R7: NOT CHECKED (partial), 6 tests | Hook: unit tests pass; real SessionStart not run | SPEC line 16, row R7 |
| R8: PASS, 7 tests | Backup to a temp restic repo | SPEC line 17, row R8 |
| R9: PASS (cited), drill 5 of 5 | Restore drill: 2746 files byte-identical (owner report, not rerun) | SPEC line 18, row R9 |
| R10: PASS, 13 tests | Doctor: 8 rows all OK, exit 0 | SPEC line 19, row R10 |
| R11: NOT CHECKED (waiting on T11) | `setup` command not built; only the exit-2 test for it passes | SPEC line 20, row R11 |
| R12: NOT CHECKED (skipped by gate) | Blob store: projected saving 8.9%, gate 25% | SPEC line 21, row R12 |
| R13: PASS, 6 tests | Crash points and short-archive corruption checks | SPEC line 22, row R13 |
| R14: PASS, 2 tests | No secret values in archive or log | SPEC line 23, row R14 |
| R15: PASS, no pytest count | Pre-commit passes; gitleaks finds 2 planted leaks (expected); 17 commits on main and 1 on public-release | SPEC line 24, row R15 |
| R16: NOT CHECKED (skipped by gate) | Projected saving 0.6%, gate 15% | SPEC line 25, row R16 |
| R17: NOT CHECKED (not built, T15) | claude.ai import command does not exist yet | SPEC line 26, row R17 |
| 116 passed, 0 failed | Full test suite after fixes (42 tests added, none removed or weakened) | SPEC line 29, "Other checks" |

## Embedding bake-off (BAKEOFF)

Values rounded to 2 decimals. `bg_mono`, `en_mono` and `cross` are
accuracy scores (0 to 1). `ms` is milliseconds per text.

| Number | Meaning | Source (file and key or line) |
|-|-|-|
| bge-m3, mode off: bg_mono 1.00, en_mono 1.00, cross 1.00, 154.5 ms | **Chosen default.** Dim 1024 | BAKEOFF `rows`, model bge-m3, mode off |
| embeddinggemma-2:270m, retrieval: 1.00, 1.00, 0.83, 38.7 ms | Dim 768. Marked `winner` in the file | BAKEOFF `rows`, model embeddinggemma-2:270m, mode retrieval; BAKEOFF `winner` |
| embeddinggemma-2:270m, off: 0.92, 1.00, 0.67, 194.8 ms | Dim 768 | BAKEOFF `rows`, embeddinggemma-2:270m, off |
| embeddinggemma-2:270m, clustering: 0.72, 0.93, 0.38, 35.6 ms | Dim 768 | BAKEOFF `rows`, embeddinggemma-2:270m, clustering |
| embeddinggemma:300m, off: 1.00, 1.00, 0.81, 72.6 ms | Dim 768 | BAKEOFF `rows`, embeddinggemma:300m, off |
| embeddinggemma:300m, retrieval: 1.00, 1.00, 0.88, 31.7 ms | Dim 768 | BAKEOFF `rows`, embeddinggemma:300m, retrieval |
| embeddinggemma:300m, clustering: 0.48, 0.90, 0.28, 25.4 ms | Dim 768 | BAKEOFF `rows`, embeddinggemma:300m, clustering |
| embeddinggemma-2:440m, off: 0.92, 1.00, 0.67, 35.4 ms | Dim 768 | BAKEOFF `rows`, embeddinggemma-2:440m, off |
| embeddinggemma-2:440m, retrieval: 1.00, 1.00, 0.83, 28.3 ms | Dim 768 | BAKEOFF `rows`, embeddinggemma-2:440m, retrieval |
| embeddinggemma-2:440m, clustering: 0.72, 0.93, 0.38, 31.0 ms | Dim 768 | BAKEOFF `rows`, embeddinggemma-2:440m, clustering |
| qwen3-embedding:0.6b, off: 1.00, 1.00, 0.93, 37.1 ms | Dim 1024 | BAKEOFF `rows`, qwen3-embedding:0.6b, off |

Note: the file's `winner` field names embeddinggemma-2:270m retrieval (cross 0.83, fastest good score), not bge-m3. The file's ranking favours speed; bge-m3 has the top cross score. The README should say which rule picked bge-m3 before quoting the winner.

## Judge check, provisional (JUDGE)

Judged by Haiku, 20 sessions, seed 0. Provisional: do not present as final.

| Number | Meaning | Source (file and key or line) |
|-|-|-|
| F7 precision 0.85 | Auto-accepted rule candidates that are correct (threshold 0.85) | JUDGE `f7.precision` |
| F7 recall 1.00 | Correct candidates found (threshold 0.75) | JUDGE `f7.recall` |
| F8 precision 0.89 | Precision of F8 (threshold 0.80) | JUDGE `f8.precision` (0.8947) |
| F8 recall 0.74 | Recall of F8 (threshold 0.60) | JUDGE `f8.recall` (0.7368) |
| 20 sessions judged | Sample size for both checks | JUDGE `sessions` |

## Rules search retrieval eval (LOG)

Figures as given in the brief from the project log. Not re-checked against a file.

| Number | Meaning | Source (file and key or line) |
|-|-|-|
| hit@1 6/12, MRR 0.549 | Held-out set, FTS weight w_fts 1.0 (the chosen setting) | LOG, rules search eval entry |
| hit@1 5/12, MRR 0.500 | Held-out set, vector search only | LOG, rules search eval entry |

## Archive scale (SCALE, aggregate, rounded)

| Number | Meaning | Source (file and key or line) |
|-|-|-|
| ~900 sessions | Total sessions in the archive index (907 raw) | SCALE: COUNT(*) on the session table, read-only |
| ~360 subagent runs | Subagent delegation runs (361 raw) | SCALE: COUNT(*) on the delegation table, read-only |
| ~1.0 GB archive | Size of the local archive (about 0.9 GiB) | SCALE: recursive byte total of the local archive folder |
| ~4.7 GB source | Size of the original Claude project transcripts (about 4.4 GiB) | SCALE: recursive byte total of the local Claude projects folder |
| ~4.8x compression | Source over archive, from raw bytes (4.81). The rounded GB figures alone give 4.7x | SCALE: source bytes divided by archive bytes |

## Test suite size (Grep, not run)

| Number | Meaning | Source (file and key or line) |
|-|-|-|
| 260+ tests | 269 `def test_` lines across 24 files, rounded down to nearest 10 | Grep of `def test_` in `tests/*.py` in our private eval repo |

## History search, alpha (EVAL, 2026-12-09)

Counts only; the question text stays in the local eval folder. EVAL = the lab's end-to-end results for alpha step A4b.

| Number | Meaning | Source (file and key or line) |
|-|-|-|
| 42 of 45 (93%) | Correct answers, hand-graded by one grader, where the answer was in the tool output; Sonnet answers from `mozuk_history` output on 50 saved searches (synthetic dev set, shipped rule) | EVAL, answerer table, Sonnet row |
| 35 of 42 (83%) | Same check with Haiku as the answering model | EVAL, answerer table, Haiku row |
| 0 of 20 invented | Held-out set of questions with no answer in the history (12 near-miss, 8 off-topic; 14 English, 3 Bulgarian, 3 Bulgarian in Latin letters), run once; Sonnet answerer, reranker on | EVAL, section "20b held-out" |
| 12 of 20 | Of those, the tool itself labelled "no clear record"; the answering rule handled the other 8 | EVAL, section "20b held-out" |

## Reranker, dev set (E1, 2026-12-08)

Counts only; the question text stays in the local eval folder. Dev set, not held-out: the same 100 questions were
used to choose the reranker pool size, so this number is in-sample.

| Number | Meaning | Source (file and key or line) |
|-|-|-|
| 82 of 100 | Right session in the top 3 (hit@3) with the optional reranker (bge-reranker-v2-m3, pool 20, the shipped default when `rerank_url` is set); 74 of 100 without it | Lab eval report E1, table row "Pool 20" (synth-dev-100: 100 questions over 73 sessions, frozen index) |

## Memory and disk, alpha (MEASURE, 2026-12-15)

Synthetic demo sessions in an isolated home, Windows 11, no `--ignore-ram`. Not the author's archive.

- 80 sessions (1.8 MB of transcripts): install with embeddings took 46 s. Ollama peak about 1.2 GB. Mozuk's own peak was
  too low to read (0.08 GB), so the total is rounded up to about 1.3 GB.
- Data folder after that: 25.2 MB, about 14 times the transcripts. The embedding vectors are most of it.
- Keyword-only import: peak 0.10 GB at 3,200 chunks and 0.11 GB at 16,000 chunks; data folder 3.9 MB and 18.7 MB, about
  2 times the transcripts.
- One search with embeddings took about 5 s and returned 1,063 bytes.
- Not measured: RAM of an idle MCP server.
- The floors in `src/mozuk/ram.py` are policy, set well above these: 1 GB for keyword-only, 3 GB to install, 3.8 GB to
  build the full index.

## F5 auto-recall latency (next, 2026-12-16)

- One `claude -p` session on the author's laptop and real index, Haiku, 20 cue prompts sent one at a time.
- Timed from the debug log: the `mozuk_recall` hook call to the hook's success line.
- 19 cue prompts in the percentiles (the first one is set aside): p50 323 ms, p95 349 ms, max 358 ms.
- Of all 20 prompts: 5 got recalled history, 14 were skipped as too slow, 1 matched too weakly.
- Gate: p95 300 ms. Not met. F5 is not in 0.1 and stays off by default for 0.2.

## E14 thin-brief test (2026-12-16 and 2026-12-17)

Counts only; task text and the per-task hidden tests stay in the local eval folder. 15 hard tasks, one run per task per
arm, pass = the hidden tests pass. S1 = `eval/results/2026-12-16-e14-thin-brief.md`. S2 = `eval/results/2026-12-17-e14-thin-brief-stage2.md`.
T-HM = Mozuk MCP tools plus the shipped history-first rule only (no handoff, no auto-recall).

| Number | Meaning | Source (file and key or line) |
|-|-|-|
| 3 of 15 (20%) | Haiku alone (T-H) | S2 line 13 |
| 5 of 15 (33%) | Opus alone (T-O) | S2 line 14 |
| 3 of 15 (20%) | Haiku with Mozuk (T-HM), the shipped tools and rule; the agent searched its history in only 3 of 15 sessions | S2 line 15; S1 line 13 |
| 13 of 15 (87%) | Haiku given the full brief, no memory (F-H): the ceiling for every memory arm | S2 line 16 |
| 4 of 15 (27%) | Haiku with Mozuk on a later main build, shipped rule (T-HM-main) | S2 line 17 |
| 4 of 15 (27%) | Same build with a candidate rule (T-HM-rule); not shipped | S2 line 18 |
| 5 of 15 (33%) | EXPERIMENTAL, NOT SHIPPED: Haiku with F5 hits pushed into the prompt, weak and below-threshold filters off (T-HM-push) | S2 line 19 |
| 5 of 15 (33%) | EXPERIMENTAL, NOT RELEASED: Haiku with task recall (T-HM-task), an unreleased `fix/task-recall` build; recall injected on 9 of 15 tasks | S2 line 20 |
| p = 1.000 | McNemar, T-HM-push vs Opus (T-O): 2 tasks only push passed, 2 only Opus passed; too few to call either way | S2 line 39 |

Do not present the 5 of 15 results as Mozuk's result: the shipped Mozuk arms scored 3 of 15 (T-HM) and 4 of 15 (T-HM-main).
A figure "on the same 11 tasks" (Haiku 5, Opus 4) appeared in a 17 December draft reply; no E14 report contains it, so it is not used here.
