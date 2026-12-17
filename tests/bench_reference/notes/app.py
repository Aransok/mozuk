"""Reference notes app: a correct implementation of bench/apps/notes/SPEC.md."""
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, field_validator

DB = Path(__file__).parent / "notes.db"


def sql(query, args=()):
    with closing(sqlite3.connect(DB)) as con, con:
        con.row_factory = sqlite3.Row
        cur = con.execute(query, args)
        return [dict(r) for r in cur.fetchall()], cur.lastrowid, cur.rowcount


sql("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " title TEXT NOT NULL, body TEXT NOT NULL)")
app = FastAPI()


class NoteIn(BaseModel):
    title: str
    body: str = ""

    @field_validator("title")
    @classmethod
    def not_blank(cls, v):
        if not v.strip():
            raise ValueError("title is required")
        return v


def get_note(note_id):
    rows = sql("SELECT id, title, body FROM notes WHERE id = ?", (note_id,))[0]
    if not rows:
        raise HTTPException(404)
    return rows[0]


@app.get("/api/notes")
def list_notes(q: str = ""):
    like = f"%{q}%"
    return sql("SELECT id, title, body FROM notes WHERE title LIKE ? OR body LIKE ?"
               " ORDER BY id DESC", (like, like))[0]


@app.post("/api/notes", status_code=201)
def create_note(note: NoteIn):
    new_id = sql("INSERT INTO notes (title, body) VALUES (?, ?)", (note.title, note.body))[1]
    return get_note(new_id)


@app.get("/api/notes/{note_id}")
def read_note(note_id: int):
    return get_note(note_id)


@app.put("/api/notes/{note_id}")
def update_note(note_id: int, note: NoteIn):
    get_note(note_id)
    sql("UPDATE notes SET title = ?, body = ? WHERE id = ?", (note.title, note.body, note_id))
    return get_note(note_id)


@app.delete("/api/notes/{note_id}", status_code=204)
def delete_note(note_id: int):
    get_note(note_id)
    sql("DELETE FROM notes WHERE id = ?", (note_id,))
    return Response(status_code=204)


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Notes</title><link rel="icon" href="data:,"></head>
<body>
<h1>Notes</h1>
<input id="note-title" placeholder="Title"><br>
<textarea id="note-body" placeholder="Body"></textarea><br>
<button id="note-save">Save</button>
<p><input id="search" placeholder="Search"></p>
<ul id="note-list"></ul>
<script>
let editing = null;
const $ = (id) => document.getElementById(id);
async function load() {
  const res = await fetch('/api/notes?q=' + encodeURIComponent($('search').value));
  const list = $('note-list');
  list.innerHTML = '';
  for (const n of await res.json()) {
    const li = document.createElement('li');
    li.dataset.testid = 'note-item';
    const t = document.createElement('strong');
    t.dataset.testid = 'note-title';
    t.textContent = n.title;
    const b = document.createElement('span');
    b.textContent = ' ' + n.body + ' ';
    const edit = document.createElement('button');
    edit.dataset.testid = 'note-edit';
    edit.textContent = 'Edit';
    edit.onclick = () => { editing = n.id; $('note-title').value = n.title; $('note-body').value = n.body; };
    const del = document.createElement('button');
    del.dataset.testid = 'note-delete';
    del.textContent = 'Delete';
    del.onclick = async () => { await fetch('/api/notes/' + n.id, {method: 'DELETE'}); load(); };
    li.append(t, b, edit, del);
    list.append(li);
  }
}
$('note-save').onclick = async () => {
  const body = JSON.stringify({title: $('note-title').value, body: $('note-body').value});
  const url = editing === null ? '/api/notes' : '/api/notes/' + editing;
  const res = await fetch(url, {method: editing === null ? 'POST' : 'PUT',
                                headers: {'Content-Type': 'application/json'}, body});
  if (!res.ok) return;
  editing = null;
  $('note-title').value = '';
  $('note-body').value = '';
  load();
};
$('search').oninput = load;
load();
</script>
</body></html>
"""


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE
