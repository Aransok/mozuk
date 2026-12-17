import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "check_readme", Path(__file__).parents[1] / "scripts" / "check_readme.py")
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)

README = """<p align="center"><img src="docs/assets/banner-light.png" width="720" alt="Mozuk"></p>

# Mozuk

Offline memory and self-learning layer for Claude Code.

[![CI](https://github.com/o/r/actions/workflows/ci.yml/badge.svg)](https://github.com/o/r)
![License](https://img.shields.io/badge/license-Apache--2.0-blue)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)

<!-- demo GIF goes here, 800 px wide -->

## Quickstart (from v0.1)

1. Needs Python 3.11 and 3.12, license Apache-2.0.

```
mozuk archive --since 2026-01-01
```

## Architecture

```mermaid
graph LR
  A1 --> B2
```

## Comparison

| Tool | Job |
|---|---|
| Mozuk | session history, S3 optional |

## Privacy

Tested on 900 sessions.[^1]

## Roadmap

### Phase 2

## FAQ

About 4 GB, see [numbers](specs/numbers.md).

[^1]: [numbers](specs/numbers.md)
"""


def repo(tmp_path, readme=README):
    (tmp_path / "README.md").write_text(readme, encoding="utf-8")
    (tmp_path / "CONTRIBUTING.md").write_text("Sign the CLA once.\n", encoding="utf-8")
    (tmp_path / "CLA.md").write_text("CLA\n", encoding="utf-8")
    (tmp_path / "SECURITY.md").write_text(cr.ADVISORY + "\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "changelog.md").write_text("## [0.0.1] - 2026-12-03\n", encoding="utf-8")
    return tmp_path


def test_good_repo_passes(tmp_path):
    root = repo(tmp_path)
    assert cr.check(root) == []
    assert cr.main([str(root)]) == 0


@pytest.mark.parametrize("line", [
    "Saves 40% of tokens.",
    "- 900 sessions archived",
    "| size | 4.5 GB |",
    "## 360 subagent runs",
    "![chart](a.png) 7x faster",
    "Jump to [below](#faq): 12 runs",
    "Measured on 2026-12-03.",
])
def test_unsourced_number_fails(tmp_path, line):
    root = repo(tmp_path)
    (root / "docs" / "faq.md").write_text(f"# FAQ\n\n{line}\n", encoding="utf-8")
    bad = cr.check(root)
    assert len(bad) == 1 and bad[0].startswith("docs/faq.md:3:")
    assert cr.main([str(root)]) == 1


@pytest.mark.parametrize("drop, expect", [
    ("Offline memory and self-learning layer for Claude Code.", "pitch"),
    ("![License](https://img.shields.io/badge/license-Apache--2.0-blue)", "license badge"),
    ("<!-- demo GIF goes here, 800 px wide -->", "demo"),
    ("## Roadmap", "Roadmap section"),
    ("```mermaid", "mermaid"),
    ("|---|---|", "table"),
])
def test_missing_section_fails(tmp_path, drop, expect):
    readme = README.replace(drop, "```" if drop == "```mermaid" else "")
    assert any(expect in b for b in cr.check(repo(tmp_path, readme)))


def test_community_files(tmp_path):
    root = repo(tmp_path)
    (root / "CONTRIBUTING.md").write_text("Send patches.\n", encoding="utf-8")
    (root / "SECURITY.md").unlink()
    (root / "CLA.md").unlink()
    bad = "\n".join(cr.check(root))
    assert "CLA is not mentioned" in bad and "CLA.md: file is missing" in bad and "SECURITY.md: file is missing" in bad


@pytest.mark.parametrize("text", ["Mozuk v0.1.0a1 is an alpha.", "tag 0.1.0a1 is out.", "Release v0.1.0 and 1.2.3 ship.",
                                  "Mozuk v0.1.0a12 is an alpha."])
def test_version_strings_are_not_claims(text):
    assert cr.unsourced("README.md", text + "\n") == []


@pytest.mark.parametrize("text", ["tag 0.1.0x1 is out.", "tag 0.1.0a is out.", "tag 1.2.3b4 is out.", "tag 0.1.0a1x is out.",
                                  "Mozuk is an alpha, 3 users.", "Mozuk 0.1 is an alpha."])
def test_malformed_versions_and_bare_numbers_are_still_claims(text):
    assert len(cr.unsourced("README.md", text + "\n")) == 1
