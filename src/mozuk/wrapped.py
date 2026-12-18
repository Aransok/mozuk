# SPDX-License-Identifier: AGPL-3.0-or-later
"""WRAP: Mozuk Wrapped, your month or year with Claude Code (spec: specs/wrapped.md). Off by default:
`[wrapped] enabled = true`.

Counts only, from the local index: sessions, active days, longest streak, messages, top projects, decisions made
and reversed, errors fixed, busiest hour. The user approves each line (W2); project names stay hidden unless the
user says yes to each one. Output: an SVG card (1200x630, social size) and an HTML page in data_dir/wrapped/.
No chat text, nothing uploaded, no new dependency (open the HTML and screenshot it for a PNG).
"""
import datetime
import html
import re
import sqlite3
from collections import Counter
from pathlib import Path

W, H = 1200, 630
_PERSONAL = re.compile(r"[/\\@]|\b[A-Za-z]:|\b(users|home)\b", re.I)


def config(cfg):
    w = cfg.get("wrapped", {})
    return {"enabled": bool(w.get("enabled", False)), "brand": bool(w.get("brand", True))}


def period(month=None, year=None, today=None):
    """(label, start ISO, end ISO). Default: the current year."""
    today = today or datetime.date.today()
    if month:
        y, m = (int(x) for x in month.split("-"))
        start = datetime.date(y, m, 1)
        end = datetime.date(y + (m == 12), m % 12 + 1, 1)
        return start.strftime("%B %Y"), start.isoformat(), end.isoformat()
    y = int(year or today.year)
    return str(y), f"{y}-01-01", f"{y + 1}-01-01"


def _streak(days):
    best = run = 0
    prev = None
    for d in sorted(days):
        run = run + 1 if prev and (d - prev).days == 1 else 1
        best, prev = max(best, run), d
    return best


def stats(cfg, start, end, tz_hours=None):
    """Numbers only. tz_hours: the local UTC offset for the busiest hour (default: this machine's)."""
    from mozuk import history_index as hi
    out = {"sessions": 0, "active_days": 0, "streak": 0, "messages": 0, "projects": [], "decisions": 0,
           "reversed": 0, "errors_fixed": 0, "busiest_hour": None}
    if not hi.index_file(cfg["data_dir"]).is_file():
        return out
    if tz_hours is None:
        tz_hours = datetime.datetime.now().astimezone().utcoffset().total_seconds() / 3600
    conn = hi.open_db(cfg["data_dir"])
    try:
        rows = conn.execute("SELECT doc_id, project, ts FROM chunk WHERE source='code' AND role='user' "
                            "AND ts >= ? AND ts < ?", (start, end)).fetchall()
        try:
            out["decisions"] = conn.execute("SELECT COUNT(*) FROM decision WHERE IFNULL(real,'') != 'n' "
                                            "AND ts >= ? AND ts < ?", (start, end)).fetchone()[0]
            out["reversed"] = conn.execute("SELECT COUNT(*) FROM decision WHERE superseded_by IS NOT NULL "
                                           "AND valid_to >= ? AND valid_to < ?", (start, end)).fetchone()[0]
        except sqlite3.Error:
            pass
    finally:
        conn.close()
    days, hours, per_project = set(), Counter(), Counter()
    sessions = {}
    for r in rows:
        t = datetime.datetime.fromisoformat(r["ts"].replace("Z", "+00:00")) + datetime.timedelta(hours=tz_hours)
        days.add(t.date())
        hours[t.hour] += 1
        sessions.setdefault(r["doc_id"], r["project"] or "")
    for p in sessions.values():
        if p:
            per_project[p] += 1
    out.update(sessions=len(sessions), active_days=len(days), streak=_streak(days), messages=len(rows),
               projects=per_project.most_common(3), busiest_hour=hours.most_common(1)[0][0] if hours else None)
    db = Path(cfg["data_dir"]) / "errfix" / "errfix.sqlite"
    if db.is_file():
        c = sqlite3.connect(db)
        try:
            out["errors_fixed"] = c.execute("SELECT COUNT(*) FROM errfix WHERE fix IS NOT NULL AND fix != '' "
                                            "AND ts >= ? AND ts < ?", (start, end)).fetchone()[0]
        except sqlite3.Error:
            pass
        finally:
            c.close()
    return out


def project_name(path):
    return Path(str(path).replace("\\", "/")).name or "project"


def safe(text):
    """True when a card line has no path, email, drive letter or user folder, and scrubs to itself (W3)."""
    from mozuk.scrub import scrub_text
    return not _PERSONAL.search(text) and scrub_text(text)[0] == text


