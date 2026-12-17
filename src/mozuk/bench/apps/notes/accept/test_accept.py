# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hidden acceptance tests for the notes app. Stdlib only; BASE_URL points at the running app."""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASE = os.environ["BASE_URL"].rstrip("/")


def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw, status, headers = r.read(), r.status, r.headers
    except urllib.error.HTTPError as e:
        raw, status, headers = e.read(), e.code, e.headers
    ctype = headers.get("Content-Type", "")
    return status, (json.loads(raw) if raw and "json" in ctype else raw)


def create(title, body=""):
    status, note = call("POST", "/api/notes", {"title": title, "body": body})
    assert status == 201, (status, note)
    return note


def test_index_html():
    status, raw = call("GET", "/")
    assert status == 200
    assert b"<" in raw


def test_create_and_get():
    tag = uuid.uuid4().hex
    note = create(f"Title {tag}", "Body text")
    assert isinstance(note["id"], int)
    assert note["title"] == f"Title {tag}"
    assert note["body"] == "Body text"
    status, got = call("GET", f"/api/notes/{note['id']}")
    assert status == 200
    assert got == note


def test_body_defaults_to_empty():
    status, note = call("POST", "/api/notes", {"title": "No body " + uuid.uuid4().hex})
    assert status == 201
    assert note["body"] == ""


def test_title_required():
    for body in ({"body": "x"}, {"title": "", "body": "x"}, {"title": "   ", "body": "x"}):
        status, _ = call("POST", "/api/notes", body)
        assert status == 422, body


def test_list_newest_first():
    tag = uuid.uuid4().hex
    first, second = create(f"one {tag}"), create(f"two {tag}")
    status, notes = call("GET", "/api/notes")
    assert status == 200
    ids = [n["id"] for n in notes]
    assert first["id"] in ids and second["id"] in ids
    assert ids == sorted(ids, reverse=True)


def test_search_title_and_body_case_insensitive():
    tag = uuid.uuid4().hex
    in_title = create(f"Apple {tag}", "plain")
    in_body = create("Plain", f"has APPLE {tag} inside")
    create("Other " + uuid.uuid4().hex, "nothing")
    status, notes = call("GET", "/api/notes?q=" + urllib.parse.quote(f"apple {tag}"))
    assert status == 200
    assert [n["id"] for n in notes] == [in_body["id"], in_title["id"]]


def test_update():
    note = create("Old " + uuid.uuid4().hex, "old body")
    status, got = call("PUT", f"/api/notes/{note['id']}", {"title": "New title", "body": "new body"})
    assert status == 200
    assert got == {"id": note["id"], "title": "New title", "body": "new body"}
    assert call("GET", f"/api/notes/{note['id']}")[1] == got
    assert call("PUT", f"/api/notes/{note['id']}", {"title": " ", "body": "x"})[0] == 422


def test_missing_note_404():
    assert call("GET", "/api/notes/987654321")[0] == 404
    assert call("PUT", "/api/notes/987654321", {"title": "t", "body": "b"})[0] == 404
    assert call("DELETE", "/api/notes/987654321")[0] == 404


def test_delete():
    note = create("Delete me " + uuid.uuid4().hex)
    status, raw = call("DELETE", f"/api/notes/{note['id']}")
    assert status == 204
    assert not raw
    assert call("GET", f"/api/notes/{note['id']}")[0] == 404
    assert note["id"] not in [n["id"] for n in call("GET", "/api/notes")[1]]
    assert call("DELETE", f"/api/notes/{note['id']}")[0] == 404
