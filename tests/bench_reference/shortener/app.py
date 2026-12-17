"""Reference shortener app: a correct implementation of bench/apps/shortener/SPEC.md."""
import html
import re
import secrets
import sqlite3
import string
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, field_validator

DB = Path(__file__).parent / "links.db"
ALNUM = string.ascii_letters + string.digits


def sql(query, args=()):
    with closing(sqlite3.connect(DB)) as con, con:
        con.row_factory = sqlite3.Row
        cur = con.execute(query, args)
        return [dict(r) for r in cur.fetchall()]


sql("CREATE TABLE IF NOT EXISTS links (id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " code TEXT UNIQUE NOT NULL, url TEXT NOT NULL, clicks INTEGER NOT NULL DEFAULT 0)")
app = FastAPI()


class LinkIn(BaseModel):
    url: str
    code: str | None = None

    @field_validator("url")
    @classmethod
    def check_url(cls, v):
        if not v.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        return v

    @field_validator("code")
    @classmethod
    def check_code(cls, v):
        if v is not None and not re.fullmatch(r"[A-Za-z0-9_-]{3,32}", v):
            raise ValueError("code must be 3 to 32 of A-Z a-z 0-9 _ -")
        return v


def get_link(code):
    rows = sql("SELECT code, url, clicks FROM links WHERE code = ?", (code,))
    if not rows:
        raise HTTPException(404)
    return rows[0]


@app.post("/api/links", status_code=201)
def create_link(link: LinkIn):
    code = link.code or new_code()
    try:
        sql("INSERT INTO links (code, url) VALUES (?, ?)", (code, link.url))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "code already exists")
    return get_link(code)


def new_code():
    while True:
        code = "".join(secrets.choice(ALNUM) for _ in range(7))
        if not sql("SELECT 1 FROM links WHERE code = ?", (code,)):
            return code


@app.get("/api/links")
def list_links():
    return sql("SELECT code, url, clicks FROM links ORDER BY id DESC")


@app.get("/api/links/{code}")
def read_link(code: str):
    return get_link(code)


@app.get("/r/{code}")
def follow(code: str):
    link = get_link(code)
    sql("UPDATE links SET clicks = clicks + 1 WHERE code = ?", (code,))
    return RedirectResponse(link["url"], status_code=302)


HEAD = '<!doctype html><html><head><meta charset="utf-8"><title>{}</title><link rel="icon" href="data:,"></head>'

PAGE = HEAD.format("Shortener") + """<body>
<h1>Shortener</h1>
<input id="link-url" placeholder="https://..."> <input id="link-code" placeholder="custom code (optional)">
<button id="link-create">Create</button>
<p><a id="short-link"></a></p>
<p><a href="/stats">Stats</a></p>
<script>
document.getElementById('link-create').onclick = async () => {
  const code = document.getElementById('link-code').value;
  const body = {url: document.getElementById('link-url').value};
  if (code) body.code = code;
  const res = await fetch('/api/links', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                         body: JSON.stringify(body)});
  if (!res.ok) return;
  const link = await res.json();
  const a = document.getElementById('short-link');
  a.href = a.textContent = location.origin + '/r/' + link.code;
};
</script>
</body></html>
"""


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE


@app.get("/stats", response_class=HTMLResponse)
def stats():
    rows = "".join(
        f'<tr data-testid="stats-row"><td data-testid="stats-code">{html.escape(r["code"])}</td>'
        f'<td>{html.escape(r["url"])}</td><td data-testid="stats-clicks">{r["clicks"]}</td></tr>'
        for r in list_links())
    return (HEAD.format("Stats") + "<body><h1>Stats</h1><table><tr><th>Code</th><th>URL</th>"
            f"<th>Clicks</th></tr>{rows}</table></body></html>")
