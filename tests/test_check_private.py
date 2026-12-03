import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "check_private", Path(__file__).parents[1] / "scripts" / "check_private.py")
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)


def test_blocks_needle_and_mozuk_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ok.txt").write_text("nothing here")
    (tmp_path / "bad.txt").write_text("path C:/Users/someperson/x")
    (tmp_path / ".mozuk").mkdir()
    (tmp_path / ".mozuk" / "a.txt").write_text("x")
    bad = cp.check(["ok.txt", "bad.txt", ".mozuk/a.txt"], {"c:/users/someperson"})
    assert len(bad) == 2 and bad[0].startswith("bad.txt") and ".mozuk" in bad[1]
    assert "someperson" not in " ".join(bad)  # value never printed


def test_noreply_email_allowed():
    assert cp.ALLOWED_EMAIL.search("1+x@users.noreply.github.com")
    assert not cp.ALLOWED_EMAIL.search("someone@gmail.com")
