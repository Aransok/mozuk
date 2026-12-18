"""The layout report from the capture extension: the host accepts only the fixed shape, stores only the state, and the
doctor row reads it. Nothing here carries chat text."""
import json

import pytest

from mozuk.capture import host, layout
from mozuk.config import load_config
from mozuk.doctor import _check_capture_api, _check_capture_layout


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    cfg_file = tmp_path / "c.toml"  # never the user's real config
    cfg_file.write_text("[history.sources]\ncode = false\ncommit = false\nrules = false\n", "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(cfg_file))
    return load_config()


def _msg(**over):
    base = {"v": 1, "type": "layout", "state": "broken", "selector": "assistantText", "file": "selectors.js"}
    base.update(over)
    return base


def test_valid_layout_message_is_accepted():
    assert host.validate(_msg()) is None
    assert host.validate(_msg(state="ok")) is None


@pytest.mark.parametrize("over", [
    {"state": "maybe"},
    {"selector": "chat.assistantText"},
    {"file": "../../etc/passwd"},
])
def test_layout_message_with_anything_else_is_rejected(over):
    assert host.validate(_msg(**over)) is not None


def test_layout_message_with_an_extra_key_is_rejected():
    assert host.validate({**_msg(), "text": "hello"}) == "keys"


def test_layout_report_is_stored_and_read_back_without_text(cfg):
    reply = host.handle(cfg, json.dumps(_msg()).encode("utf-8"))
    assert reply["ok"] is True
    rec = layout.read(cfg)
    assert rec["state"] == "broken"
    assert set(rec) == {"state", "selector", "file", "date"}


def test_newer_ok_report_replaces_broken(cfg):
    host.handle(cfg, json.dumps(_msg()).encode("utf-8"))
    host.handle(cfg, json.dumps(_msg(state="ok")).encode("utf-8"))
    assert layout.read(cfg)["state"] == "ok"


def test_doctor_row_is_empty_then_warns_then_clears(cfg):
    assert _check_capture_layout(cfg, None).ok is None
    host.handle(cfg, json.dumps(_msg()).encode("utf-8"))
    broken = _check_capture_layout(cfg, None)
    assert broken.ok is False and "selectors.js" in broken.fix and "assistantText" in broken.fix
    host.handle(cfg, json.dumps(_msg(state="ok")).encode("utf-8"))
    assert _check_capture_layout(cfg, None).ok is True


def test_unreadable_layout_file_counts_as_no_report(cfg):
    p = layout.path(cfg["data_dir"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("not json", encoding="utf-8")
    assert layout.read(cfg) is None


def test_doctor_capture_order_check(cfg):
    from mozuk.capture import layout
    assert _check_capture_api(cfg, None).ok is None
    layout.save_api(cfg, {"state": "fallback", "reason": "timeout"})
    c = _check_capture_api(cfg, None)
    assert c.ok is False and c.warn and "did not answer in time" in c.detail
    layout.save_api(cfg, {"state": "ok"})
    assert _check_capture_api(cfg, None).ok is True
