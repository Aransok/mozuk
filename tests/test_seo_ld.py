"""Structured data (JSON-LD) for the docs site: FAQPage from faq.md, same wording; the site version follows the release."""
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "overrides"))
import faq_ld  # noqa: E402


def test_faq_json_ld_has_every_question_of_the_page_word_for_word():
    md = (ROOT / "docs" / "faq.md").read_text("utf-8")
    ld = json.loads(faq_ld.faq_json(md))
    assert ld["@type"] == "FAQPage" and ld["@context"] == "https://schema.org"
    asked = re.findall(r"^\*\*(.+\?)\*\*$", md, flags=re.M)
    assert [e["name"] for e in ld["mainEntity"]] == asked and len(asked) >= 5
    for e in ld["mainEntity"]:
        assert e["@type"] == "Question" and e["acceptedAnswer"]["@type"] == "Answer" and e["acceptedAnswer"]["text"]
        assert "**" not in e["acceptedAnswer"]["text"] and "](" not in e["acceptedAnswer"]["text"]
    first = ld["mainEntity"][0]["acceptedAnswer"]["text"]
    assert first.startswith("No. The archive, index and embeddings stay on your machine.")


def test_faq_json_ld_cannot_close_the_script_tag():
    assert "</" not in faq_ld.faq_json("**Is </script> ok?**\nYes, a </b> too.\n")


def test_site_version_matches_the_release():
    site = re.search(r'^  version: "([^"]+)"', (ROOT / "mkdocs.yml").read_text("utf-8"), flags=re.M).group(1)
    assert site == tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]


def _front(path):
    import re
    text = (Path(__file__).resolve().parent.parent / path).read_text(encoding="utf-8").replace("\r\n", "\n")
    return dict(re.findall(r'^(\w+): "?(.*?)"?$', text.split("---")[1], re.M))


def test_home_pages_lead_with_claude_code_memory_and_fit_the_snippet():
    en, bg = _front("docs/index.md"), _front("docs/bg/index.md")
    assert en["seo_title"].startswith("Mozuk: local Claude Code memory") and en["description"].startswith("Claude Code memory")
    assert "Claude Code" in bg["seo_title"] and "Claude Code" in bg["description"]
    for page in (en, bg):
        assert len(page["description"]) <= 155 and len(page["seo_title"]) <= 70


def test_badge_and_footer_read_the_one_site_version():
    """The homepage badge (EN, BG) and the footer once said 0.1.0a1 three releases later: no literal version there."""
    sys.path.insert(0, str(ROOT / "overrides"))
    import version_hook
    for page in ("home.html", "home-bg.html"):
        text = (ROOT / "overrides" / page).read_text("utf-8")
        assert "{{ config.extra.version }}" in text and not re.search(r"\d+\.\d+\.\d+a\d", text)
    yml = (ROOT / "mkdocs.yml").read_text("utf-8")
    copyright = re.search(r"^copyright: >-\n((?:  .*\n)+)", yml.replace("\r\n", "\n"), flags=re.M).group(1)
    assert "{version}" in copyright and not re.search(r"\d+\.\d+\.\d+a\d", copyright)
    assert "overrides/version_hook.py" in yml
    cfg = version_hook.on_config({"copyright": "Alpha {version} |", "extra": {"version": "9.9.9a9"}})
    assert cfg["copyright"] == "Alpha 9.9.9a9 |"
