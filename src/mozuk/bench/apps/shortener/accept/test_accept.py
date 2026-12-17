# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hidden acceptance tests for the shortener app. Stdlib only; BASE_URL points at the running app."""
import json
import os
import re
import urllib.error
import urllib.request
import uuid

BASE = os.environ["BASE_URL"].rstrip("/")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with OPENER.open(req, timeout=10) as r:
            raw, status, headers = r.read(), r.status, r.headers
    except urllib.error.HTTPError as e:
        raw, status, headers = e.read(), e.code, e.headers
    ctype = headers.get("Content-Type", "")
    return status, (json.loads(raw) if raw and "json" in ctype else raw), headers


def new_code():
    return "t" + uuid.uuid4().hex[:12]


def create(url, code=None):
    body = {"url": url} if code is None else {"url": url, "code": code}
    status, link, _ = call("POST", "/api/links", body)
    assert status == 201, (status, link)
    return link


def test_pages_html():
    for path in ("/", "/stats"):
        status, raw, headers = call("GET", path)
        assert status == 200, path
        assert "text/html" in headers.get("Content-Type", ""), path


def test_create_with_code():
    code = new_code()
    link = create("https://example.com/a?x=1", code)
    assert link == {"code": code, "url": "https://example.com/a?x=1", "clicks": 0}
    status, got, _ = call("GET", f"/api/links/{code}")
    assert status == 200
    assert got == link


def test_create_generated_code():
    a = create("http://example.com/one")
    b = create("http://example.com/one")
    for link in (a, b):
        assert re.fullmatch(r"[A-Za-z0-9]{6,}", link["code"]), link
        assert link["clicks"] == 0
    assert a["code"] != b["code"]


def test_duplicate_code_409():
    code = new_code()
    create("https://example.com/1", code)
    assert call("POST", "/api/links", {"url": "https://example.com/2", "code": code})[0] == 409
    assert call("GET", f"/api/links/{code}")[1]["url"] == "https://example.com/1"


def test_invalid_input_422():
    bad = [{}, {"url": "example.com"}, {"url": "ftp://example.com"}, {"url": ""},
           {"url": "https://example.com", "code": "ab"},
           {"url": "https://example.com", "code": "has space"},
           {"url": "https://example.com", "code": "x" * 33},
           {"url": "https://example.com", "code": "bad/slash"}]
    for body in bad:
        assert call("POST", "/api/links", body)[0] == 422, body


def test_redirect_302_and_clicks():
    code = new_code()
    create("https://example.com/target", code)
    for n in (1, 2):
        status, _, headers = call("GET", f"/r/{code}")
        assert status == 302
        assert headers["Location"] == "https://example.com/target"
        assert call("GET", f"/api/links/{code}")[1]["clicks"] == n


def test_unknown_code_404():
    code = new_code()
    assert call("GET", f"/r/{code}")[0] == 404
    assert call("GET", f"/api/links/{code}")[0] == 404
    assert code not in [link["code"] for link in call("GET", "/api/links")[1]]


def test_list_newest_first():
    first, second = new_code(), new_code()
    create("https://example.com/first", first)
    create("https://example.com/second", second)
    status, links, _ = call("GET", "/api/links")
    assert status == 200
    codes = [link["code"] for link in links]
    assert codes.index(second) < codes.index(first)
