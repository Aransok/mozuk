# Good first issues (drafts)

Five small, self-contained tasks. Each one has a clear check, touches one or two files and needs no real transcripts.
Copy a block into a new issue with the label `good first issue`. Read [CONTRIBUTING.md](https://github.com/Aransok/mozuk/blob/main/CONTRIBUTING.md) first.

## 1. Scrub rule: one more token format

**Where:** `src/mozuk/scrub/rules.toml`, `tests/test_security.py`

Mozuk replaces secrets in archived sessions with a marker. Pick one token format that is not covered yet (check the
`id` list in `rules.toml`), add a `[[rule]]` with a bounded regex (no unbounded `.*` or nested quantifiers) and add a
test with a **fake** token built in the test (split the string so secret scanners do not flag it).

**Done when:** the new test passes, the existing scrub timing tests still pass, and the fake token is replaced by the marker.

## 2. `mozuk doctor`: report the data folder size

**Where:** `src/mozuk/doctor.py`, `tests/test_doctor.py`

`doctor` checks restic, the keyring and more, but never says how big the data folder is. Add one check that prints the
size in MB and warns above a limit you pick and document. It must never raise on a missing or locked file.

**Done when:** a test with a temp data dir shows the size line, and a test with an unreadable path gives a WARN, not a crash.

## 3. FAQ: "How do I move Mozuk to a new computer?"

**Where:** `docs/faq.md`

Explain the steps in plain words: install, copy or restore the backup with `mozuk restore`, run `mozuk doctor`.
Run each command yourself on a scratch folder first and say in the pull request which OS you used.

**Done when:** `mkdocs build --strict` passes and every command in the answer was run once by you.

## 4. Windows long-path test for `norm_project`

**Where:** `src/mozuk/paths.py`, `tests/test_paths.py`

`norm_project(path)` should give one spelling per folder (long form, forward slashes, lower case, no trailing slash).
Add tests for: a trailing slash, mixed `/` and `\`, a path that does not exist (must not raise) and an empty string.
Fix `norm_project` only if a test shows a real bug.

**Done when:** the new tests pass on Windows and are skipped, not failing, on other systems where they do not apply.

## 5. Friendlier error when restic is missing

**Where:** `src/mozuk/backup.py`, `tests/test_backup.py`

When restic is not installed, `mozuk backup` should say so in one line and print the install command for the user's
system (winget, brew, apt) instead of a stack trace. Reuse the hint text from `doctor` if you can.

**Done when:** a test with `restic` hidden from PATH shows the one-line message and exit code 1.
