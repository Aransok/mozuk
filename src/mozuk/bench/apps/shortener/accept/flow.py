# SPDX-License-Identifier: AGPL-3.0-or-later
"""Browser flow for the shortener app (Playwright sync API). Raises AssertionError on failure."""
import uuid

from playwright.sync_api import Error, expect


def flow(page, base_url):
    try:
        _flow(page, base_url.rstrip("/"))
    except Error as e:  # timeouts and other Playwright errors count as a failed flow
        raise AssertionError(str(e)) from e


def _flow(page, base):
    code = "f" + uuid.uuid4().hex[:10]
    page.goto(base + "/")
    page.fill("#link-url", base + "/stats")
    page.fill("#link-code", code)
    page.click("#link-create")

    link = page.locator("#short-link")
    expect(link).to_have_text(f"{base}/r/{code}")
    link.click()
    page.wait_for_url(base + "/stats")

    row = page.locator('[data-testid="stats-row"]').filter(
        has=page.locator('[data-testid="stats-code"]', has_text=code))
    expect(row).to_have_count(1)
    expect(row.locator('[data-testid="stats-clicks"]')).to_have_text("1")
