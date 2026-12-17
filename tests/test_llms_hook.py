import importlib.util
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location("llms_hook", Path(__file__).resolve().parents[1] / "overrides" / "llms_hook.py")
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


def page(src, title, description):
    return SimpleNamespace(file=SimpleNamespace(src_uri=src), title=title, meta={"description": description},
                           canonical_url=f"https://x.test/{src}/")


def test_llms_files_list_pages_and_skip_lab_only(tmp_path):
    cfg = {"site_url": "https://x.test/", "site_name": "Mozuk", "site_description": "Local memory.", "site_dir": str(tmp_path)}
    hook.on_page_markdown("---\ndescription: a\n---\nBody A", page("guides/a.md", "A", "About A"), cfg, None)
    hook.on_page_markdown("secret plan", page("pricing-model.md", "Pricing", "x"), cfg, None)
    hook.on_page_markdown("note", page("_research/n.md", "N", "x"), cfg, None)
    hook.on_post_build(cfg)
    index = (tmp_path / "llms.txt").read_text(encoding="utf-8")
    full = (tmp_path / "llms-full.txt").read_text(encoding="utf-8")
    assert "[A](https://x.test/guides/a.md/): About A" in index and "Pricing" not in index
    assert "Body A" in full and "description: a" not in full and "secret plan" not in full and "note" not in full
