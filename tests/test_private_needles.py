import os

from mozuk import private


def test_user_name_is_a_needle_even_when_generic(monkeypatch):
    monkeypatch.setattr(os.path, "expanduser", lambda p: "/home/runner")
    monkeypatch.setattr(private.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": ""})())
    assert "runner" in private.personal_needles()  # the draft packet must still scrub it
    assert "runner" in private.GENERIC_USERS  # the export scan skips it


def test_a_real_user_name_stays_a_needle(monkeypatch):
    monkeypatch.setattr(os.path, "expanduser", lambda p: "/home/someperson")
    monkeypatch.setattr(private.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": ""})())
    assert "someperson" in private.personal_needles()
