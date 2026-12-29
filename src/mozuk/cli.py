# SPDX-License-Identifier: AGPL-3.0-or-later
import sys

if sys.argv[1:3] == ["hook", "stop"]:  # the Stop hook must return in well under 200 ms: skip every import below
    from .live import stop
    raise SystemExit(stop())
if sys.argv[1:3] == ["hook", "error"]:  # F3: same fast path, runs after every failed Bash call
    from .errfix import hook_main
    raise SystemExit(hook_main())
if sys.argv[1:3] == ["hook", "pre-compact"]:  # F7: before a compact, same fast path
    from .compact import pre_compact
    raise SystemExit(pre_compact())
if sys.argv[1:3] == ["hook", "prompt"]:  # F5: runs before every prompt; history_index is imported only for a search
    import os
    from .recall import hook_main
    code = hook_main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # a search still running past the deadline is a daemon thread: never wait for it or for teardown

import argparse  # noqa: E402
import datetime  # noqa: E402
import json  # noqa: E402
from pathlib import Path  # noqa: E402

from mozuk.bench.runner import add_bench_parser, run_from_args

from . import __version__
from .archive import archive_tree
from .backup import run_backup, run_restore
from .claude_ai import run_import
from .config import load_config
from .definitions import link_session, snapshot_definitions
from .delegation import link_delegations
from .doctor import main as run_doctor
from .forge import approve as forge_approve
from .forge import delegreport
from .forge.draft import TYPES, propose_agent, run_classify, run_draft, verdict, verdict_add
from .forge.embed import EmbedError
from .forge import feedback
from .forge import frcheck
from .forge.monthly import run_task
from .forge.judgecheck import run_frustration_check, run_judge_check
from .forge.label import judge_state, labels_path, run_auto, run_label
from .forge.lifecycle import skill_report, skill_status
from .forge.mine import run_mine, top_patterns
from .forge.parse import parse_with_config
from .forge.vaultprop import VaultError, run_vault
from .forge.plugin_usage import plugin_report, report_lines
from .forge.report import (ReportBlocked, build_report, check_month, previous_month,
                           push_report, remote_ok, write_report)
from .forge import ruleeffect
from .forge.router import build_index
from .forge.score import score_delegations, score_sessions
from .forge.tags import run_tags_cli
from .forge.tune import run_tune
from .forge import switches, usage
from .hook import lock_path, release_lock, session_start
from .index_db import open_index

COMMANDS = ["stats"]


def _sessions(data_dir):
    conn = open_index(data_dir)
    try:
        return {r[0]: r[1] for r in conn.execute("SELECT DISTINCT session_id, project FROM file")}
    except Exception:  # no index yet
        return {}
    finally:
        conn.close()


def _cwd(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.loads(f.readline()).get("cwd")
    except (OSError, ValueError, AttributeError):
        return None


def _since_filter(since):
    """Keep a source file only if it was modified on or after the given YYYY-MM-DD (local time)."""
    cutoff = datetime.datetime.strptime(since, "%Y-%m-%d").timestamp()
    return lambda path: path.stat().st_mtime >= cutoff


def run_rescrub(cfg, apply=False, only_unsafe=False):
    """Counts only: never prints a value or a file's content."""
    from . import rescrub
    try:
        rep = rescrub.run(cfg["data_dir"], apply=apply, level=cfg["zstd_level"], only_unsafe=only_unsafe)
    except RuntimeError as e:
        print(f"mozuk archive --rescrub: {e}", file=sys.stderr)
        return 1
    print(f"mozuk archive --rescrub ({'applied' if apply else 'dry run, nothing written'}): {rep['files']} archive files")
    print(f"  raw binary or raw non-UTF-8 to replace with name, size and hash: {rep['binary']}")
    print(f"  text or session files with something new to scrub: {rep['text']} ({rep['non_utf8']} of them not UTF-8)")
    print(f"  stored bytes of the files that change: {rep['bytes_old']:,} now, {rep['bytes_new']:,} after")
    if only_unsafe:
        print(f"  skipped, not binary and already UTF-8: {rep['skipped']}")
    print(f"  secrets found in text, by rule: {rep['secrets'] or 'none'}")
    print(f"  secret patterns inside the raw binary files: {rep['secrets_in_binary'] or 'none'}")
    if rep["unreadable"]:
        print(f"  unreadable, left alone: {rep['unreadable']}")
    if not apply:
        print("  run with --rescrub --apply to write. Restic snapshots made before that still hold the old content.")
        return 0
    try:
        dropped = rescrub.clean_derived(cfg)
    except Exception as e:  # noqa: BLE001 - the archive is already rewritten; say what is left
        print(f"  search index and summaries NOT cleared ({type(e).__name__}: {e}). Close Claude Code and run "
              "`mozuk archive --rescrub --apply` again.", file=sys.stderr)
        return 1
    if dropped is not None:
        print(f"  search index and parsed sessions rebuilt; summaries removed, made again later: {dropped}")
    return 0


def run_archive(since=None):
    cfg = load_config()
    data_dir = cfg["data_dir"]
    from . import markers
    try:  # the first archive ever (README order: archive before install): keyed markers from the first line
        markers.ensure_fresh_key(data_dir)
    except OSError:
        pass  # no key: markers carry 00000000, never a plain hash; doctor says so
    try:
        before = _sessions(data_dir)
        fresh = not before and not (data_dir / "archive" / "scrub-rules.json").exists()
        rep = archive_tree(cfg["projects_root"], data_dir, cfg=cfg, zstd_level=cfg["zstd_level"],
                           file_filter=_since_filter(since) if since else None)
        if rep.busy:
            print("mozuk archive: another run is writing the archive, nothing to do")
            return 0
        new = {s: p for s, p in _sessions(data_dir).items() if s not in before}
        if fresh:  # a first archive is scrubbed with today's rules throughout
            from . import rescrub
            rescrub.stamp(data_dir)
        cwds = {_cwd(cfg["projects_root"] / p / f"{s}.jsonl") for s, p in new.items()}
        snap = snapshot_definitions(data_dir, cfg["claude_home"], sorted(c for c in cwds if c))
        for sid in new:
            link_session(data_dir, sid, snap)
        link_delegations(data_dir)
    finally:
        release_lock(lock_path(data_dir))
    print(f"mozuk archive: new={rep.files_new} appended={rep.files_appended} "
          f"versioned={rep.files_versioned} unchanged={rep.files_unchanged} sessions={len(new)}")
    from .history_summary import daily
    line = daily(cfg)  # [history] summary on: index sync and summaries for new or changed sessions
    print(f"mozuk archive: {line}")
    with open(data_dir / "archive" / "archive.log", "a", encoding="utf-8") as f:  # the scheduled task drops stdout
        f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} summaries: {line}\n")
    return 0


