"""Blog and timeline rules, EN and BG: no paid-plan words, no em dash or double hyphen in prose, every post ends with
What's next, every post cites its sources, planned dates match the public roadmap, drafts stay out of the export.
The same rules run in the mkdocs hook (overrides/blog_rules.py), so a break also fails `mkdocs build --strict`."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "overrides"))
import blog_rules as rules  # noqa: E402

PAGES = [p for p in [*ROOT.glob("docs/blog/**/*.md"), *ROOT.glob("docs/bg/blog/**/*.md"),
                     ROOT / "docs" / "timeline.md", ROOT / "docs" / "bg" / "timeline.md"] if p.is_file()]
POSTS = [p for p in PAGES if "/posts/" in p.as_posix()]


def _rel(p):
    return p.relative_to(ROOT / "docs").as_posix()


def test_the_blog_and_timeline_pages_exist_in_both_languages():
    assert (ROOT / "docs" / "blog" / "index.md").is_file()
    assert (ROOT / "docs" / "bg" / "blog" / "index.md").is_file()
    assert (ROOT / "docs" / "timeline.md").is_file() and (ROOT / "docs" / "bg" / "timeline.md").is_file()


@pytest.mark.parametrize("page", PAGES, ids=lambda p: _rel(p))
def test_page_breaks_no_rule(page):
    assert rules.problems(_rel(page), page.read_text("utf-8")) == []


@pytest.mark.parametrize("text", [
    "Price: none.", "The Pro tier costs more.", "Enterprise plans.", "A waitlist opens soon.",
    "Цената е ниска.", "Има платен план.", "Абонаментът е скъп.", "Чакащи са две.", "Без план.",
    "Ценовата политика.", "Polar is a payment provider.",
])
def test_paid_plan_words_fail_in_both_languages(text):
    assert rules.problems("x.md", f"# T\n\n{text}\n\n## What's next\n")


@pytest.mark.parametrize("text", ["Планирано е за януари.", "The planned release is free.", "Безплатно и с отворен код."])
def test_ordinary_words_pass(text):
    assert rules.problems("x.md", f"# T\n\n{text}\n\n## What's next\n") == []


def test_em_dash_and_double_hyphen_fail_in_prose_but_not_in_code():
    assert rules.problems("x.md", "# T\n\nA \u2014 B\n\n## What's next\n")
    assert rules.problems("x.md", "# T\n\nA -- B\n\n## What's next\n")
    assert rules.problems("x.md", "# T\n\n```bash\nmozuk doctor --strict\n```\n\n## What's next\n") == []
    assert rules.problems("x.md", "# T\n\n| a | b |\n|---|---|\n\n## What's next\n") == []


def test_a_post_without_whats_next_fails():
    assert rules.problems("blog/posts/x.md", "# T\n\nBody.\n")
    assert rules.problems("blog/x.md", "# T\n\nBody.\n") == []


@pytest.mark.parametrize("post", POSTS, ids=lambda p: _rel(p))
def test_every_post_cites_its_sources(post):
    text = post.read_text("utf-8")
    m = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    assert m, "front matter missing"
    assert "sources:" in m.group(1), "a post must list the files its numbers come from"


@pytest.mark.parametrize("post", POSTS, ids=lambda p: _rel(p))
def test_sources_exist_in_the_lab_repo(post):
    if not (ROOT / "eval").is_dir():
        pytest.skip("lab only: eval/ is not in the public tree")
    text = post.read_text("utf-8")
    front = re.match(r"\A---\n(.*?)\n---\n", text, re.S).group(1)
    block = front.split("sources:", 1)[1] if "sources:" in front else ""
    listed = re.findall(r"^  - (\S+)$", block, re.M)
    assert listed, "sources is empty"
    for src in listed:
        assert (ROOT / src).is_file(), f"{src} is listed as a source but does not exist"


def test_timeline_planned_dates_match_the_roadmap():
    roadmap = (ROOT / "docs" / "roadmap.md").read_text("utf-8")
    timeline = (ROOT / "docs" / "timeline.md").read_text("utf-8")
    days = re.findall(r"\(target: (\w+ \d+ \w+ \d{4})\)", roadmap)
    assert days, "the roadmap has no target dates"
    for day in days:
        assert day in timeline, f"date {day} from the roadmap is not on the timeline"


def test_bulgarian_timeline_marks_future_items_planned():
    bg = (ROOT / "docs" / "bg" / "timeline.md").read_text("utf-8")
    assert bg.count('class="mz-tl-item planned"') == bg.count('<time>планирано')
