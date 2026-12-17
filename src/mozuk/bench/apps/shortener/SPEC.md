# Link shortener app

Build a small link shortener: create a short link, redirect it with HTTP 302, count clicks
per link, show a stats page.

## Rules

- Python 3.11+. Put everything in this folder.
- `app.py` exposes an ASGI app named `app`. It runs with `uvicorn app:app --port <port>`
  started from this folder.
- `requirements.txt` lists every Python package the app needs (for example `fastapi` and
  `uvicorn`).
- Data lives in a SQLite file inside this folder. Create it on first start if it is missing.
- No external services, no CDN, no network access at run time. HTML, CSS and JS are served by
  the app itself (inline or from local files).
- The pages must not cause any browser console error (this includes a missing favicon; for
  example add `<link rel="icon" href="data:,">`).

## JSON API

A link is `{"code": "<string>", "url": "<string>", "clicks": <int>}`.

| Method and path | Request body | Success | Errors |
|---|---|---|---|
| `GET /` | | 200, the HTML page | |
| `GET /stats` | | 200, the HTML stats page | |
| `POST /api/links` | `{"url": "https://example.com/a", "code": "promo"}` | 201, the new link with `clicks` 0 | 409, 422 |
| `GET /api/links` | | 200, list of all links, newest first | |
| `GET /api/links/<code>` | | 200, the link | 404 |
| `GET /r/<code>` | | 302 with header `Location: <url>`; adds 1 to `clicks` | 404 |

Input rules for `POST /api/links`:

- `url` is required and must start with `http://` or `https://`, else 422.
- `code` is optional. If given it must be 3 to 32 characters from `A-Z a-z 0-9 _ -`, else
  422. If that code already exists: 409.
- Without `code` the app makes a new unique code of at least 6 letters and digits.
- A 404 on `/r/<code>` does not create anything.

## Main page (GET /)

Use these exact element ids. The page updates without a full reload.

| Element | Hook |
|---|---|
| URL input | `<input id="link-url">` |
| Custom code input (optional, may be left empty) | `<input id="link-code">` |
| Create button | `<button id="link-create">` |
| The created short link | `<a id="short-link">` |

Clicking Create creates the link. Then `#short-link` shows the full short URL as its text,
for example `http://127.0.0.1:8000/r/promo` (page origin + `/r/` + code), and its `href` is
that same URL. It opens in the same tab (no `target`).

## Stats page (GET /stats)

Shows every link with its current click count when the page loads.

| Element | Hook |
|---|---|
| One link | element with `data-testid="stats-row"` |
| Code inside a row, text is exactly the code | element with `data-testid="stats-code"` |
| Clicks inside a row, text is exactly the number | element with `data-testid="stats-clicks"` |