def import_pending_path(data_dir):
    """Present while an install's history import is deferred; the next session start runs it once the RAM is free."""
    from pathlib import Path
    return Path(data_dir) / "install-import-pending"


def run_install_import(ignore_ram=False):
    """Import Claude Code history (archive, index with its embedded x/y progress line, decisions), then summarise.
    Never blocks and never fails on low RAM: below the keyword-only floor the import is deferred (one line, exit 0) and the
    session-start hook runs it in the background when the memory is free. Between the keyword floor and the embedding floor,
    or with Ollama down, chunks are indexed by keyword only and a later `mozuk history index` embeds them."""
    from . import ram
    if not ignore_ram and ram.refusal("mozuk install (history import)", "--ignore-ram", floor=ram.KEYWORD_FLOOR):
        data_dir = load_config()["data_dir"]
        marker = import_pending_path(data_dir)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("deferred: low RAM\n", encoding="utf-8")
        print(f"history import deferred: {ram.free_ram() / 1024 ** 3:.1f} GB RAM free, {ram.KEYWORD_FLOOR / 1024 ** 3:g} GB "
              "needed. It runs in the background at a session start once the memory is free (the rules are installed).")
        return 0
    print("importing Claude Code history...", flush=True)
    run_archive()
    from . import decisions, history_index
    cfg = load_config()
    parse_with_config(cfg)  # builds the session table the index reads
    idx = history_index.sync(cfg, min_free=None if ignore_ram else ram.INDEX_FLOOR)
    n = decisions.sync(cfg)["decisions"]
    print(f"imported: {idx['chunks']} chunks, {n} decisions")
    if idx["needs_embedding"]:
        print(f"{idx['needs_embedding']} chunks are indexed by keyword only ({idx['reason'] or 'not embedded yet'}). "
              "Search works now; for search by meaning, start Ollama (`ollama pull bge-m3`), free some RAM "
              f"({ram.INDEX_FLOOR / 1024 ** 3:g} GB) and run `mozuk history index`.")
    for r in decisions.forgotten(cfg):
        print(f"forgotten decision ({r['ts'][:10]}, {r['project']}): {r['text']}")
    import_pending_path(cfg["data_dir"]).unlink(missing_ok=True)
    return 0


def run_status(cfg, as_json=False):
    parse_with_config(cfg)
    score_sessions(cfg["data_dir"])
    usage.extract(cfg["data_dir"], cfg)
    rep = skill_report(cfg["data_dir"], cfg, cfg["data_dir"] / "archive")
    st = skill_status(cfg["data_dir"], cfg["data_dir"] / "archive",
                      installed=[r["skill"] for r in rep["never_used"]] + [r["skill"] for r in rep["used"]])
    plugins = plugin_report(cfg["data_dir"], cfg)
    said = feedback.status(cfg, feedback.sync(cfg))  # pull first, so judge and feedback read the new files
    if as_json:
        print(json.dumps({"judge": judge_state(cfg), "feedback": said, "status": st, "usage": rep, "plugins": plugins,
                          "tokens": usage.status_lines(cfg["data_dir"], cfg),
                          "model_switches": switches.status_line(cfg["data_dir"], cfg)}, indent=2))
        return 0
    f = lambda v: "-" if v is None else f"{v:.2f}"  # noqa: E731
    print(f"mozuk forge status: skills_used={len(st['skills'])} never_used={len(st['never_used'])} "
          f"baseline={f(st['baseline'])}")
    print(f"judge: {judge_state(cfg)}")
    enc = sys.stdout.encoding or "utf-8"
    for ln in feedback.status_lines(said):  # notes are for this screen only, never for a model
        print(ln.encode(enc, "replace").decode(enc))
    print(chr(10).join(usage.status_lines(cfg["data_dir"], cfg)))
    print(switches.status_line(cfg["data_dir"], cfg))
    for r in st["skills"]:
        print(f"  {r['skill']}: uses={r['uses']} last={(r['last_used'] or '-')[:10]} "
              f"used={f(r['mean_used'])} others={f(r['mean_other'])} corrections={r['corrections_active']}"
              + "".join(f" [{x}]" for x in r["flags"]))
    print("top skills used (tool calls + slash commands):")
    for r in rep["used"][:10]:
        print(f"  {r['skill']}: uses={r['uses']} (tool={r['tool']} command={r['command']}) "
              f"sessions={r['sessions']} last={(r['last_used'] or '-')[:10]}")
    nu, tk = rep["never_used"], rep["tokens"]
    print(f"never used installed skills: {len(nu)} (since = earliest of plugin installedAt / first snapshot; "
          f"mtime is weaker); unmatched slash commands ignored: {rep['unmatched_commands']}")
    for plugin in sorted({r["plugin"] for r in nu}):
        print(f"  {plugin}:")
        for r in (x for x in nu if x["plugin"] == plugin):
            print(f"    {r['skill']} since={r['since']} ({r['since_source']}) tokens={r['desc_tokens']}")
    print(f"unused description cost, ESTIMATE from description length (chars/4), not measured from session context: "
          f"total={tk['total_unused']} tokens, mean per session={tk['mean_per_session']} over {tk['sessions']} sessions")
    for r in sorted(nu, key=lambda r: -r["desc_tokens"])[:10]:
        print(f"  {r['skill']}: {r['desc_tokens']} tokens")
    for ln in report_lines(plugins):
        print(ln)
    return 0


