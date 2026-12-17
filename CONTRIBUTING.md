# Contributing to Mozuk

Thanks for helping. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md).
Report security problems privately, see [SECURITY.md](SECURITY.md).

## Dev setup

You need Python 3.11 or newer and git.

    git clone https://github.com/Aransok/mozuk.git
    cd mozuk
    python -m venv .venv
    .venv\Scripts\activate          # Windows
    source .venv/bin/activate       # Linux
    pip install -e ".[dev,forge]"

The `dev` extra installs pytest. The `forge` extra installs what the Forge
modules and their tests need.

## Tests

    pytest

Tests that need `restic` are skipped when it is not installed.

Add a test for every behavior change. Do not delete, skip or loosen an
existing test to make the suite pass.

## Pre-commit checks

The hooks run gitleaks and `scripts/check_private.py`, which blocks your home
path, user name, global git email and anything under `.mozuk/`. Install
[gitleaks](https://github.com/gitleaks/gitleaks) so it is on your PATH, then:

    pip install pre-commit
    pre-commit install

`pre-commit install` also sets up a pre-push hook (`scripts/pre_push.py`): ruff and
the full pytest suite run before every push. Below the suite's free-RAM floor
(2.2 GB) it runs only the test files of the changed code and prints a warning.
CI on GitHub is manual only (workflow_dispatch) in this private repo.

Never commit transcripts, archives, databases or secrets. Tests use synthetic
data only.

## Contributor License Agreement (CLA)

Mozuk is licensed under the [GNU AGPL-3.0-or-later](LICENSE). Before your first pull request is merged you sign the
individual [CLA](CLA.md). You keep the copyright on your work. The CLA gives Doan Idriz the right to use your
contribution and to relicense it, including in commercial licenses, which is how the project can offer a commercial
license later.

A bot comments on your first pull request with a link. Reply with the sentence it asks for:

    I have read the CLA Document and I hereby sign the CLA

You sign once; it covers all your later pull requests. No `Signed-off-by` line is needed.

New source files start with this line (Python: as a comment):

    SPDX-License-Identifier: AGPL-3.0-or-later

## Pull requests

- Keep them small: one change per pull request.
- Say what you changed and how you checked it.
- Use plain ASCII in code, comments, docs and commit messages: straight quotes
  and plain hyphens.
