"""WRAP: Mozuk Wrapped (specs/wrapped.md W1-W4, W6, W7). A fixed fake index; same numbers every run."""
import sqlite3

import pytest
from mozuk import history_index as hi
from mozuk import wrapped


def _index(data, rows, decisions=(), fixes=(), prefix="c"):
    conn = hi.open_db(data)
    with conn:
        for i, (doc, project, ts) in enumerate(rows):
            conn.execute("INSERT INTO chunk(id, source, doc_id, project, ts, role, text, hash) VALUES(?,?,?,?,?,?,?,?)",
                         (f"{prefix}{i}", "code", doc, project, ts, "user", "SECRET CHAT TEXT never on the card", f"h{i}"))
        from mozuk import decisions as dec
        conn.executescript(dec.SCHEMA)
        for i, (ts, real, sup, valid_to) in enumerate(decisions):
            conn.execute("INSERT INTO decision(id, ts, real, superseded_by, valid_to, text) VALUES(?,?,?,?,?,?)",
                         (f"d{i}", ts, real, sup, valid_to, "decision text never on the card"))
    conn.close()
    if fixes:
        (data / "errfix").mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(data / "errfix" / "errfix.sqlite")
        c.execute("CREATE TABLE errfix(id TEXT, ts TEXT, fix TEXT)")
        c.executemany("INSERT INTO errfix VALUES(?,?,?)", [(str(i), ts, "fixed") for i, ts in enumerate(fixes)])
        c.commit()
        c.close()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    data = tmp_path / "data"
    data.mkdir()
    shop, mail = "C:\\Users\\doan\\code\\shop", "/home/doan/doan@mail.com-tools"
    rows = [("s1", shop, "2026-03-01T08:00:00Z"), ("s1", shop, "2026-03-01T08:30:00Z"), ("s2", shop, "2026-03-02T21:00:00Z"),
            ("s3", mail, "2026-03-03T21:10:00Z"), ("s4", "/w/api", "2026-03-10T21:20:00Z"),
            ("s5", shop, "2025-12-31T10:00:00Z")]  # last year: outside 2026
    _index(data, rows, decisions=[("2026-03-01T08:00:00Z", "y", None, None), ("2026-03-02T08:00:00Z", None, "d9",
                                   "2026-03-05T00:00:00Z"), ("2026-03-02T09:00:00Z", "n", None, None)],
           fixes=["2026-03-02T00:00:00Z", "2025-01-01T00:00:00Z"])
    return {"data_dir": data, "wrapped": {"enabled": True}}


def test_stats_are_exact_and_period_bound(cfg):
    _l, start, end = wrapped.period(year=2026)
    s = wrapped.stats(cfg, start, end, tz_hours=0)
    assert (s["sessions"], s["active_days"], s["streak"], s["messages"]) == (4, 4, 3, 5)
    assert (s["decisions"], s["reversed"], s["errors_fixed"], s["busiest_hour"]) == (2, 1, 1, 21)
    assert s["projects"][0] == ("C:\\Users\\doan\\code\\shop", 2)
    assert wrapped.stats(cfg, start, end, tz_hours=0) == s  # W6: same numbers every run
    assert wrapped.period(month="2026-12")[1:] == ("2026-12-01", "2027-01-01")


def test_off_by_default(tmp_path):
    out = []
    assert wrapped.run({"data_dir": tmp_path}, out=out.append) == 2 and "off" in out[0]


def test_all_hides_names_and_card_has_no_chat_text_or_paths(cfg):
    _l, start, end = wrapped.period(year=2026)
    s = wrapped.stats(cfg, start, end, tz_hours=0)
    lines, projects = wrapped.choose(s, take_all=True)
    card = wrapped.svg("2026", lines, projects)
    assert [p for p, _ in projects] == ["Project A", "Project B", "Project C"]
    for leak in ("SECRET CHAT TEXT", "decision text", "doan", "Users", "mail.com", "C:"):
        assert leak not in card
    assert "4 sessions" in card and "remembered by Mozuk" in card
    assert "remembered by Mozuk" not in wrapped.svg("2026", lines, projects, brand=False)  # W7


def test_user_picks_lines_and_each_name(cfg):
    _l, start, end = wrapped.period(year=2026)
    s = wrapped.stats(cfg, start, end, tz_hours=0)
    answers = iter(["y", "n", "", "", "", "", "", "", "", "y", "y"])
    asked = []
    lines, projects = wrapped.choose(s, ask=lambda p: asked.append(p) or next(answers))
    keys = [k for k, _ in lines]
    assert "active_days" not in keys and "sessions" in keys
    names = [p for p, _ in projects]
    assert names == ["shop", "Project B", "api"]  # yes to shop and api; the mail-like folder is never even offered
    assert not any("mail.com" in a for a in asked)


def test_run_writes_svg_and_html(cfg, tmp_path, monkeypatch):
    import datetime
    monkeypatch.setattr(wrapped, "period", lambda m=None, y=None, today=None: ("2026", "2026-01-01", "2027-01-01"))
    out = []
    assert wrapped.run(cfg, take_all=True, out=out.append) == 0
    svg = (cfg["data_dir"] / "wrapped" / "wrapped-2026.svg").read_text()
    assert svg.startswith("<svg") and 'width="1200"' in svg and "My 2026 with Claude Code" in svg
    assert (cfg["data_dir"] / "wrapped" / "wrapped-2026.html").is_file()
    assert datetime  # noqa: B018


def test_fast_on_a_year(cfg, tmp_path):
    import time
    rows = [(f"x{i // 20}", f"/w/p{i % 7}", f"2026-{1 + i % 12:02d}-{1 + i % 28:02d}T{i % 24:02d}:00:00Z")
            for i in range(20000)]
    _index(cfg["data_dir"], rows, prefix="y")
    t = time.monotonic()
    wrapped.stats(cfg, "2026-01-01", "2027-01-01", tz_hours=0)
    assert time.monotonic() - t < 3  # W6
