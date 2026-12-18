# SPDX-License-Identifier: AGPL-3.0-or-later
"""mkdocs hook for the two-language site (mkdocs.yml = English, mkdocs.bg.yml = Bulgarian under /bg/).
Material's language switcher and hreflang tags come from extra.alternate, which points at each language's home page.
This hook points them at the same page in the other language when that page exists, and adds hreflang x-default."""
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"
EN, BG = "https://aransok.github.io/mozuk/", "https://aransok.github.io/mozuk/bg/"


def counterpart(src_uri, bulgarian_build):
    """True when the page has a source file in the other language's docs tree."""
    other = DOCS / src_uri if bulgarian_build else DOCS / "bg" / src_uri
    return other.is_file()


def links(page, config):
    """(English URL, Bulgarian URL) for this page: the same page when it exists in both languages. A page in one
    language only links to itself and to the other language's home page."""
    bulgarian = config["theme"]["language"] == "bg"
    if page is None:
        return EN, BG
    if counterpart(page.file.src_uri, bulgarian):
        return EN + page.url, BG + page.url
    return (EN, BG + page.url) if bulgarian else (EN + page.url, BG)


def on_page_context(context, page, config, nav):
    en, bg = links(page, config)
    for alt in config["extra"].get("alternate", []):
        alt["link"] = bg if alt.get("lang") == "bg" else en
    return context


def on_post_page(output, page, config):
    en, _ = links(page, config)
    return output.replace("</head>", f'<link rel="alternate" hreflang="x-default" href="{en}">\n</head>', 1)
