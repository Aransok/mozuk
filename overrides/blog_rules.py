# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rules for the blog and the timeline, EN and BG. The mkdocs hook stops the build when a page breaks one; the same
functions are used by tests/test_blog_rules.py. Only the free, open-source core is written about: no price, plan,
waitlist or payment words. Whole words only: "planned" passes, "plan" fails; Bulgarian "планирано" passes, "план" fails."""
import re

try:  # the hook runs inside mkdocs; the pytest check runs without it
    from mkdocs.exceptions import PluginError
except ImportError:  # pragma: no cover
    PluginError = RuntimeError

# Matched case-insensitively.
PAID_WORDS = re.compile(
    r"\b(price|prices|priced|pricing|paid|subscription|subscriptions|subscribe|waitlist|wait list|tier|tiers|seat|"
    r"seats|checkout|billing|license key|paywall|lifetime deal)\b"
    # Bulgarian forms, whole words only (a stem would also catch unrelated words).
    r"|(?<!\w)(цена|цени|цената|цените|ценоразпис|ценова|ценовата|ценови|ценовите|платен|платена|платено|платени|платеният|платената|"
    r"абонамент|абонаменти|абонаментът|абонамента|план|плана|планът|плановете|планове|чакащи|чакаща|чакащ)(?!\w)",
    re.I)
# Tier and payment provider names from docs/pricing-model.md: matched as written, in both languages.
PAID_NAMES = re.compile(r"(?<!\w)(Pro|Team|Enterprise|Polar)(?!\w)")
WHATS_NEXT = re.compile(r"^## (What's next|Какво следва)\s*$", re.M)
EM_DASH = "\u2014"
BLOG_PAGES = ("blog/", "bg/blog/", "timeline.md", "bg/timeline.md")


def prose(text):
    """The text a reader reads: no front matter, no fenced code, no inline code."""
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"`[^`\n]*`", "", text)
    return "\n".join(line for line in text.split("\n") if not re.fullmatch(r"\|?[\s:|-]+\|?", line))


def problems(rel, text):
    """Every rule the page breaks, as messages. An empty list means the page is clean."""
    rel = rel.replace("\\", "/")
    body = prose(text)
    out = [f"{rel}: paid-plan word '{m.group(0)}'" for m in PAID_WORDS.finditer(body)]
    out += [f"{rel}: paid-plan name '{m.group(0)}'" for m in PAID_NAMES.finditer(body)]
    if EM_DASH in body:
        out.append(f"{rel}: contains an em dash")
    if "--" in body:
        out.append(f"{rel}: contains a double hyphen")
    if "/" + "blog/posts/" in "/" + rel and not WHATS_NEXT.search(text):
        out.append(f"{rel}: post has no 'What's next' section")
    return out


def is_blog_page(src_uri):
    src = src_uri.replace("\\", "/")
    return any(src == p or src.startswith(p) for p in BLOG_PAGES)


def on_page_markdown(markdown, page, config, files):
    if is_blog_page(page.file.src_uri):
        bad = problems(page.file.src_uri, markdown)
        if bad:
            raise PluginError("blog rules: " + "; ".join(bad))
    return markdown
