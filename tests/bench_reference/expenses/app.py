"""Reference expenses app: a correct implementation of bench/apps/expenses/SPEC.md."""
import datetime
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, field_validator

DB = Path(__file__).parent / "expenses.db"
CATEGORIES = ["food", "transport", "home", "fun", "other"]
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


def sql(query, args=()):
    with closing(sqlite3.connect(DB)) as con, con:
        con.row_factory = sqlite3.Row
        cur = con.execute(query, args)
        return [dict(r) for r in cur.fetchall()], cur.lastrowid


sql("CREATE TABLE IF NOT EXISTS expenses (id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " cents INTEGER NOT NULL, category TEXT NOT NULL, date TEXT NOT NULL, note TEXT NOT NULL)")
app = FastAPI()


def plain(cents):
    return f"{cents // 100}.{cents % 100:02d}"


def display(cents):
    return f"{cents // 100:,}".replace(",", " ") + f",{cents % 100:02d} EUR"


class ExpenseIn(BaseModel):
    amount: str
    category: str
    date: str
    note: str = ""

    @field_validator("amount")
    @classmethod
    def check_amount(cls, v):
        m = re.fullmatch(r"(\d+)(?:\.(\d{1,2}))?", v)
        if not m or int(m[1]) * 100 + int((m[2] or "").ljust(2, "0")) == 0:
            raise ValueError("amount must be a positive number with up to 2 decimals")
        return v

    @field_validator("category")
    @classmethod
    def check_category(cls, v):
        if v not in CATEGORIES:
            raise ValueError("unknown category")
        return v

    @field_validator("date")
    @classmethod
    def check_date(cls, v):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError("date must be YYYY-MM-DD")
        datetime.date.fromisoformat(v)  # ValueError on impossible dates
        return v

    def cents(self):
        whole, _, frac = self.amount.partition(".")
        return int(whole) * 100 + int(frac.ljust(2, "0"))


def out(row):
    return {"id": row["id"], "amount": plain(row["cents"]), "amount_display": display(row["cents"]),
            "category": row["category"], "date": row["date"], "note": row["note"]}


def month_rows(month):
    if not MONTH.fullmatch(month):
        raise HTTPException(422, "month must be YYYY-MM")
    return sql("SELECT * FROM expenses WHERE substr(date, 1, 7) = ? ORDER BY date, id", (month,))[0]


@app.post("/api/expenses", status_code=201)
def create_expense(e: ExpenseIn):
    new_id = sql("INSERT INTO expenses (cents, category, date, note) VALUES (?, ?, ?, ?)",
                 (e.cents(), e.category, e.date, e.note))[1]
    return out(sql("SELECT * FROM expenses WHERE id = ?", (new_id,))[0][0])


@app.get("/api/expenses")
def list_expenses(month: str):
    return [out(r) for r in month_rows(month)]


@app.get("/api/summary")
def summary(month: str):
    by_cat = dict.fromkeys(CATEGORIES, 0)
    for r in month_rows(month):
        by_cat[r["category"]] += r["cents"]
    total = sum(by_cat.values())
    return {"month": month, "total": plain(total), "total_display": display(total),
            "by_category": {c: plain(v) for c, v in by_cat.items()}}


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Expenses</title><link rel="icon" href="data:,"></head>
<body>
<h1>Expenses</h1>
<input id="expense-amount" placeholder="Amount, e.g. 12.50">
<select id="expense-category">
  <option value="food">food</option><option value="transport">transport</option>
  <option value="home">home</option><option value="fun">fun</option><option value="other">other</option>
</select>
<input type="date" id="expense-date">
<input id="expense-note" placeholder="Note">
<button id="expense-add">Add</button>
<p>Month: <input type="month" id="month"> Total: <strong id="month-total"></strong></p>
<svg id="chart" width="320" height="140"></svg>
<ul id="rows"></ul>
<script>
const $ = (id) => document.getElementById(id);
const today = new Date().toISOString().slice(0, 10);
$('month').value = today.slice(0, 7);
$('expense-date').value = today;
async function load() {
  const m = $('month').value;
  if (!m) return;
  const [rows, sum] = await Promise.all([
    fetch('/api/expenses?month=' + m).then(r => r.json()),
    fetch('/api/summary?month=' + m).then(r => r.json())]);
  const list = $('rows');
  list.innerHTML = '';
  for (const e of rows) {
    const li = document.createElement('li');
    li.dataset.testid = 'expense-row';
    const a = document.createElement('strong');
    a.dataset.testid = 'expense-amount';
    a.textContent = e.amount_display;
    li.append(e.date + ' ' + e.category + ' ', a, ' ' + e.note);
    list.append(li);
  }
  $('month-total').textContent = sum.total_display;
  const vals = Object.entries(sum.by_category).map(([c, v]) => [c, Number(v)]);
  const max = Math.max(1, ...vals.map(([, v]) => v));
  const ns = 'http://www.w3.org/2000/svg';
  const svg = $('chart');
  svg.innerHTML = '';
  vals.forEach(([c, v], i) => {
    const h = Math.round(v / max * 100);
    const rect = document.createElementNS(ns, 'rect');
    Object.entries({x: 10 + i * 60, y: 110 - h, width: 40, height: h, fill: '#4a7'})
      .forEach(([k, val]) => rect.setAttribute(k, val));
    const label = document.createElementNS(ns, 'text');
    label.setAttribute('x', 10 + i * 60);
    label.setAttribute('y', 130);
    label.textContent = c;
    svg.append(rect, label);
  });
}
$('expense-add').onclick = async () => {
  const res = await fetch('/api/expenses', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({amount: $('expense-amount').value, category: $('expense-category').value,
                          date: $('expense-date').value, note: $('expense-note').value})});
  if (res.ok) { $('expense-amount').value = ''; $('expense-note').value = ''; load(); }
};
$('month').oninput = load;
$('month').onchange = load;
load();
</script>
</body></html>
"""


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE
