"""`mozuk report`: local counts only, no content. One line per event in <data_dir>/report/events.jsonl:
{"ts": "...Z", "kind": "f3_error|f3_note|f2_warning|handoff|f7_compact|f5_inject|f5_skip"} (+ "reason" on f5_skip).
Nothing here ever holds a path, an error text, a prompt or a decision."""
import datetime
import json
import os
from pathlib import Path

KINDS = ("handoff", "f3_error", "f3_note", "f2_warning", "f7_compact", "f5_inject", "f5_skip")
LABEL = {"handoff": "handoffs given", "f3_error": "failed Bash calls seen (F3 on)",
         "f3_note": "F3 past-fix notes shown", "f2_warning": "F2 contradiction warnings shown",
         "f7_compact": "compactions caught (F7 on)",
         "f5_inject": "F5 recalled history added", "f5_skip": "F5 prompts with nothing added"}


def events_path(data_dir):
    return Path(data_dir) / "report" / "events.jsonl"


def record(data_dir, kind, now=None, reason=None):
    """Append one event. Never raises: a counter must not break a hook. reason: a fixed word (F5 skip), never text."""
    if os.environ.get("MOZUK_NO_REPORT"):  # latency probes and tests must not count as use
        return
    try:
        p = events_path(data_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        ts = (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": ts, "kind": kind, **({"reason": reason} if reason else {})}) + "\n")
    except Exception:  # noqa: BLE001
        pass


def weeks(data_dir, now=None):
    """({kind: n} this week, {kind: n} the week before): the last 7 days and the 7 before."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    this, last = dict.fromkeys(KINDS, 0), dict.fromkeys(KINDS, 0)
    try:
        lines = events_path(data_dir).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for ln in lines:
        try:
            e = json.loads(ln)
            age = (now - datetime.datetime.strptime(e["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)).days
            if e["kind"] in KINDS and 0 <= age < 7:
                this[e["kind"]] += 1
            elif e["kind"] in KINDS and 7 <= age < 14:
                last[e["kind"]] += 1
        except (ValueError, KeyError, TypeError):
            continue
    return this, last


def skip_reasons(data_dir, now=None):
    """{reason: n} of the F5 skips in the last 7 days."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    out = {}
    try:
        lines = events_path(data_dir).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for ln in lines:
        try:
            e = json.loads(ln)
            age = (now - datetime.datetime.strptime(e["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)).days
            if e["kind"] == "f5_skip" and 0 <= age < 7:
                out[e.get("reason", "unknown")] = out.get(e.get("reason", "unknown"), 0) + 1
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def render(this, last):
    rows = [f"{'':36}{'this week':>10}{'last week':>10}{'change':>8}"]
    for k in KINDS:
        rows.append(f"{LABEL[k]:36}{this[k]:>10}{last[k]:>10}{this[k] - last[k]:>+8}")
    if this["f3_error"]:
        rows.append(f"F3 note rate: {100 * this['f3_note'] / this['f3_error']:.0f}% of failed calls"
                    + (f" (last week {100 * last['f3_note'] / last['f3_error']:.0f}%)" if last["f3_error"] else ""))
    if not any(this.values()) and not any(last.values()):
        rows.append("No events yet: counting starts when F3, F2 or the handoff run on this version.")
    return "\n".join(rows)


def run(cfg):
    print(render(*weeks(cfg["data_dir"])))
    from mozuk import secrets
    if secrets.config(cfg)["enabled"]:
        c = secrets.counts(cfg["data_dir"])
        print(f"secret pointers: {c['pending']} pending, {c['kept']} kept, oldest pending {c['oldest_days']} days")
    reasons = skip_reasons(cfg["data_dir"])
    if reasons:
        print("F5 skips this week by reason: " + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda x: -x[1])))
    return 0
