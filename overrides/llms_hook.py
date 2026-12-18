# SPDX-License-Identifier: AGPL-3.0-or-later
"""mkdocs hook: writes llms.txt (index) and llms-full.txt (all page text) into the built site, from the docs."""
import re
from pathlib import Path

_pages = []


def on_page_markdown(markdown, page, config, files):
    if page.file.src_uri.startswith("_research/") or page.file.src_uri == "pricing-model.md":
        return markdown
    _pages.append((page.file.src_uri, page.title or page.file.src_uri, page.meta.get("description", ""), page.canonical_url, markdown))
    return markdown


def on_post_build(config):
    if "/bg/" in config["site_url"]:  # llms.txt stays English: the Bulgarian build (served under /bg/) writes none
        return
    site = config["site_url"].rstrip("/") + "/"
    index = [f"# {config['site_name']}", "", f"> {config['site_description']}", "", "## Docs", ""]
    full = [f"# {config['site_name']}", "", f"> {config['site_description']}", ""]
    for src, title, description, url, text in _pages:
        index.append(f"- [{title}]({url or site}): {description}".rstrip(": "))
        body = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
        full += ["", f"## {title}", "", f"Source: {url or site}", "", body.strip(), ""]
    out = Path(config["site_dir"])
    (out / "llms.txt").write_text("\n".join(index) + "\n", encoding="utf-8")
    (out / "llms-full.txt").write_text("\n".join(full) + "\n", encoding="utf-8")
    _pages.clear()
