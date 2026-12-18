# SPDX-License-Identifier: AGPL-3.0-or-later
"""mkdocs hook: FAQPage structured data (JSON-LD) built from faq.md, word for word. The page's blocks are
"**Question?**" on one line and the answer under it; links, code marks and bold are reduced to their plain text.
The template (main.html) prints page.meta["faq_ld"] in a script tag."""
import json
import re

_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")


def plain(text):
    text = _LINK.sub(r"\1", text).replace("`", "").replace("**", "")
    return " ".join(text.split())


def faq_entities(markdown):
    body = re.sub(r"\A---\n.*?\n---\n", "", markdown, flags=re.S)
    out = []
    for block in re.split(r"\n\s*\n", body):
        lines = block.strip().split("\n")
        first = lines[0].strip()
        if len(lines) < 2 or not (first.startswith("**") and first.endswith("**")):
            continue
        q, a = plain(first), plain(" ".join(lines[1:]))
        if q.endswith("?") and a:
            out.append({"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}})
    return out


def faq_json(markdown):
    ents = faq_entities(markdown)
    if not ents:
        return ""
    ld = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": ents}
    return json.dumps(ld, ensure_ascii=False).replace("</", "<\\/")


def on_page_markdown(markdown, page, config, files):
    if page.file.src_uri == "faq.md":
        page.meta["faq_ld"] = faq_json(markdown)
    return markdown
