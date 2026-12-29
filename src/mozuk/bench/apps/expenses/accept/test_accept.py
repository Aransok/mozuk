# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hidden acceptance tests for the expenses app. Stdlib only; BASE_URL points at the running app."""
import itertools
import json
import os
import random
import urllib.error
import urllib.request

BASE = os.environ["BASE_URL"].rstrip("/")
CATEGORIES = ["food", "transport", "home", "fun", "other"]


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


# A random far-future start, so earlier data in the same database does not interfere. Every call then takes its own
# month, two apart: the month after each one stays free for the test that needs a neighbour, and none is December.
_MONTHS = itertools.count(random.randrange(2100 * 12, 2900 * 12, 2), 2)


def fresh_month():
    year, month = divmod(next(_MONTHS), 12)
    return f"{year}-{month + 1:02d}"


def add(amount, category, date, note=""):
    status, exp = call("POST", "/api/expenses",
                       {"amount": amount, "category": category, "date": date, "note": note})
    assert status == 201, (status, exp)
    return exp


def summary(month):
    status, s = call("GET", f"/api/summary?month={month}")
    assert status == 200, (status, s)
    return s


def test_index_html():
    status, raw = call("GET", "/")
    assert status == 200
    assert b"<" in raw


def test_create_expense():
    month = fresh_month()
    exp = add("12.5", "food", f"{month}-03", "lunch")
    assert isinstance(exp["id"], int)
    assert exp["amount"] == "12.50"
    assert exp["amount_display"] == "12,50 EUR"
    assert (exp["category"], exp["date"], exp["note"]) == ("food", f"{month}-03", "lunch")
    assert add("7", "fun", f"{month}-04")["note"] == ""


def test_display_format():
    cases = {"0.05": "0,05 EUR", "10": "10,00 EUR", "999.99": "999,99 EUR",
             "1234.50": "1 234,50 EUR", "1234567": "1 234 567,00 EUR"}
    month = fresh_month()
    for amount, shown in cases.items():
        assert add(amount, "other", f"{month}-01")["amount_display"] == shown
    assert summary(month)["total_display"] == "1 236 811,54 EUR"


def test_invalid_input_422():
    month = fresh_month()
    good = {"amount": "5.00", "category": "food", "date": f"{month}-01"}
    bad = [{"amount": "0"}, {"amount": "-5"}, {"amount": "1.234"}, {"amount": "abc"},
           {"amount": "1,50"}, {"category": "cars"}, {"date": f"{month}-32"},
           {"date": "2026-02-30"}, {"date": "03.12.2026"}]
    for change in bad:
        status, _ = call("POST", "/api/expenses", {**good, **change})
        assert status == 422, change
    assert summary(month)["total"] == "0.00"


def test_list_by_month_sorted():
    month = fresh_month()
    late = add("3", "home", f"{month}-20")
    early = add("4", "home", f"{month}-02")
    early2 = add("5", "fun", f"{month}-02")
    year, mon = month.split("-")
    other = f"{year}-{int(mon) % 12 + 1:02d}"
    add("6", "food", f"{other}-02")
    status, rows = call("GET", f"/api/expenses?month={month}")
    assert status == 200
    assert [r["id"] for r in rows] == [early["id"], early2["id"], late["id"]]


def test_summary():
    month = fresh_month()
    add("1234.50", "food", f"{month}-05")
    add("10", "transport", f"{month}-06")
    add("0.25", "food", f"{month}-07")
    s = summary(month)
    assert s["month"] == month
    assert s["total"] == "1244.75"
    assert s["total_display"] == "1 244,75 EUR"
    assert s["by_category"] == {"food": "1234.75", "transport": "10.00", "home": "0.00",
                                "fun": "0.00", "other": "0.00"}


def test_empty_month():
    s = summary(fresh_month())
    assert s["total"] == "0.00"
    assert s["total_display"] == "0,00 EUR"
    assert s["by_category"] == {c: "0.00" for c in CATEGORIES}


def test_bad_month_422():
    for month in ("2026-13", "2026-00", "2026-1", "december"):
        assert call("GET", f"/api/summary?month={month}")[0] == 422, month
        assert call("GET", f"/api/expenses?month={month}")[0] == 422, month
