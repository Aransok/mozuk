"""doctor warns when the scrub rules changed since the archive was last scrubbed (dev.to question)."""
import json


from mozuk import rescrub
from mozuk.doctor import run_checks
from test_doctor import cfg  # noqa: F401  (the fixture: a healthy install with one archive file)


def row(c):
    return next(x for x in run_checks(c) if x.name == "scrub rules")


def test_unstamped_archive_is_a_warn_with_the_rescrub_advice(cfg):  # noqa: F811
    (cfg["data_dir"] / "archive" / rescrub.STAMP).unlink()  # the fixture archive is stamped; an old install is not
    r = row(cfg)
    assert r.ok is False and r.warn and "no record" in r.detail and "mozuk archive --rescrub" in r.fix


def test_stamp_with_current_rules_is_ok(cfg):  # noqa: F811
    assert row(cfg).ok is True


def test_changed_rules_warn(cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(rescrub, "rules_hash", lambda: "0123456789abcdef")
    r = row(cfg)
    assert r.ok is False and r.warn and "changed" in r.detail and "--rescrub" in r.fix


def test_a_broken_stamp_counts_as_no_record(cfg):  # noqa: F811
    (cfg["data_dir"] / "archive" / rescrub.STAMP).write_text("{nope", encoding="utf-8")
    assert "no record" in row(cfg).detail


def test_empty_archive_is_ok(cfg):  # noqa: F811
    (cfg["data_dir"] / "archive" / "a.jsonl.zst").unlink()
    assert row(cfg).ok is True


def test_rescrub_apply_writes_the_stamp_and_dry_run_does_not(cfg):  # noqa: F811
    import zstandard
    d = cfg["data_dir"]
    (d / "archive" / "a.jsonl.zst").write_bytes(zstandard.ZstdCompressor().compress(b'{"a": 1}\n'))
    (d / "archive" / rescrub.STAMP).unlink()
    rescrub.run(d, apply=False, progress=lambda _l: None)
    assert rescrub.stamped(d) is None
    rescrub.run(d, apply=True, progress=lambda _l: None)
    assert rescrub.stamped(d) == rescrub.rules_hash() and json.loads((d / "archive" / rescrub.STAMP).read_text())["rules"]
    assert row(cfg).ok is True


def test_first_archive_run_stamps_a_fresh_archive(tmp_path, monkeypatch):
    from mozuk import cli
    d = tmp_path / "data"
    cfg = {"data_dir": d, "projects_root": tmp_path / "p", "zstd_level": 3, "claude_home": tmp_path / "c"}
    (cfg["projects_root"]).mkdir()
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    cli.run_archive()
    assert rescrub.stamped(d) == rescrub.rules_hash()
