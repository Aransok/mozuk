"""Auto DECISIONS.md (specs/decisions-md.md D1-D5). A small fake decision index, never the real config."""
import pytest
from mozuk import decisions, decisions_md
from mozuk import history_index as hi


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    data = tmp_path / "data"
    conn = decisions.open_db(data)
    rows = [("d1", "C:\\Work\\Shop", "2026-11-01T10:00:00Z", "We decided to use SQLite for the cart.", "y", "d2"),
            ("d2", "c:/work/shop", "2026-12-05T10:00:00Z", "Switch the cart from SQLite to Postgres.", "y", None),
            ("d3", "c:/work/shop", "2026-12-06T10:00:00Z", "Use EUR for every price.", None, None),
            ("d4", "c:/work/shop", "2026-12-07T10:00:00Z", "Not a real decision.", "n", None),
            ("d5", "c:/work/other", "2026-12-08T10:00:00Z", "Other project choice.", "y", None)]
    with conn:
        for i, (did, proj, ts, text, real, sup) in enumerate(rows):
            conn.execute("INSERT INTO decision(id, project, ts, line, text, real, superseded_by, confidence) "
                         "VALUES(?,?,?,?,?,?,?,?)", (did, proj, ts, i, text, real, sup, "high"))
    conn.close()
    assert hi.index_file(data).is_file()
    return {"data_dir": data}


def test_current_and_reversed_for_this_project_only(cfg):
    cur, rev = decisions_md.rows(cfg, "c:\\work\\shop")
    assert [r["id"] for r in cur] == ["d2"] and [r["id"] for r in rev] == ["d1"]
    text = decisions_md.render("c:/work/shop", cur, rev)
    assert "## Current" in text and "Switch the cart from SQLite to Postgres" in text
    assert "~~We decided to use SQLite for the cart.~~ Replaced 2026-12-05: Switch the cart" in text
    assert "Other project" not in text and "Not a real decision" not in text and "EUR" not in text


def test_all_adds_unreviewed_marked_never_rejected(cfg):
    cur, _rev = decisions_md.rows(cfg, "c:/work/shop", include_unreviewed=True)
    text = decisions_md.render("c:/work/shop", cur, [])
    assert "Use EUR for every price. (not reviewed)" in text and "Not a real decision" not in text


def test_write_only_over_its_own_file(cfg, tmp_path):
    repo = tmp_path / "shop"
    repo.mkdir()
    out = []
    assert decisions_md.run(cfg, repo, do_write=True, out=out.append) == 0 and "wrote" in out[0]
    assert (repo / "DECISIONS.md").read_text().startswith(decisions_md.HEADER)
    assert decisions_md.run(cfg, repo, do_write=True, out=out.append) == 0  # its own file: replaced
    (repo / "DECISIONS.md").write_text("# my own notes\n")
    assert decisions_md.run(cfg, repo, do_write=True, out=out.append) == 1 and "not overwritten" in out[-1]
    assert (repo / "DECISIONS.md").read_text() == "# my own notes\n"


def test_output_is_scrubbed():
    key = "sk_" + "live_" + "DecisionCanary123456ab"
    text = decisions_md.render("/w/p", [{"ts": "2026-12-01", "text": f"use {key} in prod", "real": "y"}], [])
    assert key not in text


def test_no_index_or_no_rows(tmp_path):
    assert decisions_md.rows({"data_dir": tmp_path / "none"}, "/w/p") == ([], [])
    assert "No decisions recorded" in decisions_md.render("/w/p", [], [])
