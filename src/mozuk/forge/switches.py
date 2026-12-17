# SPDX-License-Identifier: AGPL-3.0-or-later
"""Main-thread model switches: is automatic model routing worth it?

Reads usage rows (one per API message; synthetic messages are never stored) and the /model commands. A switch is a
model change between consecutive main-thread messages of a session: manual when a /model command lies between the
two, else automatic. Transcripts do not say who switched, so the router is inferred. EUR figures are an estimate.
"""
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from mozuk.forge import usage as U
from mozuk.forge.parse import brain_path

DEFAULT_ROUTERS = ["mission-control@claude-playbook"]  # config key `model_routers`


def settings(cfg=None):
    """-> (names of the enabled known routers, price table id of the default model or None), from settings.json now.
    shortcut: today's settings are applied to all history; store them per scan if the default or router changes often."""
    cfg = cfg or {}
    try:
        data = json.loads((Path(cfg.get("claude_home") or Path.home() / ".claude").expanduser()
                           / "settings.json").read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    enabled = data.get("enabledPlugins") or {}
    routers = [r.split("@")[0] for r in cfg.get("model_routers", DEFAULT_ROUTERS) if enabled.get(r) is True]
    name = str(data.get("model") or "").removesuffix("[1m]")
    # an alias such as "opus" means the first (newest) price table id of that family
    default = U.model_key(name) or next((i for i in U.PRICES if name and i.startswith(f"claude-{name}-")), None)
    return routers, default


def mark(rows, cmds):
    """-> the main-thread rows, each with `switch`: None, "manual" or "automatic"."""
    manual = {}
    for sid, ts in cmds:
        manual.setdefault(sid, []).append(ts)
    out, prev = [], {}
    for r in sorted((r for r in rows if not r["sub"] and r["ts"]), key=lambda r: r["ts"]):
        sid, model = r["session_id"], U.model_key(r["model"]) or r["model"]
        kind = None
        if sid in prev and prev[sid][0] != model:
            kind = "manual" if any(prev[sid][1] < t <= r["ts"] for t in manual.get(sid, ())) else "automatic"
        prev[sid] = (model, r["ts"])
        out.append({**r, "switch": kind})
    return out


def totals(marked, default):
    """Numbers of some marked rows. Costs cover only the messages with a known price."""
    t = {"turns": len(marked), "sessions": len({r["session_id"] for r in marked if r["switch"]}),
         "automatic": 0, "manual": 0, "models": {}, "actual": 0.0, "default": 0.0 if default else None,
         "rebuild": 0.0, "unpriced": 0}
    for r in marked:
        model = U.model_key(r["model"]) or "unknown"
        t["models"][model] = t["models"].get(model, 0) + 1
        if r["switch"]:
            t[r["switch"]] += 1
            t["rebuild"] += U.write_usd(r) or 0.0
        usd = U.cost_usd(r)
        if usd is None:
            t["unpriced"] += 1
            continue
        t["actual"] += usd
        if default:
            t["default"] += U.cost_usd({**r, "model": default})
    return t


def _money(t, cfg):
    rate = float((cfg or {}).get("usd_per_eur", U.USD_PER_EUR))
    f = lambda v: "-" if v is None else f"EUR {v / rate:.2f}"  # noqa: E731
    net = None if t["default"] is None else t["default"] - t["actual"]
    return (f"main-thread cost actual {f(t['actual'])}, all on default {f(t['default'])}, net saving {f(net)}, "
            f"cache rebuild after switches {f(t['rebuild'])} ({U.ESTIMATE})")


def _cause(routers):
    if routers:
        return ("cause of automatic switches: inferred from which router plugin is enabled now, not logged: "
                + ", ".join(routers))
    return "cause of automatic switches: unknown, no known router plugin is enabled now (inferred, not logged)"


def section(month, rows, cmds, routers, default, cfg=None):
    """Report lines of one month, per ISO week. [] when the month has no main-thread message."""
    cur = [r for r in mark(rows, cmds) if r["day"].startswith(month)]
    if not cur:
        return []
    L = [_cause(routers),
         f"default model: {default or 'unknown'} (from settings now, applied to every week at the same token counts)",
         "net saving is default cost minus actual cost and is optimistic: the default case keeps the cache writes "
         "that only the switches caused"]
    weeks = {}
    for r in cur:
        weeks.setdefault(U._week(r["day"]), []).append(r)
    for wk, rs in sorted(weeks.items()):
        t = totals(rs, default)
        share = ", ".join(f"{m} {round(n / t['turns'], 3)}" for m, n in sorted(t["models"].items()))
        L += [f"switches {wk}: sessions with switches {t['sessions']}, automatic {t['automatic']}, "
              f"manual {t['manual']}",
              f"switches {wk} share of main-thread turns (one API message each): {share}",
              f"switches {wk} {_money(t, cfg)}, messages without a price left out {t['unpriced']}"]
    return L


def load_inputs(data_dir):
    """-> (usage rows, /model commands) from the brain."""
    rows = U.load_data(data_dir)[0]
    if not rows:
        return [], []
    conn = sqlite3.connect(brain_path(data_dir), timeout=30)
    try:
        return rows, U.load_model_cmds(conn)
    finally:
        conn.close()


def status_line(data_dir, cfg=None, today=None):
    """The one `forge status` line: the last 30 local days, today included."""
    rows, cmds = load_inputs(data_dir)
    routers, default = settings(cfg)
    since = ((today or date.today()) - timedelta(days=29)).isoformat()
    t = totals([r for r in mark(rows, cmds) if r["day"] >= since], default)
    return (f"model switches last 30 days: sessions {t['sessions']}, automatic {t['automatic']}, "
            f"manual {t['manual']}, {_money(t, cfg)}; router inferred, not logged: {', '.join(routers) or 'none'}")
