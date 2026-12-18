import datetime as dt

from mozuk import report

NOW = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)


def test_weeks_split_and_no_content(tmp_path):
    for days, kind in [(1, "f3_note"), (2, "f3_error"), (3, "f3_error"), (9, "f3_error"), (20, "f3_error")]:
        report.record(tmp_path, kind, NOW - dt.timedelta(days=days))
    this, last = report.weeks(tmp_path, NOW)
    assert (this["f3_note"], this["f3_error"], last["f3_error"]) == (1, 2, 1)  # day 20 is in neither week
    assert "50%" in report.render(this, last)
    assert set(__import__("json").loads(report.events_path(tmp_path).read_text().splitlines()[0])) == {"ts", "kind"}


def test_f5_kinds_and_skip_reasons(tmp_path, capsys):
    for days, kind, reason in [(1, "f5_inject", None), (1, "f5_skip", "no_cue"), (2, "f5_skip", "no_cue"),
                               (3, "f5_skip", "slow"), (9, "f5_skip", "slow")]:
        report.record(tmp_path, kind, NOW - dt.timedelta(days=days), reason=reason)
    this, last = report.weeks(tmp_path, NOW)
    assert (this["f5_inject"], this["f5_skip"], last["f5_skip"]) == (1, 3, 1)
    assert report.skip_reasons(tmp_path, NOW) == {"no_cue": 2, "slow": 1}
    assert "F5 recalled history added" in report.render(this, last)
    report.record(tmp_path / "now", "f5_skip", reason="weak")
    report.run({"data_dir": tmp_path / "now"})
    assert "F5 skips this week by reason:" in capsys.readouterr().out


def test_empty_and_bad_lines_do_not_raise(tmp_path):
    assert "No events yet" in report.render(*report.weeks(tmp_path, NOW))
    report.events_path(tmp_path).parent.mkdir()
    report.events_path(tmp_path).write_text("not json\n{}\n", encoding="utf-8")
    assert report.weeks(tmp_path, NOW)[0]["handoff"] == 0
