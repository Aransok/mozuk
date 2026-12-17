import json

from mozuk import cli, heldout


def test_q_appends_with_a_timestamp_and_never_searches(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: {"data_dir": str(tmp_path)})
    import mozuk.history_index as hi
    monkeypatch.setattr(hi, "search", lambda *a, **k: (_ for _ in ()).throw(AssertionError("searched")))
    assert cli.main(["q", "what", "is", "the", "plan"]) == 0
    assert cli.main(["q", "second question"]) == 0
    q = json.loads(heldout.queue_path(tmp_path).read_text("utf-8"))
    assert [x["q"] for x in q] == ["what is the plan", "second question"] and all(x["ts"] for x in q)
    capsys.readouterr()
    assert cli.main(["q", "--list"]) == 0
    out = capsys.readouterr().out
    assert "what is the plan" in out and "queued=2 of 15" in out


def test_reminder_only_at_fifteen_and_without_question_text(tmp_path):
    for i in range(14):
        heldout.add(tmp_path, f"question number {i}")
    assert heldout.reminder(tmp_path) == ""
    heldout.add(tmp_path, "question number 14")
    line = heldout.reminder(tmp_path)
    assert "15 questions" in line and "question number" not in line


def test_author_tags_and_scoring_groups(tmp_path):
    heldout.add(tmp_path, "a question Doan wrote for the set today")
    heldout.add(tmp_path, "a question chat Claude drafted for the set", by="claude")
    heldout.tag(tmp_path, 1, "doan")
    qs = heldout.as_questions(tmp_path)
    assert [q["tags"] for q in qs] == [["by:doan", "group:coverage"], ["by:claude", "group:coverage"]]  # no gold yet
    from mozuk import history_eval
    rows = {"rows": [("H1", ["by:doan"], 1, 1), ("H2", ["by:claude"], 0, 0)]}
    assert history_eval.by_tag(rows) == {"by:claude": [1, 0, 0], "by:doan": [1, 1, 1]}  # one line per author