def run_patterns_cli(cfg):
    found = top_patterns(cfg["data_dir"])
    if not found:
        print("mozuk forge patterns: no patterns stored; run `mozuk forge mine` first")
        return 1
    for p, examples in found:
        v = verdict(cfg["data_dir"], p["cluster_id"])
        print(f"pattern {p['cluster_id']}: score={p['value']:.0f} frequency={p['frequency']} sessions={p['sessions']} "
              f"outcome={p['mean_outcome']:.3f} tokens={p['tokens']:.0f} covered_by={p['covered_by'] or '-'} "
              f"verdict={v['type'] + '(' + v['source'] + ')' if v else '-'}")
        for e in examples:
            enc = sys.stdout.encoding or "utf-8"  # a redirect on Windows may be cp1252: never crash on Cyrillic
            print(f"  - {e.encode(enc, 'replace').decode(enc)}")
    return 0


def run_mine_cli(cfg):
    """Counts, ids and rates only: never request or prompt text."""
    parse_with_config(cfg)
    score_sessions(cfg["data_dir"])
    score_delegations(cfg["data_dir"])
    r = run_mine(cfg)
    print(f"mozuk forge mine: requests={r['requests']} clusters={r['clusters']} noise={r['noise']} "
          f"patterns={r['patterns']} covered={r['covered']}")
    for t in r["table"]:
        print(f"  pattern {t['cluster_id']}: frequency={t['frequency']} x outcome={t['mean_outcome']:.3f} "
              f"x tokens={t['tokens']:.0f} = value={t['value']:.0f} sessions={t['sessions']} days={t['days']:.1f} "
              f"covered_by={t['covered_by'] or '-'}")
    print(f"mozuk forge mine: delegations={r['delegations']} clusters={r['delegation_clusters']}")
    f = lambda v: "-" if v is None else f"{v:.2f}"  # noqa: E731
    for lab, sides in r["delegation_table"].items():
        for side, s in sides.items():
            print(f"  cluster {lab} {side}: n={s['n']} file_paths={f(s['file_paths'])} "
                  f"output_format={f(s['output_format'])} scope_stated={f(s['scope_stated'])} "
                  f"constraints={f(s['constraints'])} models=" + ",".join(f"{m}:{n}" for m, n in s["models"].items()))
    return 0


def run_draft_cli(cfg):
    """Counts, cluster ids and draft names only: never packet, request or draft text."""
    r = run_draft(cfg)
    print(f"mozuk forge draft: patterns={r['patterns']} packets={r['packets']} drafted={len(r['drafted'])} "
          f"blocked={len(r['blocked'])} invalid={len(r['invalid'])} failed={len(r['failed'])} "
          f"skipped={len(r['skipped'])} classified={len(r['classified'])} "
          f"haiku_calls={r['haiku_calls']} haiku_limit={'hit' if r['haiku_limit'] else 'no'} "
          f"reviewed={r['reviewed']} incidents={len(r['incidents'])} incident_blocked={r['incident_blocked']}")
    for _, name in r["incidents"]:
        print(f"  incident: pending {name}")
    for cid, name in r["drafted"]:
        print(f"  pattern {cid}: pending {name}")
    name, why = propose_agent(cfg)
    print(f"mozuk forge draft: agent={name or '-'}" + (f" ({why})" if why else ""))
    return 0


def run_vault_cli(cfg, dry_run=False):
    """Counts and draft names only: never code."""
    try:
        r = run_vault(cfg, dry_run=dry_run)
    except VaultError as e:
        print(f"mozuk forge vault: {e}", file=sys.stderr)
        return 1
    counts = ("high_sessions", "session_candidates", "top_apps", "bench_candidates", "duplicate", "recent",
              "unparsable", "private", "gitleaks", "eligible", "shown", "week_left", "haiku_calls", "invalid")
    print(f"mozuk forge vault{' (dry run)' if dry_run else ''}: " + " ".join(f"{k}={r[k]}" for k in counts)
          + f" drafted={len(r['drafted'])}" + (f" ({r['note']})" if r["note"] else ""))
    for name in r["drafted"]:
        print(f"  pending {name}")
    return 0


def run_classify_cli(cfg):
    """Counts and cluster ids only."""
    r = run_classify(cfg)
    print(f"mozuk forge classify: classified={len(r['classified'])} unclassified={len(r['unclassified'])} "
          f"haiku_calls={r['haiku_calls']} haiku_limit={'hit' if r['haiku_limit'] else 'no'}")
    for cid, kind in r["classified"]:
        print(f"  pattern {cid}: {kind}")
    return 0


def run_router_build_cli(cfg):
    """H1: counts only."""
    parse_with_config(cfg)
    score_sessions(cfg["data_dir"])
    try:
        r = build_index(cfg)
    except EmbedError as e:
        print(f"mozuk forge router build: {e}", file=sys.stderr)
        return 1
    print(f"mozuk forge router build: tags={r['tags']} rows={r['rows']} new={r['new']} dropped={r['dropped']} "
          f"sessions={r['sessions']} tools={r['tools']} seconds={r['seconds']:.1f}")
    return 0


def run_watch_cli(cfg, rule, since, cluster_ids):
    """F44: store the rule's source-pattern centroids; numbers only."""
    try:
        w = ruleeffect.add_watch(cfg, rule, since, cluster_ids)
    except (ValueError, EmbedError) as e:
        print(f"mozuk forge watch: refused: {e}", file=sys.stderr)
        return 1
    print(f"mozuk forge watch: {rule} since {w['since']} patterns={len(w['patterns'])} "
          f"min_sim=" + ",".join(f"{p['min_sim']:.3f}" for p in w["patterns"]))
    return 0


def run_rule_effect_cli(cfg):
    """F44: the Rule effect table of the monthly report; rule names and numbers only."""
    try:
        rows = ruleeffect.measure(cfg)
    except EmbedError as e:
        print(f"mozuk forge rule-effect: {e}", file=sys.stderr)
        return 1
    print(f"mozuk forge rule-effect: rules={len(rows)}")
    for ln in ruleeffect.lines(rows):
        print(f"  {ln}")
    return 0


