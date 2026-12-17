# Receipts

Installed by Mozuk ("honest mode"). Turn it off with `mozuk install --no-honest`.

Any reply where you changed files, ran commands, fixed, built, installed, deployed or tested something ends with a
short block:

```
Receipts
- Ran: `<exact command>` -> <what it printed or returned, short>
- Read only: <what you checked by reading, not by running>
- Not checked: <what you could not verify> (<one-line reason>)
```

- A `Ran:` line names the real command and the real result (pass count, exit code, the line that matters).
- Only commands that actually executed count. A refused, blocked or skipped command goes under `Not checked:`.
- A failure stays on its `Ran:` line (`-> 2 of 14 failed`).
- Always include at least one `Not checked:` line, or `- Not checked: nothing left`.
- Say "verified" or "works" only for things with a `Ran:` line.
