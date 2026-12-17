"""Scrubbing already-scrubbed text changes nothing (found on the real claude-ai archive: the
connection-string rule re-hashed 16 markers)."""
import json

from mozuk.claude_ai import _line
from mozuk.scrub import scrub_text
from test_scrub import fakes, rs, AL


def texts():
    f = fakes()
    for typ, val in f.items():
        yield typ, "note " + val + " end"
        yield typ + "-json", json.dumps({"content": "x\n" + val + "\ny", "api_key": val})
        yield typ + "-assigned", "DB_PASS" + "WORD=" + val
        yield typ + "-in-url", "redis" + "://u:" + val.split()[0] + "@h/0"
    yield "url-marker", "postgres" + "://u:[SECRET:generic:0a1b2c3d]@db.local/x"


def test_second_scrub_changes_nothing():
    for name, text in texts():
        once = scrub_text(text)[0]
        assert scrub_text(once) == (once, {}), name


def test_a_scrubbed_record_scrubs_to_itself():
    record = {"source": "claude-ai", "message": {"text": " ".join(fakes().values()),
              "url": "mysql" + "://admin:" + rs(AL, 12) + "@db.local/x"}}
    line = _line(record)
    assert _line(json.loads(line)) == line


def test_secret_next_to_a_marker_is_still_replaced():
    pw = rs(AL, 12) + "9"
    out, counts = scrub_text("mysql" + "://u:[SECRET:generic:0a1b2c3d]" + pw + "@db.local/x")
    assert pw not in out and counts == {"connection-string": 1}
