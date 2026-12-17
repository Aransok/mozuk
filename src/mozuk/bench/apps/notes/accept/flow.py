# SPDX-License-Identifier: AGPL-3.0-or-later
"""Browser flow for the notes app (Playwright sync API). Raises AssertionError on failure."""
import uuid

from playwright.sync_api import Error, expect


def flow(page, base_url):
    try:
        _flow(page, base_url.rstrip("/"))
    except Error as e:  # timeouts and other Playwright errors count as a failed flow
        raise AssertionError(str(e)) from e


def _flow(page, base):
    tag = uuid.uuid4().hex[:8]
    page.on("dialog", lambda d: d.accept())
    page.goto(base + "/")
    items = page.locator('#note-list [data-testid="note-item"]')

    def add(title, body):
        page.fill("#note-title", title)
        page.fill("#note-body", body)
        page.click("#note-save")
        expect(items.filter(has_text=title)).to_have_count(1)

    milk, call = f"Buy milk {tag}", f"Call Ana {tag}"
    add(milk, "2 liters")
    add(call, "about the trip")

    page.fill("#search", tag)
    expect(items).to_have_count(2)
    page.fill("#search", f"MILK {tag}")
    expect(items).to_have_count(1)
    expect(items.first.locator('[data-testid="note-title"]')).to_have_text(milk)
    page.fill("#search", tag)
    expect(items).to_have_count(2)

    items.filter(has_text=call).locator('[data-testid="note-edit"]').click()
    expect(page.locator("#note-title")).to_have_value(call)
    expect(page.locator("#note-body")).to_have_value("about the trip")
    renamed = f"Call Ana today {tag}"
    page.fill("#note-title", renamed)
    page.click("#note-save")
    expect(items.filter(has_text=renamed)).to_have_count(1)
    expect(items).to_have_count(2)

    items.filter(has_text=milk).locator('[data-testid="note-delete"]').click()
    expect(items).to_have_count(1)
    expect(items.first.locator('[data-testid="note-title"]')).to_have_text(renamed)