def run_mark_cli(cfg, cluster_id, kind, covered_by=None):
    row = verdict_add(cfg["data_dir"], cluster_id, kind, "human", covered_by=covered_by)
    if row is None:
        print(f"mozuk forge mark: refused: no pattern {cluster_id}", file=sys.stderr)
        return 1
    print(f"mozuk forge mark: pattern {cluster_id} = {kind} (human)")
    return 0


def run_approval_cli(cfg, cmd, name=None, reason=()):
    """show / approve / reject / setup: names, kinds, counts and paths only."""
    try:
        if cmd == "show":
            rows = forge_approve.show(cfg["data_dir"])
            print(f"mozuk forge show: pending={len(rows)}")
            for n, kind, path, errs in rows:
                print(f"  {n} {kind} problems={errs} {path}")
        elif cmd in ("approve", "reject") and name and name.startswith("guide-"):  # Forge G: line by line
            from .forge import guide
            if cmd == "approve":
                return guide.approve(cfg, name)
            return guide.reject(cfg, name, " ".join(reason))
        elif cmd == "approve":
            r = forge_approve.approve(cfg, name)
            print(f"mozuk forge approve: added {r['name']} ({r['kind']}) at {r['dest']} commit={r['commit']}"
                  + (f" plugin_version={r['version']}" if r["version"] else ""))
            if r["kind"] in ("skill", "agent") and not r["refreshed"]:
                print("mozuk forge approve: forge plugin not installed; run `mozuk forge setup` for the one-time steps")
        elif cmd == "reject":
            kind = forge_approve.reject(cfg, name, " ".join(reason))
            print(f"mozuk forge reject: rejected {name} ({kind}); reason stored")
        else:
            print("\n".join(forge_approve.setup_lines(cfg)))
    except forge_approve.Refused as e:
        print(f"mozuk forge {cmd}: refused: {e}", file=sys.stderr)
        return 1
    return 0


def run_usage(cfg, by="day", since=None):
    """Local tables only: project names are shown here and nowhere else."""
    cfg["data_dir"].mkdir(parents=True, exist_ok=True)
    usage.extract(cfg["data_dir"], cfg)
    enc = sys.stdout.encoding or "utf-8"  # a redirect on Windows may be cp1252: never crash on a project name
    for ln in usage.table_lines(cfg["data_dir"], cfg, by, since):
        print(ln.encode(enc, "replace").decode(enc))
    return 0


NO_REMOTE = ("add lab_remote = \"owner/repo\" (and lab_repo = a clone whose origin is that "
             "repo) to ~/.mozuk/config.toml, then run: mozuk forge report --push")