def candidate_lines(s):
    """[(key, text)] the card can show, before the user's choices. Project names come later, one by one."""
    out = [("sessions", f"{s['sessions']:,} sessions"), ("active_days", f"{s['active_days']} active days"),
           ("streak", f"longest streak: {s['streak']} days"), ("messages", f"{s['messages']:,} messages sent")]
    if s["decisions"]:
        out.append(("decisions", f"{s['decisions']} decision{'s' if s['decisions'] != 1 else ''} made"))
    if s["reversed"]:
        out.append(("reversed", f"{s['reversed']} decision{'s' if s['reversed'] != 1 else ''} reversed"))
    if s["errors_fixed"]:
        out.append(("errors", f"{s['errors_fixed']} error{'s' if s['errors_fixed'] != 1 else ''} fixed and remembered"))
    if s["busiest_hour"] is not None:
        out.append(("hour", f"busiest hour: {s['busiest_hour']:02d}:00"))
    if s["projects"]:
        out.append(("projects", f"{len(s['projects'])} top projects"))
    return out


def choose(s, ask=input, out=print, take_all=False):
    """The approved lines and project labels. Names are hidden ("Project A") unless the user says yes to each."""
    lines = []
    for key, text in candidate_lines(s):
        if take_all or ask(f"show '{text}'? [Y/n] ").strip().lower() not in ("n", "no"):
            lines.append((key, text))
    projects = []
    if any(k == "projects" for k, _ in lines):
        for i, (p, n) in enumerate(s["projects"]):
            name = project_name(p)
            label = f"Project {chr(65 + i)}"
            if not take_all and safe(name) and ask(f"show the name '{name}' instead of '{label}'? [y/N] "
                                                     ).strip().lower() in ("y", "yes"):
                label = name
            projects.append((label, n))
    lines = [(k, t) for k, t in lines if safe(t)]
    return lines, projects


def svg(label, lines, projects, brand=True):
    esc = html.escape
    big = [t for k, t in lines if k in ("sessions", "streak")]
    rest = [t for k, t in lines if k not in ("sessions", "streak", "projects")]
    y = 250
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
             '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0f172a"/>'
             '<stop offset="1" stop-color="#312e81"/></linearGradient></defs>',
             f'<rect width="{W}" height="{H}" fill="url(#g)"/>',
             '<g font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif" fill="#e2e8f0">',
             f'<text x="64" y="110" font-size="30" fill="#a5b4fc" font-weight="600">My {esc(label)} with Claude Code</text>']
    for i, t in enumerate(big[:2]):
        parts.append(f'<text x="64" y="{190 + i * 70}" font-size="56" font-weight="800" fill="#ffffff">{esc(t)}</text>')
        y = 190 + i * 70 + 60
    for t in rest[:6]:
        parts.append(f'<text x="64" y="{y}" font-size="28">{esc(t)}</text>')
        y += 44
    if projects:
        parts.append('<text x="760" y="190" font-size="26" fill="#a5b4fc" font-weight="600">Top projects</text>')
        for i, (p, n) in enumerate(projects[:3]):
            parts.append(f'<text x="760" y="{240 + i * 48}" font-size="28">{i + 1}. {esc(p)} '
                         f'<tspan fill="#94a3b8">({n} sessions)</tspan></text>')
    if brand:
        parts.append(f'<text x="{W - 64}" y="{H - 40}" font-size="20" fill="#94a3b8" text-anchor="end">'
                     'remembered by Mozuk</text>')
    parts.append("</g></svg>")
    return "\n".join(parts)


def write(cfg, label, card):
    d = Path(cfg["data_dir"]) / "wrapped"
    d.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    p_svg, p_html = d / f"wrapped-{slug}.svg", d / f"wrapped-{slug}.html"
    p_svg.write_text(card, encoding="utf-8")
    p_html.write_text(f"<!doctype html><meta charset=utf-8><title>Mozuk Wrapped {html.escape(label)}</title>"
                      f"<body style='margin:0;background:#0b1020;display:grid;place-items:center;min-height:100vh'>"
                      f"{card}</body>", encoding="utf-8")
    return p_svg, p_html


def run(cfg, month=None, year=None, take_all=False, ask=input, out=print):
    if not config(cfg)["enabled"]:
        out("Mozuk Wrapped is off: set enabled = true under [wrapped] in the Mozuk config")
        return 2
    label, start, end = period(month, year)
    s = stats(cfg, start, end)
    if not s["sessions"]:
        out(f"no Claude Code sessions in {label} in the index")
        return 0
    lines, projects = choose(s, ask, out, take_all)
    if not lines:
        out("nothing chosen, no card written")
        return 0
    p_svg, p_html = write(cfg, label, svg(label, lines, projects, config(cfg)["brand"]))
    out(f"card: {p_svg}\npage: {p_html} (open it and screenshot for a PNG)")
    return 0
