---
date: 2026-12-18
categories:
  - Releases
description: "Mozuk 0.1.0a3 is on PyPI: install the Claude Code memory tool with uv tool install mozuk or pip install mozuk, then run mozuk setup."
slug: mozuk-is-on-pypi
sources:
  - CHANGELOG.md
  - README.md
---

# Mozuk is on PyPI: one-command install

Mozuk 0.1.0a3 is the first release on PyPI. Until now you had to install from a git URL.

## Install

```bash
uv tool install mozuk
mozuk setup
```

`pip install mozuk` works too (Python 3.11 or newer). `mozuk setup` walks through the steps and asks before each change; `--dry-run` shows the plan and changes nothing. Then `mozuk doctor` tells you whether everything is healthy.

## What is new in 0.1.0a3

- `mozuk setup`: one interactive command from install to a healthy `mozuk doctor`.
- A note index (opt-in): handoff notes written with the Write tool become searchable, each with its date.
- Capture for claude.ai (browser extension, opt-in) keeps the real message order and times.
- Archived text is framed as data, not instructions. Decisions stay unconfirmed in the handoff until you confirm them. The index refuses to mix embedding models.
- `mozuk forge report` writes locally. It pushes only with `--push` to a remote you configure.

## How it was published

The release is built and uploaded by a GitHub Actions workflow with PyPI trusted publishing, so there is no API token stored anywhere.

## Still an alpha

- Developed on Windows. CI runs on Windows, macOS and Linux. It has not been tried on a real Mac yet.
- Secret scrubbing is pattern based, so it can miss some. The [privacy page](../../privacy.md) says what is stored.
- Bugs: [open an issue](https://github.com/Aransok/mozuk/issues/new/choose) and do not paste transcripts or secrets.

## What's next

Next is 0.2, planned for early January 2027: `mozuk demo`, error-to-fix memory and task recall that fires on its own. Dates can move; the [roadmap](../../roadmap.md) is the current plan.

Earlier: [0.1 alpha is out](2026-12-17-alpha-is-out.md).
