# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checks for the public presentation (R1, R2, R3): README sections, sourced
numbers in README.md and docs/*.md, CLA line, private advisory link.

Usage: python scripts/check_readme.py [repo_root]
"""
import re
import sys
from pathlib import Path

ADVISORY = "https://github.com/Aransok/mozuk/security/advisories/new"

IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]*)[^)]*\)|<img\b[^>]*>", re.I)
HEADINGS = ("Quickstart", "Architecture", "Comparison", "Privacy", "Roadmap", "FAQ")
BADGES = {"CI": r"actions/workflows|\bCI\b", "license": r"licen[sc]e", "Python": r"python"}

SOURCE = re.compile(r"\[\^[^\]]+\]|\[[^\]]*\]\((?!#)[^)]+\)|<a\s[^>]*href=[\"'](?!#)|https?://", re.I)
NOT_CLAIMS = [re.compile(p, re.I) for p in (
    r"`[^`]*`",                                         # inline code
    r"<[^>]*>",                                         # HTML tags and their attributes
    r"^\s*(?:>\s*)*(?:#+\s*)?\d+[.)]\s",                # list markers, numbered headings
    r"\bPhase\s+\d+",
    r"\bv\d+(?:\.\d+)*(?:a\d+)?\b|\b\d+\.\d+\.\d+(?:a\d+)?\b",            # version strings
    r"\bPython\s+\d\.\d+\+?(?:\s*(?:,|and|or)\s*\d\.\d+\+?)*",
    r"\bApache(?:[- ]|\s+License,?\s+(?:Version\s+)?)2\.0",
    r"\bAGPL-3\.0(?:-or-later)?",
)]
ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# digits glued to a name (S3, sha256, UTF-8) are not numbers
NUMBER = re.compile(r"(?<![A-Za-z_\d])(?<![A-Za-z]_)(?<!SHA-)(?<!UTF-)\d")
FENCE = re.compile(r"^\s*(?:>\s*)*(`{3,}|~{3,})(.*)$")


def prose_lines(text):
    """(line number, line) outside fenced code blocks and HTML comments."""
    text = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group().count("\n"), text, flags=re.S)
    fence = None
    for n, line in enumerate(text.splitlines(), 1):
        m = FENCE.match(line)
        if fence:
            if m and m[1].startswith(fence) and not m[2].strip():
                fence = None
        elif m:
            fence = m[1]
        else:
            yield n, line


def unsourced(name, text):
    bad = []
    for n, line in prose_lines(text):
        rest = IMAGE.sub("", line)  # badges and pictures are not sources
        if SOURCE.search(rest):
            continue
        for pattern in NOT_CLAIMS:
            rest = pattern.sub(" ", rest)
        if Path(name).name.lower() == "changelog.md":
            rest = ISO_DATE.sub(" ", rest)
        if NUMBER.search(rest):
            bad.append(f"{name}:{n}: number without a footnote or source link: {line.strip()[:100]}")
    return bad


def sections(text):
    prose = [line for _, line in prose_lines(text)]
    bad = []
    pitch = False
    for line in prose:
        if re.match(r"\s*(##|<h2)", line):
            break
        words = re.sub(r"<[^>]*>|\[?!\[[^\]]*\]\([^)]*\)(\]\([^)]*\))?", "", line).strip()
        if words and not words.startswith(("#", "[")) and len(words.split()) >= 4:
            pitch = True
    if not pitch:
        bad.append("README.md: no one-line pitch before the first section")
    images = [m.group() for line in prose for m in IMAGE.finditer(line)]
    badges = [i for i in images if re.search(r"shields\.io|badge", i, re.I)]
    for name, pattern in BADGES.items():
        if not any(re.search(pattern, b, re.I) for b in badges):
            bad.append(f"README.md: no {name} badge")
    if not re.search(r"\bdemo\b", text, re.I):
        bad.append("README.md: no demo placeholder")
    heads = [line for line in prose if re.match(r"\s*(#{2,}\s|<h[2-6])", line)]
    for name in HEADINGS:
        if not any(re.search(rf"\b{name}\b", h, re.I) for h in heads):
            bad.append(f"README.md: no {name} section")
    if not re.search(r"^\s*```+\s*mermaid\b", text, re.M):
        bad.append("README.md: no ```mermaid block")
    if not any(re.match(r"\s*\|?\s*:?-{3,}:?\s*\|", line) for line in prose):
        bad.append("README.md: no comparison table")
    return bad


def check(root):
    root = Path(root)
    bad = []

    def read(name):
        try:
            return (root / name).read_text(encoding="utf-8")
        except FileNotFoundError:
            bad.append(f"{name}: file is missing")
            return None

    readme = read("README.md")
    if readme is not None:
        bad += sections(readme) + unsourced("README.md", readme)
    for p in sorted((root / "docs").rglob("*.md")):
        rel = p.relative_to(root).as_posix()
        if "/_research/" not in rel:
            bad += unsourced(rel, p.read_text(encoding="utf-8"))
    contributing = read("CONTRIBUTING.md")
    if contributing is not None:
        if not re.search(r"\bCLA\b", contributing):
            bad.append("CONTRIBUTING.md: CLA is not mentioned")
        if not (root / "CLA.md").exists():
            bad.append("CLA.md: file is missing")
    security = read("SECURITY.md")
    if security is not None and ADVISORY not in security:
        bad.append(f"SECURITY.md: missing the advisories link {ADVISORY}")
    return bad


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    bad = check(args[0] if args else Path(__file__).resolve().parents[1])
    for b in bad:
        print(b)
    print(f"check_readme: {len(bad)} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
