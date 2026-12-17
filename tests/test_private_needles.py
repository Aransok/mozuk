import os

from mozuk import private


def test_generic_account_name_is_not_a_needle_but_its_home_is(monkeypatch):
    monkeypatch.setattr(os.path, "expanduser", lambda p: "/root")
    monkeypatch.setattr(private.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": ""})())
    needles = private.personal_needles()
    assert "root" not in needles and "/root" in needles


def test_a_real_user_name_stays_a_needle(monkeypatch):
    monkeypatch.setattr(os.path, "expanduser", lambda p: "/home/someperson")
    monkeypatch.setattr(private.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": ""})())
    assert "someperson" in private.personal_needles()
