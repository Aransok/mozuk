"""Docs site home page: numbers match their source, colours pass WCAG AA, nothing loads from another host."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOME = (ROOT / "overrides" / "home.html").read_text("utf-8")
NUMBERS = (ROOT / "docs" / "_research" / "numbers.md").read_text("utf-8")
CSS = (ROOT / "docs" / "assets" / "site.css").read_text("utf-8")

# What each number on the home page must match in numbers.md.
SOURCE = {"0 of 20": "0 of 20 invented", "42 of 45": "42 of 45 (93%)", "82 of 100": "82 of 100",
          "20 of 20": "20 planted secrets all replaced", "4.8x": "~4.8x compression"}


def _slug(heading):
    return re.sub(r"[^a-z0-9 -]", "", heading.lower()).replace(" ", "-")


def test_every_home_number_is_in_numbers_md_and_links_to_its_section():
    shown = re.findall(r'href="\{\{ numbers_url \}\}#([a-z0-9-]+)">\s*<b class="mz-lab">[^<]+</b><strong>([^<]+)</strong>', HOME)
    assert sorted(n for _, n in shown) == sorted(SOURCE)
    anchors = {_slug(h) for h in re.findall(r"^## (.+)$", NUMBERS, re.M)}
    for anchor, number in shown:
        assert SOURCE[number] in NUMBERS, number
        assert anchor in anchors, (number, anchor)
    assert "dev set, not held-out" in HOME and "Dev set, not held-out" in NUMBERS


def _lum(hex_):
    c = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _ratio(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_text_colours_pass_wcag_aa_in_both_schemes():
    for scheme in ("default", "slate"):
        block = re.search(r'\[data-md-color-scheme="%s"\] \{(.*?)\}' % scheme, CSS, re.S).group(1)
        var = dict(re.findall(r"--(mz-[a-z]+): (#[0-9A-Fa-f]{6});", block))
        for fg in ("mz-text", "mz-muted", "mz-link"):
            for bg in ("mz-page", "mz-surface"):
                assert _ratio(var[fg], var[bg]) >= 4.5, (scheme, fg, bg, round(_ratio(var[fg], var[bg]), 2))
    assert _ratio("#0B0F14", "#3DD6A3") >= 4.5  # primary button text
    assert "--mz-muted)" in re.search(r"\.md-code__button::after \{[^}]*\}", CSS).group(0)  # copy icon: 7:1 on the code background


def test_no_asset_loads_from_another_host():
    remote = re.compile(r'(?:src|srcset)\s*=\s*["\']https?:|<link[^>]+href\s*=\s*["\']https?:|url\(\s*["\']?https?:|@import',
                        re.I)
    files = [*ROOT.joinpath("overrides").glob("*.html"), *ROOT.joinpath("docs").glob("*.md"),
             ROOT / "docs" / "assets" / "site.css"]
    hits = [f.name for f in files if remote.search(f.read_text("utf-8"))]
    assert hits == []
    cfg = (ROOT / "mkdocs.yml").read_text("utf-8")
    source = (ROOT / "overrides" / "partials" / "source.html").read_text("utf-8")
    assert 'class="md-source"' in source and 'data-md-component="source"' not in source  # no GitHub API call, no stars
    assert "font: false" in cfg and "analytics" not in cfg and "mermaid" not in cfg  # mermaid loads from a CDN


def test_overrides_are_exported():
    if not (ROOT / "scripts" / "export_public.py").exists():
        pytest.skip("lab only: the export script is not part of the public tree")
    sys.path.insert(0, str(ROOT / "scripts"))
    import export_public
    assert export_public.allowed("overrides/home.html") and export_public.allowed("overrides/main.html")