def run_report(cfg, month=None, out=None, dry_run=False, push=False):
    """Write the monthly report (numbers only). Pushes only with push=True and a configured lab_remote that matches origin."""
    remote = cfg.get("lab_remote") or ""
    if push and not out and not remote:
        print("mozuk forge report: refused: --push needs a git remote you configure: " + NO_REMOTE, file=sys.stderr)
        return 1
    month = check_month(month) if month else previous_month()
    parse_with_config(cfg)
    score_sessions(cfg["data_dir"])
    score_delegations(cfg["data_dir"])
    usage.extract(cfg["data_dir"], cfg)
    repo = feedback.lab_repo(cfg) if (remote or cfg.get("lab_repo")) else Path(cfg["data_dir"])
    if push and not out and not dry_run:
        pulled = feedback.sync(cfg)
        if pulled:
            print(f"mozuk forge report: {pulled}", file=sys.stderr)
    text, why = build_report(cfg["data_dir"], month, cfg)
    try:
        if dry_run and not out:
            if why:
                raise ReportBlocked("deny-list matched: " + ", ".join(why))
            print(text, end="")
            path = None
        else:
            path = write_report(out or repo, month, text, why)
            print(f"mozuk forge report: wrote {path.name} ({len(text.splitlines())} lines)")
        if push and not out:
            if dry_run:
                print("mozuk forge report: dry run: remote " + ("ok" if remote_ok(repo, remote) else "WOULD REFUSE"))
            else:
                print("mozuk forge report: " + push_report(repo, path, month, remote))
        elif not out and not dry_run:
            print("mozuk forge report: not pushed. " + ("Pass --push to push to your lab_remote." if remote else "To push: " + NO_REMOTE))
    except ReportBlocked as e:
        print(f"mozuk forge report: refused: {e}", file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # redirected output defaults to the ANSI page on Windows and breaks on Cyrillic
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="mozuk", description="Offline memory layer for Claude Code")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    arc = sub.add_parser("archive")
    arc.add_argument("--rescrub", action="store_true", help="apply today's rules to what is already archived (dry run)")
    arc.add_argument("--apply", action="store_true", help="with --rescrub: write the changes")
    arc.add_argument("--only-unsafe", action="store_true",
                     help="with --rescrub: only binary and non-UTF-8 files (session files are not read)")
    arc.add_argument("--since", metavar="YYYY-MM-DD",
                                           help="only source files modified on or after this date")
    ix = sub.add_parser("import", help="0.3: archive another tool's chat history (opt-in per source); prints counts only")
    ix.add_argument("source", choices=["chatgpt", "codex", "cursor"])
    ix.add_argument("paths", nargs="*", help="chatgpt: the export zip(s); codex: a Codex home folder; cursor: a state.vscdb")
    imp = sub.add_parser("import-claude-ai", help="archive a claude.ai data export, scrubbed; prints counts only")
    imp.add_argument("zips", nargs="+", metavar="export.zip")
    cap = sub.add_parser("capture", help="capture extension: set up the Chrome native messaging host (prints steps only)")
    cap_sub = cap.add_subparsers(dest="capture_cmd", required=True)
    cap_sub.add_parser("install", help="write the host manifest under the data folder and print the registry command "
                       "and Load unpacked steps; never writes the registry").add_argument(
        "--extension-id", default=None, help="only if Chrome shows another id for the unpacked extension")
    sub.add_parser("capture-host", help="Chrome native messaging host for the capture extension (Chrome starts it)")
    hook = sub.add_parser("hook")
    hook.add_argument("event", choices=["session-start", "stop", "error", "pre-compact", "prompt"])
    err = sub.add_parser("errors", help="F3 error -> fix memory").add_subparsers(dest="errors_cmd", required=True)
    err.add_parser("mine", help="add confirmed fixes from the Claude Code transcripts; prints a count").add_argument(
        "--root", help="transcripts folder (default ~/.claude/projects)")
    wr = sub.add_parser("wrapped", help="WRAP ([wrapped] enabled): a shareable card of your month or year; counts only")
    wr.add_argument("--month", help="YYYY-MM")
    wr.add_argument("--year", type=int)
    wr.add_argument("--all", action="store_true", help="every line without asking; project names stay hidden")
    dm_ = sub.add_parser("decisions-md", help="a project's decisions as DECISIONS.md (print, or --write into the repo)")
    dm_.add_argument("--project", help="repo folder (default: here)")
    dm_.add_argument("--write", action="store_true", help="write DECISIONS.md, only over a file Mozuk made")
    dm_.add_argument("--all", action="store_true", help="also unreviewed high-confidence decisions, marked")
    wy = sub.add_parser("why", help="why is this file like this: sessions, decisions and commits that name it")
    wy.add_argument("file")
    wy.add_argument("--project", help="only sessions of this repo folder")
    st = sub.add_parser("setup", help="one interactive setup: data folder, cleanupPeriodDays, rules, plugin and MCP, "
                                      "Ollama, history import, doctor; asks before every change")
    st.add_argument("--yes", action="store_true", help="answer yes to every question (scripted installs)")
    st.add_argument("--dry-run", action="store_true", help="show every step and command, change nothing")
    sub.add_parser("doctor").add_argument(
        "--fix-cleanup", action="store_true", help="F4: show the diff that raises cleanupPeriodDays and apply it after a yes")
    sub.choices["doctor"].add_argument("--rebuild-search", action="store_true",
                                       help="make a damaged keyword index again, after a yes and a backup")
    dm = sub.add_parser("demo", help="try Mozuk on a bundled synthetic history (never your own data)")
    dm.add_argument("action", nargs="?", choices=["ask", "handoff", "clean"])
    dm.add_argument("text", nargs="*")
    dm.add_argument("--reset", action="store_true", help="rebuild the demo history from scratch")
    ak = sub.add_parser("ask", help="ASK ([ask] enabled): answer from your history with a local Ollama model, with sources")
    ak.add_argument("question", nargs="+")
    ak.add_argument("--json", action="store_true")
    ak.add_argument("--debug", action="store_true", help="print to stderr why: hits, the not-found rule, the raw reply")
    from . import assets as _assets
    _assets.add_parser(sub)
    use = sub.add_parser("usage", help="token usage tables from the archive; EUR is an estimate at API prices")
    use.add_argument("--by", choices=["day", "model", "project", "agent"], default="day")
    use.add_argument("--since", metavar="YYYY-MM-DD", type=lambda s: datetime.date.fromisoformat(s).isoformat())
    add_bench_parser(sub)
    sub.add_parser("backup")
    sub.add_parser("restore").add_argument("--to", required=True, help="empty folder to restore into")
    forge = sub.add_parser("forge").add_subparsers(dest="forge_cmd", required=True)
    lab = forge.add_parser("label", help="confirm or flip Haiku pre-labels on 20 sampled sessions")
    lab.add_argument("--seed", type=int, default=0)
    lab.add_argument("--auto", action="store_true", help="unattended: Haiku labels every unlabelled sampled session (source auto)")
    tun = forge.add_parser("tune", help="advisory: fit session weights on 14 labels, check on 6 (writes a recommendation file only)")
    tun.add_argument("--seed", type=int, default=0)
    jc = forge.add_parser("judge-check", help="Haiku yes/no check of the request and correction extraction (F7, F8)")
    jc.add_argument("--seed", type=int, default=0)
    fc = forge.add_parser("frustration-check", help="Haiku yes/no on 20 random messages scored 7+ (precision, no text)")
    fc.add_argument("--seed", type=int, default=0)
    fc.add_argument("--sample", metavar="YYYY-MM", help="R15: draw that month's human check sheet (local file) and "
                                                        "print the human labelled precision; no Claude call")
    cb = forge.add_parser("calibrate", help="list the 10 highest frustration scores locally, or mark item N")
    cb.add_argument("n", type=int, nargs="?")
    cb.add_argument("mark", nargs="?", choices=("too-high", "right", "too-low"))
    st = forge.add_parser("status", help="skill lifecycle: uses, outcome vs baseline, flags, never-used skills and cost")
    st.add_argument("--json", action="store_true", help="print the same data as JSON")
    rep = forge.add_parser("report", help="numbers-only monthly report, written locally; pushed only with --push to a remote you configure")
    rep.add_argument("--month", metavar="YYYY-MM", type=check_month, help="default: the previous month")
    rep.add_argument("--out", metavar="DIR", help="write under DIR instead of the lab repo; never pushes")
    rep.add_argument("--dry-run", action="store_true", help="check the remote and the file, commit and push nothing")
    rep.add_argument("--push", action="store_true", help="push to lab_remote (config); refused unless origin matches it")
    forge.add_parser("task", help="print the mozuk-monthly Task Scheduler XML and the command that registers it; "
                                  "registers nothing")
    forge.add_parser("patterns", help="top 15 mined patterns with 3 scrubbed examples each (prints request text)")
    forge.add_parser("mine", help="request patterns (HDBSCAN), covered-by, ranking, delegation prompt features; counts only")
    forge.add_parser("draft", help="draft skills for the top new patterns and one agent proposal into "
                                   "<data_dir>/forge/pending/; counts and ids only")
    forge.add_parser("delegations", help="delegation report and model-routing evidence into <data_dir>/reports/; "
                                       "counts and the path only")
    vp = forge.add_parser("vault", help="propose reusable code from good sessions and top benchmark apps as pending "
                                        "vault snippets; counts and names only")
    vp.add_argument("--dry-run", action="store_true", help="gather and gate only: no model call, nothing written")
    forge.add_parser("classify", help="auto type (skill, rule, settings, noise) for unmarked patterns; counts and ids only")
    mk = forge.add_parser("mark", help="human verdict for a pattern (noise means not real)")
    mk.add_argument("cluster_id", type=int)
    mk.add_argument("type", choices=TYPES)
    mk.add_argument("--covered-by", metavar="NAME")
    forge.add_parser("show", help="list pending drafts with their paths")
    forge.add_parser("guide", help="Forge G ([forge] guide): find big moments and draft working guides now; counts only")
    forge.add_parser("weekly", help="Forge G: archive, parse, score and draft guides (the session-start hook runs it weekly)")
    forge.add_parser("approve", help="copy a pending draft into claude-playbook and commit it").add_argument("name")
    rj = forge.add_parser("reject", help="drop a pending draft and store the reason")
    rj.add_argument("name")
    rj.add_argument("reason", nargs="+")
    forge.add_parser("setup", help="print the one-time forge plugin install steps; runs nothing")
    wt = forge.add_parser("watch", help="track an approved rule's source patterns from a start date (F44)")
    wt.add_argument("rule")
    wt.add_argument("--since", required=True, metavar="YYYY-MM-DD")
    wt.add_argument("cluster_ids", type=int, nargs="+")
    forge.add_parser("rule-effect", help="source-pattern matches per session before vs after each watched rule")
    router = forge.add_parser("router", help="history router").add_subparsers(dest="router_cmd", required=True)
    router.add_parser("build", help="index requests of good sessions with the tools they used; counts only")
    router.add_parser("hook-entry", help="print the UserPromptSubmit hook entry for settings.json; installs nothing")
    router.add_parser("track", help="mark whether suggested tools were used after the prompt; counts only")
    tg = forge.add_parser("tags", help="tag installed skills, plugins and MCP servers (Haiku fills what the catalog lacks)")
    tg.add_argument("--new", action="store_true", help="only tools never tagged or changed since")
    tg.add_argument("--dry-run", action="store_true", help="list what would be tagged; no calls, nothing written")
    hist = sub.add_parser("history", help="Phase 3 history search").add_subparsers(dest="history_cmd", required=True)
    hist.add_parser("titles", help="every claude.ai chat with label and include or exclude (prints titles, local only)")
    hist.add_parser("classify", help="Haiku labels new chat titles; writes the local review CSV; prints counts only")
    hi = hist.add_parser("index", help="embed and index new chunks (bge-m3 through Ollama); counts only")
    hi.add_argument("--ignore-ram", action="store_true", help="embed even below the 3.8 GB free-RAM floor (without it, a low-RAM run indexes by keyword only)")
    hi.add_argument("--rebuild-vectors", action="store_true", help="drop every stored vector and embed again with the current model (after a model change)")
    hs = hist.add_parser("search", help="hybrid search; prints hit text, local only")
    hs.add_argument("query")
    hs.add_argument("-k", type=int, default=6)
    he = hist.add_parser("eval", help="score the history question set (numbers only)")
    he.add_argument("--sheet", action="store_true", help="rewrite history_questions.md with the text at each gold location")
    he.add_argument("--mode", choices=["hybrid", "keyword", "vector", "all"], default="hybrid")
    he.add_argument("--heldout", action="store_true", help="score the held-out queue (mozuk q), counts by author and group")
    he.add_argument("--ignore-ram", action="store_true", help="run even with under 3 GB RAM free")
    hist.add_parser("bench", help="time 50 real searches with a warm model; numbers only")
    hf = hist.add_parser("fix-projects", help="one-time: store every project folder under its long path (dry run "
                                              "unless --apply); counts only")
    hf.add_argument("--apply", action="store_true")
    hist.add_parser("decisions", help="mine decisions, apply y/n from the local review files, propose pairs; counts only")
    hist.add_parser("chunk", help="chunk both sources in memory; counts only, nothing written")
    hc = hist.add_parser("cloud", help="list claude.ai/code sessions from commit trailers, newest first (local only)")
    hc.add_argument("--fetch", action="store_true", help="teleport the new ones into a clone under the data folder")
    hc.add_argument("--limit", type=int, help="teleport at most this many")
    hc.add_argument("--since", help="only commits since this date (git --since)")
    hc.add_argument("--scheduled", action="store_true", help="the weekly job: login check, fetch, archive, one log line")
    sub.add_parser("report", help="local counts this week vs last week (F3, F2, handoff); no content")
    sub.add_parser("mcp", help="start the MCP server on stdio (the same server as the mozuk-mcp command)",
                    description="Start the Mozuk MCP server on stdio, the same server as the mozuk-mcp command.")
    sp = sub.add_parser("secrets", help="0.3 secret pointers ([secrets] enabled): review parked secrets; never prints a value")
    sp.add_argument("secrets_cmd", choices=["review", "list"])
    mm = sub.add_parser("migrate-markers", help="rewrite old plain-hash secret markers with the keyed hash (dry run "
                                                "unless --apply; a restic snapshot first, never a prune)")
    mm.add_argument("--apply", action="store_true", help="write the changes")
    mm.add_argument("--verify", action="store_true", help="after --apply: counts, key, one history query, doctor, newest snapshot")
    mm.add_argument("--query", default="mozuk", help="with --verify: the history query to run (default: mozuk)")
    un = sub.add_parser("uninstall", help="remove the rules, plugin, MCP entry, Mozuk hooks and monthly task; keeps the data")
    un.add_argument("--purge", action="store_true", help="also delete the data folder (asks first)")
    ip = sub.add_parser("install", help="write the honest-mode rules pack to <claude_home>/rules/ (on by default)")
    ip.add_argument("--no-honest", action="store_true", help="remove the honest-mode rules instead")
    ip.add_argument("--ignore-ram", action="store_true", help="import even below the free-RAM floor")
    ip.add_argument("--import-only", action="store_true", help="only the history import (the session-start hook uses "
                                                                "this to finish a deferred install; rules untouched)")
    qp = sub.add_parser("q", help="queue a held-out question (no search, stays unseen); --list shows the queue")
    qp.add_argument("question", nargs="*")
    qp.add_argument("--list", action="store_true", dest="list_")
    qp.add_argument("--check", action="store_true", help="session start: a line when 15 are queued or the cloud fetch failed")
    qp.add_argument("--by", default="doan", help="who wrote the question (default doan; chat Claude: claude)")
    qp.add_argument("--tag", nargs=2, metavar=("N", "AUTHOR"), help="set the author of queued question N")
    rr = sub.add_parser("rerank", help="optional reranker").add_subparsers(dest="rerank_cmd", required=True)
    rr.add_parser("start", help="serve bge-reranker-v2-m3 with Ollama's llama-server (CUDA); downloads the model once")
    msub = sub.add_parser("models", help="the model each step uses (preset and per-step keys from [models]); names only"
                          ).add_subparsers(dest="models_cmd")
    adv = msub.add_parser("advise", help="scoreboard task type x model from your sessions, and a suggestion for a task "
                                         "([models] advisor = suggest); never switches anything")
    adv.add_argument("--task", help="a task description; only its detected task type is printed")
    msub.add_parser("backtest", help="gate: share of task types where the advised model was the best later; numbers only")
    for c in COMMANDS:
        sub.add_parser(c)
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["capture-host"]:  # Chrome adds its own arguments (origin, --parent-window); none are used
        from .capture import host
        return host.main()
    args = p.parse_args(argv)
    if args.cmd == "mcp":
        from . import mcp_server  # imported only here: the other commands do not need the MCP stack
        mcp_server.main()
        return 0
    if args.cmd == "capture":
        from .capture import install
        return install.run(load_config(), args.extension_id or install.EXTENSION_ID)
    if args.cmd == "models":
        cfg = load_config()
        if getattr(args, "models_cmd", None) in ("advise", "backtest"):
            from .forge import advisor
            parse_with_config(cfg)
            score_sessions(cfg["data_dir"])
            if args.models_cmd == "advise":
                return advisor.run_advise(cfg, args.task)
            return advisor.run_backtest(cfg)
        from . import models
        return models.run_cli(cfg)
    if args.cmd == "history":
        from . import history
        cfg = load_config()
        if args.history_cmd == "classify":
            return history.run_classify(cfg)
        if args.history_cmd == "titles":
            return history.run_titles(cfg)
        if args.history_cmd == "eval":
            from . import history_eval
            if args.sheet:
                print(history_eval.write_sheet(cfg))
                return 0
            from . import ram
            msg = None if args.ignore_ram else ram.refusal("mozuk history eval", "--ignore-ram", floor=ram.EVAL_FLOOR)
            if msg:
                print(msg, file=sys.stderr)
                return 2
            return history_eval.run_cli(cfg, args.mode, held=args.heldout)
        if args.history_cmd == "cloud":
            from . import commits
            if args.scheduled:
                return commits.scheduled(cfg, archive=run_archive)
            return commits.run_cli(cfg, args.fetch, args.limit, args.since)
        if args.history_cmd == "decisions":
            from . import decisions
            return decisions.run_cli(cfg)
        if args.history_cmd == "fix-projects":
            from . import history_index
            r = history_index.migrate_projects(cfg["data_dir"], apply=args.apply)
            print(f"mozuk history fix-projects ({'applied' if r['applied'] else 'dry run'}): scanned={r['scanned']} "
                  f"projects={r['projects']} chunks={r['chunks']} decisions={r['decisions']}")
            return 0
        if args.history_cmd == "index" and not args.ignore_ram:
            from . import ram
            msg = ram.refusal("mozuk history index", "--ignore-ram", floor=ram.KEYWORD_FLOOR)
            if msg:
                print(msg, file=sys.stderr)
                return 2
        if args.history_cmd in ("index", "search", "bench"):
            from . import history_index
            return history_index.run_cli(cfg, args)
        for k, v in history.counts(history.all_chunks(cfg)).items():
            print(f"{k}={v}")
        return 0
    if args.cmd == "rerank":
        from . import rerank_server
        return rerank_server.start(load_config())
    if args.cmd == "q":
        from . import heldout
        return heldout.run_cli(load_config(), args.question, args.list_, args.check, args.by, args.tag)
    if args.cmd == "ask":
        from mozuk import ask
        return ask.run(load_config(), args.question, as_json=args.json, debug=args.debug)
    if args.cmd == "assets":
        from mozuk import assets
        return assets.cli(load_config(), args)
    if args.cmd == "wrapped":
        from mozuk import wrapped
        return wrapped.run(load_config(), args.month, args.year, take_all=args.all)
    if args.cmd == "decisions-md":
        from mozuk import decisions_md
        return decisions_md.run(load_config(), args.project, args.write, args.all)
    if args.cmd == "why":
        from mozuk import why
        return why.run(load_config(), args.file, args.project)
    if args.cmd == "report":
        from mozuk import report
        return report.run(load_config())
    if args.cmd == "secrets":
        from mozuk.secrets import review
        return review.review(load_config()) if args.secrets_cmd == "review" else review.list_(load_config())
    if args.cmd == "migrate-markers":
        from . import markers
        if args.verify:
            return markers.run_verify(load_config(), args.query)
        return markers.run_cli(load_config(), apply=args.apply)
    if args.cmd == "uninstall":
        from . import uninstall
        return uninstall.run(load_config(), purge=args.purge)
    if args.cmd == "install" and args.import_only:
        return run_install_import(args.ignore_ram)
    if args.cmd == "install":
        from . import rules_pack
        home = load_config()["claude_home"]
        done = rules_pack.install(home, honest=not args.no_honest)
        print(f"honest mode {'off' if args.no_honest else 'on'}: {len(done)} rule files "
              f"{'removed from' if args.no_honest else 'written to'} {home}/rules")
        from . import markers
        data_dir = load_config().get("data_dir")
        where = markers.ensure_fresh_key(data_dir) if data_dir else None  # new data folder: keyed markers from the start
        if where:
            print(f"secret marker key created ({where})")
        return run_install_import(args.ignore_ram)
    if args.cmd == "archive":
        return run_rescrub(load_config(), args.apply, args.only_unsafe) if args.rescrub else run_archive(args.since)
    if args.cmd == "import":
        from mozuk.importers import base, chatgpt, codex, cursor
        cfg = load_config()
        if args.source == "chatgpt":
            if not args.paths:
                print("mozuk import chatgpt: give the export zip", file=sys.stderr)
                return 2
            collect = chatgpt.collect(args.paths)
        elif args.source == "codex":
            collect = codex.collect(args.paths[0] if args.paths else None)
        else:
            collect = cursor.collect(args.paths[0] if args.paths else None)
        return base.run_import(cfg, args.source, collect)
    if args.cmd == "import-claude-ai":
        return run_import(load_config(), args.zips)
    if args.cmd == "usage":
        return run_usage(load_config(), args.by, args.since)
    if args.cmd == "demo":
        from .demo import run as run_demo
        return run_demo(load_config(), args.action, args.text, args.reset)
    if args.cmd == "setup":
        from . import setup_cmd
        return setup_cmd.run(yes=args.yes, dry=args.dry_run)
    if args.cmd == "doctor":
        if args.fix_cleanup:
            from .coverage import fix_cleanup
            return fix_cleanup(load_config())
        if args.rebuild_search:
            from .doctor import rebuild_search
            return rebuild_search(load_config())
        return run_doctor(load_config())
    if args.cmd == "errors":
        import os

        from .errfix import mine
        added = mine(load_config()["data_dir"], args.root or os.path.expanduser("~/.claude/projects"))
        print(f"mozuk errors mine: added={added}")
        return 0
    if args.cmd == "bench":
        return run_from_args(load_config(), args)
    if args.cmd == "backup":
        return run_backup(load_config())
    if args.cmd == "restore":
        return run_restore(load_config(), args.to)
    if args.cmd == "forge":
        cfg = load_config()
        if args.forge_cmd in ("guide", "weekly"):
            from .forge import guide
            if not guide.config(cfg)["enabled"]:
                print("Forge G is off: set guide = true under [forge] in the Mozuk config")
                return 2
            if args.forge_cmd == "weekly":
                return guide.weekly(cfg)
            parse_with_config(cfg)
            r = guide.draft_all(cfg)
            print(f"mozuk forge guide: moments={r['moments']} drafts={len(r['drafts'])}"
                  + "".join(f"\n  {n}" for n in r["drafts"]))
            return 0
        if args.forge_cmd == "status":
            return run_status(cfg, args.json)
        if args.forge_cmd == "report":
            return run_report(cfg, args.month, args.out, args.dry_run, args.push)
        if args.forge_cmd == "task":
            return run_task(cfg)
        if args.forge_cmd == "patterns":
            return run_patterns_cli(cfg)
        if args.forge_cmd == "mine":
            return run_mine_cli(cfg)
        if args.forge_cmd == "delegations":
            return delegreport.run_cli(cfg)
        if args.forge_cmd == "draft":
            return run_draft_cli(cfg)
        if args.forge_cmd == "vault":
            return run_vault_cli(cfg, args.dry_run)
        if args.forge_cmd == "classify":
            return run_classify_cli(cfg)
        if args.forge_cmd == "tags":
            return run_tags_cli(cfg, args.new, args.dry_run)
        if args.forge_cmd == "router" and args.router_cmd == "hook-entry":
            from .forge.routerhook import hook_entry
            print(hook_entry())
            return 0
        if args.forge_cmd == "router" and args.router_cmd == "track":
            from .forge.routerhook import track_use
            r = track_use(cfg["data_dir"])
            print(f"mozuk forge router track: checked={r['checked']} used={r['used']} open={r['open']}")
            return 0
        if args.forge_cmd == "router":
            return run_router_build_cli(cfg)
        if args.forge_cmd == "watch":
            return run_watch_cli(cfg, args.rule, args.since, args.cluster_ids)
        if args.forge_cmd == "rule-effect":
            return run_rule_effect_cli(cfg)
        if args.forge_cmd == "mark":
            return run_mark_cli(cfg, args.cluster_id, args.type, args.covered_by)
        if args.forge_cmd in ("show", "approve", "reject", "setup"):
            return run_approval_cli(cfg, args.forge_cmd, getattr(args, "name", None), getattr(args, "reason", ()))
        if args.forge_cmd == "tune":
            parse_with_config(cfg)
            return run_tune(cfg, args.seed)
        if args.forge_cmd == "judge-check":
            parse_with_config(cfg)
            return run_judge_check(cfg, args.seed)
        if args.forge_cmd == "calibrate":
            from .forge.calibrate import run_cli
            return run_cli(cfg, args.n, args.mark)
        if args.forge_cmd == "frustration-check":
            parse_with_config(cfg)
            score_sessions(cfg["data_dir"])
            if args.sample:
                return frcheck.run_cli(cfg, args.sample)
            return run_frustration_check(cfg, args.seed)
        parse_with_config(cfg)
        if args.auto:
            rep = run_auto(cfg["data_dir"], labels_path(cfg["data_dir"]), seed=args.seed,
                           archive_root=cfg["data_dir"] / "archive")
            print(f"mozuk forge label --auto: labelled={rep['labelled']} kept={rep['kept']} "
                  f"skipped={rep['skipped']} of {rep['total']}")
            return 0
        rep = run_label(cfg["data_dir"], labels_path(cfg["data_dir"]), seed=args.seed,
                        archive_root=cfg["data_dir"] / "archive")
        print(f"mozuk forge label: confirmed={rep['confirmed']} skipped={rep['skipped']} of {rep['total']}")
        return 0
    if args.cmd == "hook":
        if args.event == "stop":
            from .live import stop
            return stop()
        if args.event == "pre-compact":
            from .compact import pre_compact
            return pre_compact()
        return session_start()
    print(f"mozuk {args.cmd}: not implemented yet", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
