"""models.lock that is not valid JSON (zero-filled after a crash, cut off, not an object) must not break embedding:
it is rewritten. Found 2026-12-18: every uncached query failed with JSONDecodeError."""
import json

import pytest

from mozuk.forge.cache import write_lock


@pytest.mark.parametrize("bad", [b"\x00" * 64, b"", b'{"bge-m3": {"dig', b"[1, 2]", b"\xff\xfe"])
def test_a_broken_lock_is_rewritten(tmp_path, bad):
    p = tmp_path / "forge" / "models.lock"
    p.parent.mkdir()
    p.write_bytes(bad)
    write_lock(tmp_path, "bge-m3", "abc", 1024)
    assert json.loads(p.read_text("utf-8")) == {"bge-m3": {"digest": "abc", "dim": 1024}}


def test_a_good_lock_keeps_other_models(tmp_path):
    write_lock(tmp_path, "a", "1", 8)
    write_lock(tmp_path, "b", "2", 16)
    assert json.loads((tmp_path / "forge" / "models.lock").read_text("utf-8")) == {
        "a": {"digest": "1", "dim": 8}, "b": {"digest": "2", "dim": 16}}
