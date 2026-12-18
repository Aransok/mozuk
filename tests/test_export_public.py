"""A5: the export copies only public paths and refuses a tree with eval question text or a personal value."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "export_public.py"
if not SCRIPT.exists():
    pytest.skip("export script is lab-only", allow_module_level=True)
if subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True).returncode:
    pytest.skip("needs the lab git checkout", allow_module_level=True)

spec = importlib.util.spec_from_file_location("export_public", SCRIPT)
ex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ex)


def test_allowlist_keeps_code_and_drops_lab_files():
    assert ex.allowed("src/mozuk/cli.py") and ex.allowed("README.md") and ex.allowed("scripts/check_private.py")
    for lab in ("eval/gold/judge-calibration.json", "specs/alpha-v0.1-build.md", "BACKLOG.md", "STATUS.md",
                "scripts/ab_e2e.py", "ideas/x.md", "reports/x.md", "srcfoo/x.py"):
        assert not ex.allowed(lab), lab
    assert ex.allowed("docs/quickstart.md") and not ex.allowed("docs/pricing-model.md")


def test_check_links_finds_a_missing_target_and_a_missing_nav_page(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("[ok](b.md) [gone](pricing-model.md) [web](https://x.y/z.md) [top](#h)", "utf-8")
    (tmp_path / "docs" / "b.md").write_text("x", "utf-8")
    (tmp_path / "mkdocs.yml").write_text("nav:\n  - A: a.md\n  - Pricing: pricing-model.md\n", "utf-8")
    assert ex.check_links(tmp_path) == ["docs/a.md: link to missing pricing-model.md",
                                        "mkdocs.yml: nav entry for missing docs/pricing-model.md"]


def test_eval_questions_read_nested_q_fields_and_skip_short_ones(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps([{"q": "Which embedding model won the bakeoff in December?"},
                                                 {"q": "short one"}]), "utf-8")
    (tmp_path / "b.json").write_text(json.dumps({"sampled": [{"question": "Where  did we  put the reranker port?"}]}), "utf-8")
    assert ex.eval_questions(tmp_path) == {"which embedding model won the bakeoff in december?",
                                           "where did we put the reranker port?"}


def test_export_refuses_planted_eval_question_and_personal_value(tmp_path, monkeypatch):
    readme = (ROOT / "README.md").read_text("utf-8")
    sentence = next(line.strip() for line in readme.splitlines() if len(line.strip()) > 40 and "<" not in line)
    data = tmp_path / "data"
    (data / "eval").mkdir(parents=True)
    (data / "eval" / "planted.json").write_text(json.dumps([{"q": sentence}]), "utf-8")
    monkeypatch.setattr(ex, "check_secrets", lambda out: [])  # gitleaks has its own pre-commit run
    monkeypatch.setattr(ex, "personal_needles", lambda: ["license"])  # stands in for a home path
    bad = ex.run("HEAD", tmp_path / "out", data, tests=False)
    assert any(b.startswith("README.md: contains 1 eval question") for b in bad), bad
    assert any("contains personal value" in b for b in bad), bad
    assert not (tmp_path / "out" / "specs").exists() and not (tmp_path / "out" / "eval").exists()


def test_export_passes_clean_and_refuses_non_empty_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "check_secrets", lambda out: [])
    monkeypatch.setattr(ex, "personal_needles", lambda: [])
    assert ex.run("HEAD", tmp_path / "out", tmp_path / "nodata", tests=False) == []
    assert (tmp_path / "out" / "src" / "mozuk" / "cli.py").exists()
    assert ex.run("HEAD", tmp_path / "out", tmp_path / "nodata", tests=False) == [f"{tmp_path / 'out'} is not empty; give a new folder"]


def test_public_ci_turns_on_push_and_pull_request_triggers(tmp_path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("name: CI\non:\n  workflow_dispatch:\n\njobs: {}\n", encoding="utf-8")
    assert ex.public_ci(tmp_path) == []
    text = (wf / "ci.yml").read_text(encoding="utf-8")
    assert "  push:\n    branches: [main]\n  pull_request:\n  workflow_dispatch:\n" in text


def test_public_ci_refuses_an_unexpected_trigger_block(tmp_path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("on: [push]\n", encoding="utf-8")
    assert ex.public_ci(tmp_path) and "ci.yml" in ex.public_ci(tmp_path)[0]


def test_lab_ci_has_the_block_the_export_rewrites_and_runs_macos():
    text = (ex.ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert text.count("on:\n  workflow_dispatch:\n") == 1
    assert "macos-latest" in text


def test_public_roadmap_is_the_site_page_with_absolute_links(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "ROADMAP.md").write_text("# Internal roadmap\nlab only\n", encoding="utf-8")
    (tmp_path / "docs" / "roadmap.md").write_text(
        '---\ndescription: "x"\n---\n# Roadmap\n\nSee [the story](story.md) and [docs](https://x.org/a.md).\n',
        encoding="utf-8")
    assert ex.public_roadmap(tmp_path) == []
    out = (tmp_path / "ROADMAP.md").read_text(encoding="utf-8")
    assert out == ("# Roadmap\n\nAlso on the docs site: https://aransok.github.io/mozuk/roadmap/\n\n"
                   "See [the story](https://aransok.github.io/mozuk/story/) and [docs](https://x.org/a.md).\n")


def test_bulgarian_pages_and_bulgarian_build_are_exported():
    assert ex.allowed("docs/bg/index.md") and ex.allowed("docs/bg/blog/posts/2026-12-17-alpha-is-out.md")
    assert ex.allowed("mkdocs.bg.yml") and ex.allowed("overrides/home-bg.html")


def test_a_draft_blog_post_is_not_exported_and_a_published_one_is():
    assert ex.is_draft("---\ndate: 2026-12-17\ndraft: true\n---\n# T\n")
    assert not ex.is_draft("---\ndate: 2026-12-17\n---\n# T\n\ndraft: true in the body does not count\n")
    assert not ex.is_draft("# no front matter\n")
    assert ex.POST.match("docs/bg/blog/posts/x.md") and ex.POST.match("docs/blog/posts/x.md")
    assert not ex.POST.match("docs/blog/index.md")


def test_the_export_drops_draft_posts_from_the_tree():
    tar_names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "docs/blog/posts"], capture_output=True, text=True,
                               check=True).stdout.split()
    if not tar_names:
        pytest.skip("no blog posts in the lab tree yet")
    drafts = [n for n in tar_names if ex.is_draft((ROOT / n).read_text("utf-8"))]
    assert drafts, "the lab tree has drafts; the export must leave them out"


def test_is_draft_reads_crlf_front_matter():
    # git archive on Windows (core.autocrlf) writes CRLF; drafts leaked into the export before this.
    assert ex.is_draft("---\r\ndate: 2026-12-17\r\ndraft: true\r\n---\r\n# T\r\n")
