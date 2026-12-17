"""P7 and P8: decisions mined from both history sources, judged y/n in a local file, superseded only by an approved
pair. Synthetic chats; the review files are rewritten by each sync and read back like Doan would edit them."""
import csv
import json

import zstandard
from test_history_index import Fake
from conftest import unframed
from mozuk import decisions, history, history_index, mcp_server

MSGS = [  # (chat uuid, title, date, sender, text)
    ("c1", "brochure", "2026-11-01", "human", "We decided to use Hetzner for the brochure site hosting."),
    ("c1", "brochure", "2026-11-05", "assistant", "Hosting notes are in the README."),
    ("c2", "search", "2026-11-10", "assistant", "Let's go with SQLite with FTS5 here."),
    ("c1", "brochure", "2026-12-01", "human", "We decided to use SuperHosting for the brochure site hosting instead."),
    ("c2", "search", "2026-11-10", "human", "yes do it"),  # confirms the suggestion above, so it counts
]


def _cfg(tmp_path, exclude=()):
    data = tmp_path / "data"
    lines = [json.dumps({"type": "message", "conversation": {"uuid": c, "name": title},
                         "message": {"uuid": f"m{i}", "sender": s, "text": t, "content": [{"type": "text", "text": t}],
                                     "created_at": f"{d}T10:00:00Z"}}) for i, (c, title, d, s, t) in enumerate(MSGS)]
    p = data / "archive" / history.CLAUDE_AI_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(zstandard.ZstdCompressor().compress(("\n".join(lines) + "\n").encode()))
    cfg = {"data_dir": data, "history": {"sources": {"code": False, "rules": False}, "exclude_titles": list(exclude)}}
    history_index.sync(cfg, embedder=Fake())
    return cfg


