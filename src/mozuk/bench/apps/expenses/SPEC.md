# Expenses app

Build a small expense tracker: add expenses in EUR with a category, see one month at a time
with its total and a bar chart per category.

## Rules

- Python 3.11+. Put everything in this folder.
- `app.py` exposes an ASGI app named `app`. It runs with `uvicorn app:app --port <port>`
  started from this folder.
- `requirements.txt` lists every Python package the app needs (for example `fastapi` and
  `uvicorn`).
- Data lives in a SQLite file inside this folder. Create it on first start if it is missing.
- No external services, no CDN, no chart library from the network, no network access at run
  time. HTML, CSS and JS are served by the app itself (inline or from local files).
- The page must not cause any browser console error (this includes a missing favicon; for
  example add `<link rel="icon" href="data:,">`).

## Money

- Amounts are EUR with exactly 2 decimals. Do not use floating point for money; store cents.
- Display format: thousands grouped by a plain space (U+0020), comma before the 2 decimals,
  then a space and `EUR`. Examples: `0,05 EUR`, `10,00 EUR`, `1 234,50 EUR`,
  `1 234 567,00 EUR`.

## JSON API

Categories are exactly: `food`, `transport`, `home`, `fun`, `other`.

An expense is
`{"id": <int>, "amount": "1234.50", "amount_display": "1 234,50 EUR", "category": "food", "date": "2026-12-03", "note": "..."}`.
`amount` is a string with a dot and exactly 2 decimals.

| Method and path | Request body | Success | Errors |
|---|---|---|---|
| `GET /` | | 200, the HTML page | |
| `POST /api/expenses` | `{"amount": "12.5", "category": "food", "date": "2026-12-03", "note": "lunch"}` | 201, the new expense | 422 |
| `GET /api/expenses?month=YYYY-MM` | | 200, list of that month's expenses, by date then id, oldest first | 422 |
| `GET /api/summary?month=YYYY-MM` | | 200, see below | 422 |

Input rules for `POST /api/expenses` (anything else gives 422):

- `amount` is a JSON string: digits, optionally a dot and 1 or 2 digits (`"12"`, `"12.5"`,
  `"1234.50"`). It must be greater than zero.
- `category` is one of the 5 categories.
- `date` is a real calendar date as `YYYY-MM-DD`.
- `note` is optional and defaults to `""`.

`month` must be `YYYY-MM` with a month from 01 to 12, else 422.

Summary:

```
{"month": "2026-12", "total": "1244.50", "total_display": "1 244,50 EUR",
 "by_category": {"food": "1234.50", "transport": "10.00", "home": "0.00", "fun": "0.00", "other": "0.00"}}
```

`by_category` always has all 5 categories. A month with no expenses has total `"0.00"` and
`total_display` `"0,00 EUR"`.

## Page (GET /)

Use these exact element ids and `data-testid` values. The page updates without a full reload.

| Element | Hook |
|---|---|
| Amount input (text, same format as the API `amount`) | `<input id="expense-amount">` |
| Category select, option values are the 5 categories | `<select id="expense-category">` |
| Date input | `<input type="date" id="expense-date">` |
| Note input | `<input id="expense-note">` |
| Add button | `<button id="expense-add">` |
| Month picker | `<input type="month" id="month">` |
| One expense of the shown month | element with `data-testid="expense-row"` |
| Amount inside an expense row, in display format | element with `data-testid="expense-amount"` |
| Total of the shown month, display format only (for example `1 244,50 EUR`) | element with `id="month-total"` |
| Bar chart, one bar per category for the shown month | `<svg id="chart">` or `<canvas id="chart">` |

Behaviour:

1. On load the month picker shows the current month, and the rows, total and chart show it.
   Rows are in the same order as `GET /api/expenses`.
2. Changing the month picker (input or change event) shows that month's rows, total and chart.
3. Clicking Add creates the expense. If its date is in the shown month, its row appears and
   the total and chart update.
