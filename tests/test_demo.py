"""F6: mozuk demo on a bundled synthetic history, isolated from the user's real data."""
from datetime import datetime, timezone

from pathlib import Path

import pytest

from mozuk import demo


def _real(tmp_path):
    cfg = {"data_dir": tmp_path / "mozuk" / "data", "projects_root": tmp_path / "claude" / "projects",
           "claude_home": tmp_path / "claude", "zstd_level": 3, "f4": {"enabled": True}}
    cfg["projects_root"].mkdir(parents=True)
    return cfg


@pytest.fixture
def real(tmp_path):
    """A user's real setup: the demo must never read or write any of it."""
    return _real(tmp_path)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """One built demo shared by the read-only tests (a build takes a couple of seconds)."""
    cfg = _real(tmp_path_factory.mktemp("demo"))
    demo.build(cfg)
    return cfg


def test_story_is_the_same_every_time():
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    a = [s.lines for s in demo.sessions(now)]
    b = [s.lines for s in demo.sessions(now)]
    assert a == b and len(a) == 8


def test_build_stays_out_of_the_real_folders(built):
    assert not built["data_dir"].exists()  # the real data dir is never created
    assert list(built["projects_root"].iterdir()) == []
    root = demo.root_for(built)
    assert (root / demo.MARKER).is_file()
    d = demo.demo_cfg(built)
    assert d["data_dir"] == root / "data" and "f4" not in d


def test_reversed_decision_comes_back_newest_first(built):
    out = demo.ask(built, "what did we decide about the cart database?")
    assert "Postgres" in out and "SQLite" in out
    assert out.index("switch the cart from SQLite to Postgres") < out.index("We decided to use SQLite for the cart")


def test_the_old_fix_is_found(built):
    assert "X-CSRFToken" in demo.ask(built, "how did we fix the CSRF token error on checkout?")


def test_handoff_names_the_last_task(built):
    assert "coupon code field" in demo.handoff_for(built, "demo-shop")
    assert "elevation totals" in demo.handoff_for(built, "trail-map")
    assert "pick one of" in demo.handoff_for(built, "nope")


def test_answers_stay_small(built):
    for _, q in demo.EXAMPLES:
        assert len(demo.ask(built, q).encode("utf-8")) < 4000


def test_run_prints_examples_and_handoff(real):
    lines = []
    assert demo.run(real, out=lines.append) == 0
    text = "\n".join(lines)
    assert "Nothing here is your data" in text and "mozuk handoff" in text
    assert all(q in text for _, q in demo.EXAMPLES)
    lines.clear()
    assert demo.run(real, "ask", [], out=lines.append) == 1  # a question is required
    assert demo.run(real, "ask", ["what", "rate", "limit", "did", "we", "set?"], out=lines.append) == 0
    assert "60" in lines[-1]


def test_clean_deletes_only_a_demo_folder(real, tmp_path):
    built = real
    demo.build(built)
    assert demo.clean(built).startswith("deleted")
    assert not demo.root_for(built).exists()
    assert demo.clean(built) == "nothing to clean"
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("mine")
    with pytest.raises(SystemExit):
        demo.clean(built, root=other)
    with pytest.raises(SystemExit):
        demo.build(built, root=other)
    assert (other / "keep.txt").read_text() == "mine"


def test_reset_rebuilds(real):
    demo.build(real)
    marker = demo.root_for(real) / "data"
    assert marker.exists()
    assert demo.run(real, "handoff", ["demo-shop"], reset=True, out=lambda s: None) == 0
    assert (demo.root_for(real) / demo.MARKER).is_file()


def test_demo_ignores_reranker_and_expansion_from_the_real_config():
    cfg = {"data_dir": Path("/x/real/data"), "history": {"rerank_url": "http://127.0.0.1:9", "expand": "on"}}
    h = demo.demo_cfg(cfg)["history"]
    assert h["rerank_url"] == "" and h["expand"] == "off" and h["summary"] is False


def test_no_database_left_open_after_build_and_ask(tmp_path):
    import gc
    import warnings
    cfg = {"data_dir": tmp_path / "real" / "data", "history": {}}
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always", ResourceWarning)
        demo.build(cfg)
        demo.ask(cfg, "what did we decide about the cart database?")
        demo.handoff_for(cfg, "demo-shop")
        gc.collect()
    assert not [x for x in w if "unclosed database" in str(x.message)]


def test_demo_index_holds_only_the_synthetic_sessions(real):
    """Seen on a real machine: the demo index took 562 commit chunks from the user's own repos."""
    from mozuk.history import history_config
    real["history"] = {"sources": {"commit": True, "rules": True, "cursor": True}}
    src = history_config(demo.demo_cfg(real))["sources"]
    assert src["code"] and not any(v for k, v in src.items() if k != "code")