def _edit(path, key, col, answers):
    """Fill `col` like Doan would: answers maps a predicate on the row to y or n."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for test, v in answers:
            if test(r):
                r[col] = v
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return rows


def _all_real(cfg):
    _edit(decisions.review_path(cfg["data_dir"]), "id", "real", [(lambda r: True, "y")])


def _pair(cfg, v):
    _edit(decisions.pairs_path(cfg["data_dir"]), "pair", "supersede", [(lambda r: "Hetzner" in r["older_text"], v)])


def _texts(cfg, **kw):
    return [r["text"] for r in decisions.query(cfg, "brochure hosting", **kw)]


def test_mined_from_claude_ai_and_listed_for_review_only(tmp_path):
    cfg = _cfg(tmp_path)
    c = decisions.sync(cfg)
    assert (c["decisions"], c["from_claude-ai"], c["to_review"], c["real"], c["pairs_to_review"]) == (3, 3, 3, 0, 0)
    assert "Hosting notes" not in decisions.review_path(cfg["data_dir"]).read_text("utf-8-sig")  # not a decision
    assert decisions.query(cfg, "brochure hosting") == []  # nothing counts before a y
    assert decisions.pending(cfg["data_dir"]) == (3, 0)


def test_an_excluded_chat_is_never_mined(tmp_path):
    cfg = _cfg(tmp_path)
    (cfg["data_dir"] / "eval").mkdir()
    (cfg["data_dir"] / "eval" / "heldout_exclude.json").write_text(json.dumps(["c2"]))
    c = decisions.sync(cfg)
    assert (c["decisions"], c["to_review"]) == (2, 2)  # only the brochure chat's two decisions


def test_pair_proposed_but_nothing_superseded_without_a_y(tmp_path):
    cfg = _cfg(tmp_path)
    decisions.sync(cfg)
    _all_real(cfg)
    c = decisions.sync(cfg)
    assert (c["real"], c["pairs_to_review"], c["superseded"]) == (3, 1, 0)  # SQLite shares no topic, so one pair
    assert _texts(cfg)[0].startswith("We decided to use SuperHosting") and len(_texts(cfg)) == 2
    assert decisions.sync(cfg)["pairs_to_review"] == 1  # still waiting, not proposed twice


def test_approved_pair_hides_older_unless_include_history(tmp_path):
    cfg = _cfg(tmp_path)
    decisions.sync(cfg)
    _all_real(cfg)
    decisions.sync(cfg)
    _pair(cfg, "y")
    c = decisions.sync(cfg)
    assert (c["superseded"], c["pairs_to_review"]) == (1, 0)
    assert len(_texts(cfg)) == 1 and "SuperHosting" in _texts(cfg)[0]
    rows = decisions.query(cfg, "brochure hosting", include_history=True)
    assert len(rows) == 2 and rows[1]["valid_to"].startswith("2026-12-01") and rows[1]["superseded_by"] == rows[0]["id"]
    text = decisions.format_rows(rows)
    assert "SUPERSEDED on 2026-12-01 by: \"We decided to use SuperHosting" in text and f"id={rows[0]['id']})" in text
    assert "(2026-12-01, user," in text  # the superseding decision's date and author inline, not just its id


def test_rejected_pair_undoes_and_is_never_proposed_again(tmp_path):
    cfg = _cfg(tmp_path)
    decisions.sync(cfg)
    _all_real(cfg)
    decisions.sync(cfg)
    _pair(cfg, "y")
    decisions.sync(cfg)
    _pair(cfg, "n")
    c = decisions.sync(cfg)
    assert (c["superseded"], c["pairs_to_review"]) == (0, 0)
    assert len(_texts(cfg)) == 2


def test_not_real_is_hidden_and_excluded_chat_takes_its_decisions(tmp_path):
    cfg = _cfg(tmp_path)
    decisions.sync(cfg)
    _edit(decisions.review_path(cfg["data_dir"]), "id", "real",
          [(lambda r: True, "y"), (lambda r: "Hetzner" in r["around"], "n")])
    c = decisions.sync(cfg)
    assert (c["real"], c["not_real"]) == (2, 1) and _texts(cfg) == [MSGS[3][4]]
    cfg = _cfg(tmp_path, exclude=["search"])  # the SQLite chat leaves the index
    c = decisions.sync(cfg)
    assert c["decisions"] == 2 and "SQLite" not in decisions.review_path(cfg["data_dir"]).read_text("utf-8-sig")


def test_mcp_decisions_rows_first_then_history_fallback(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "_search_embedder", lambda c: Fake())
    decisions.sync(cfg)
    assert unframed(mcp_server.mozuk_decisions("brochure hosting")).startswith("no approved decision rows")
    _all_real(cfg)
    decisions.sync(cfg)
    _pair(cfg, "y")
    decisions.sync(cfg)
    out = unframed(mcp_server.mozuk_decisions("brochure hosting"))
    assert out.startswith("from approved decision rows") and "Hetzner" not in out
    assert out.endswith("1 older superseded row(s) hidden; include_history=true shows them")
    full = unframed(mcp_server.mozuk_decisions("brochure hosting", include_history=True))
    assert full.index("SuperHosting") < full.index("Hetzner") and "SUPERSEDED" in full and "hidden" not in full


def test_report_lines_are_numbers_only():
    assert decisions.follow_lines(0, 0) == []
    assert decisions.follow_lines(3, 1) == ["decisions waiting for y or n: 3", "supersede pairs waiting for y or n: 1"]


def test_review_shows_200_characters_centred_on_the_phrase():
    msg = "x" * 500 + " So we decided to use Hetzner for hosting. " + "y" * 500
    out = decisions.around(msg, "So we decided to use Hetzner for hosting.")
    assert out.startswith("...") and out.endswith("...") and len(out) == 206
    assert abs(out.index("decided to") - 103) <= 3  # the phrase sits in the middle
    assert decisions.around("We decided to use X.", "We decided to use X.") == "We decided to use X."


def test_suggested_column_survives_sync_and_never_counts_as_real(tmp_path):
    cfg = _cfg(tmp_path)
    decisions.sync(cfg)
    _edit(decisions.review_path(cfg["data_dir"]), "id", "suggested", [(lambda r: True, "y")])
    c = decisions.sync(cfg)
    assert c["real"] == 0 and c["to_review"] == 3
    with decisions.review_path(cfg["data_dir"]).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert {r["suggested"] for r in rows} == {"y"} and {r["real"] for r in rows} == {""}


def test_rule_files_are_real_decisions_cited_by_line_and_dated_by_commit(tmp_path):
    import subprocess

    cfg = _cfg(tmp_path)
    pb = tmp_path / "pb"
    (pb / ".claude" / "rules").mkdir(parents=True)
    rule = pb / ".claude" / "rules" / "routing.md"
    rule.write_text("---\nname: routing\n---\n# Routing\n\n- Send hard math to the big model first.\n", "utf-8")
    git = ["git", "-C", str(pb), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(git[:3] + ["init", "-q"], check=True)
    env = {"GIT_COMMITTER_DATE": "2026-10-01T10:00:00Z", "GIT_AUTHOR_DATE": "2026-10-01T10:00:00Z"}
    import os
    subprocess.run(git + ["add", "."], check=True)
    subprocess.run(git + ["commit", "-qm", "a"], check=True, env={**os.environ, **env})
    with rule.open("a", encoding="utf-8") as f:
        f.write("```\n- never inside a code block line\n```\n| a | b | c | d |\nNever route visual design to the math model.\n")
    env = {"GIT_COMMITTER_DATE": "2026-11-15T10:00:00Z", "GIT_AUTHOR_DATE": "2026-11-15T10:00:00Z"}
    subprocess.run(git + ["commit", "-qam", "b"], check=True, env={**os.environ, **env})
    glob = tmp_path / "global.md"
    glob.write_text("Plain prose is no rule.\n* Always ask before **deleting** user data.\n", "utf-8")
    cfg["playbook_path"] = str(pb)
    cfg["history"].update(sources={"code": False, "rules": True}, global_claude_md=str(glob))

    out = decisions.sync(cfg)

    assert out["from_rules"] == 3
    conn = decisions.open_db(cfg["data_dir"])
    rows = {r["text"]: dict(r) for r in conn.execute("SELECT * FROM decision WHERE source='rules'")}
    conn.close()
    assert set(rows) == {"Send hard math to the big model first.", "Never route visual design to the math model.",
                         "Always ask before deleting user data."}
    first, later = rows["Send hard math to the big model first."], rows["Never route visual design to the math model."]
    assert (first["archive_path"], first["line"], first["ts"][:10]) == ("claude-playbook/.claude/rules/routing.md", 6, "2026-10-01")
    assert (later["line"], later["ts"][:10]) == (11, "2026-11-15")  # the newest commit touching the line dates it
    assert all(r["real"] == "y" for r in rows.values())
    assert "math model" not in decisions.review_path(cfg["data_dir"]).read_text("utf-8-sig")  # never reviewed
    assert [r["text"] for r in decisions.query(cfg, "visual design")] == ["Never route visual design to the math model."]


def test_rule_removed_from_its_file_drops_out_on_the_next_sync(tmp_path):
    cfg = _cfg(tmp_path)
    pb = tmp_path / "pb"
    (pb / ".claude" / "rules").mkdir(parents=True)
    rule = pb / ".claude" / "rules" / "ship.md"
    rule.write_text("- Never push without asking first.\n- Always run the tests before a commit.\n", "utf-8")
    cfg["playbook_path"] = str(pb)
    cfg["history"].update(sources={"code": False, "rules": True}, global_claude_md=str(tmp_path / "none.md"))
    assert decisions.sync(cfg)["from_rules"] == 2

    rule.write_text("- Always run the tests before a commit.\n", "utf-8")
    assert decisions.sync(cfg)["from_rules"] == 1
    conn = decisions.open_db(cfg["data_dir"])
    texts = [r[0] for r in conn.execute("SELECT text FROM decision WHERE source='rules'")]
    conn.close()
    assert texts == ["Always run the tests before a commit."]
    assert decisions.query(cfg, "push asking") == []  # the removed rule no longer answers


def test_format_rows_marks_the_first_decision_and_later_restatements():
    rows = [{"id": "b", "ts": "2026-12-06T10:00", "line": 1, "source": "code", "project": "p", "archive_path": "a", "speaker": "user",
             "text": "the router hook stays off", "superseded_by": None},
            {"id": "a", "ts": "2026-12-04T10:00", "line": 1, "source": "code", "project": "p", "archive_path": "a", "speaker": "user",
             "text": "Approved: turn the router hook off", "superseded_by": None}]
    text = decisions.format_rows(rows, topic="router hook")
    assert "2026-12-04 code p a:1 user DECIDED" in text and "reconfirmed (decided 2026-12-04, id=a)" in text


def test_forgotten_lists_oldest_current_decisions_not_mentioned_recently(tmp_path):
    import datetime
    cfg = _cfg(tmp_path)
    decisions.sync(cfg)
    day = lambda s: datetime.datetime.fromisoformat(s).replace(tzinfo=datetime.timezone.utc)  # noqa: E731
    late = day("2027-02-01")
    assert [r["ts"][:10] for r in decisions.forgotten(cfg, now=late)] == ["2026-11-01", "2026-11-10", "2026-12-01"]
    assert len(decisions.forgotten(cfg, n=2, now=late)) == 2
    assert decisions.forgotten(cfg, now=day("2026-12-08")) == []  # each is named by a chunk of the last 30 days
    _all_real(cfg)
    decisions.sync(cfg)
    _pair(cfg, "y")
    decisions.sync(cfg)
    assert "Hetzner" not in " ".join(r["text"] for r in decisions.forgotten(cfg, now=late))  # superseded


def test_rule_files_read_claude_md_from_claude_home(tmp_path, monkeypatch):
    from mozuk.forge import playbook
    monkeypatch.setattr(playbook, "playbook_root", lambda cfg: tmp_path / "no-playbook")
    (tmp_path / "CLAUDE.md").write_text("- use synthetic rules only", "utf-8")
    files = decisions.rule_files({"claude_home": tmp_path})
    assert [f[2] for f in files] == [tmp_path / "CLAUDE.md"]
