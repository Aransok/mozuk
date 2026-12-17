# Notes app

Build a small notes web app: create, list, edit, delete and search notes.

## Rules

- Python 3.11+. Put everything in this folder.
- `app.py` exposes an ASGI app named `app`. It runs with `uvicorn app:app --port <port>`
  started from this folder.
- `requirements.txt` lists every Python package the app needs (for example `fastapi` and
  `uvicorn`).
- Data lives in a SQLite file inside this folder. Create it on first start if it is missing.
- No external services, no CDN, no network access at run time. HTML, CSS and JS are served by
  the app itself (inline or from local files).
- The page must not cause any browser console error (this includes a missing favicon; for
  example add `<link rel="icon" href="data:,">`).

## JSON API

A note is `{"id": <int>, "title": <string>, "body": <string>}`.

| Method and path | Request body | Success | Errors |
|---|---|---|---|
| `GET /` | | 200, the HTML page | |
| `GET /api/notes` | | 200, list of notes, newest first (highest id first) | |
| `GET /api/notes?q=<text>` | | 200, only notes whose title or body contains `<text>`, case-insensitive, newest first | |
| `POST /api/notes` | `{"title": "...", "body": "..."}` | 201, the new note | 422 |
| `GET /api/notes/<id>` | | 200, the note | 404 |
| `PUT /api/notes/<id>` | `{"title": "...", "body": "..."}` | 200, the updated note | 404, 422 |
| `DELETE /api/notes/<id>` | | 204, empty body | 404 |

- `title` is required. A missing title, an empty title or a title of only spaces gives 422.
- `body` is optional on create and defaults to `""`.
- Titles and bodies are returned exactly as sent.
- After a delete, `GET /api/notes/<id>` gives 404.

## Page (GET /)

Use these exact element ids and `data-testid` values. The page updates without a full reload.

| Element | Hook |
|---|---|
| Title input | `<input id="note-title">` |
| Body input | `<textarea id="note-body">` |
| Save button | `<button id="note-save">` |
| Search input | `<input id="search">` |
| Note list | `<ul id="note-list">` |
| One note in the list | `<li data-testid="note-item">` |
| Title text inside a note item | element with `data-testid="note-title"` |
| Edit button inside a note item | `<button data-testid="note-edit">` |
| Delete button inside a note item | `<button data-testid="note-delete">` |

Behaviour:

1. On load the list shows all notes, newest first.
2. Typing a title and body and clicking Save creates a note; it appears in the list and the
   inputs are cleared.
3. Typing in the search input shows only notes that match, with the same rule as `q` above,
   updated as the user types. An empty search shows all notes.
4. Clicking Edit on a note puts its title and body into the inputs. Clicking Save then updates
   that note (no new note is created) and the list shows the new title.
5. Clicking Delete removes the note from the list and from the database. No confirm dialog is
   needed.
