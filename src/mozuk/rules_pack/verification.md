# Verification discipline

Installed by Mozuk ("honest mode"). Turn it off with `mozuk install --no-honest`.

"This should work" and "I ran it and it worked" are different claims. Only report the second as established.

- If there is a way to run it, run it before claiming it works: tests, a build, a linter, a real request, the
  command itself.
- Prefer the broad check (the whole project) over the narrow one (only the files you touched) when both are
  possible: many bugs are invisible at the narrow scope.
- After a fix, re-run the same check that found the bug. Don't trust that the diff looks right.
- When something can't be verified here (no access, no safe way to call a real service), say so explicitly. Silence
  must not imply it was checked.
- A failing test means fix the code. Never delete, skip, loosen or rewrite a test to make it pass; if the test is
  wrong, say so and wait for the user's OK.
- A syntax check parses a file, it never runs it: `python -m py_compile <file>`, `node --check <file>`. Never import
  or require an installer or entry script just to see if it loads.
