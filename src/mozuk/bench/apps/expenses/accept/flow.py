# SPDX-License-Identifier: AGPL-3.0-or-later
"""Browser flow for the expenses app (Playwright sync API). Raises AssertionError on failure."""
import random

from playwright.sync_api import Error, expect


def flow(page, base_url):
    try:
        _flow(page, base_url.rstrip("/"))
    except Error as e:  # timeouts and other Playwright errors count as a failed flow
        raise AssertionError(str(e)) from e


def _flow(page, base):
    year = random.randint(2100, 2999)  # empty far-future month, unaffected by other data
    page.goto(base + "/")
    rows = page.locator('[data-testid="expense-row"]')
    total = page.locator("#month-total")

    page.fill("#month", f"{year}-01")
    expect(rows).to_have_count(0)
    expect(total).to_have_text("0,00 EUR")

    def add(amount, category, day):
        page.fill("#expense-amount", amount)
        page.select_option("#expense-category", category)
        page.fill("#expense-date", f"{year}-01-{day}")
        page.click("#expense-add")

    add("1234.50", "food", "05")
    expect(rows).to_have_count(1)
    add("10", "transport", "06")
    expect(rows).to_have_count(2)
    expect(total).to_have_text("1 244,50 EUR")
    expect(rows.locator('[data-testid="expense-amount"]')).to_have_text(
        ["1 234,50 EUR", "10,00 EUR"])
    expect(page.locator("#chart")).to_be_visible()

    page.fill("#month", f"{year}-02")
    expect(rows).to_have_count(0)
    expect(total).to_have_text("0,00 EUR")
