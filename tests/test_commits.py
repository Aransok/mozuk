import subprocess

from mozuk import commits

URL = "https://claude.ai/code/session_01AbcDEF123"


def _repo(path, messages):
    path.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(path), *a], check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "t")
    for i, msg in enumerate(messages):
        (path / f"f{i}.txt").write_text(str(i))
        run("add", "-A")
        run("commit", "-q", "-m", msg)
    return path


def test_parse_log_keeps_trailer_commits_and_drops_trailer_lines():
    rec = commits.FIELD.join(["abc", "100", "2026-11-25T14:04:35+00:00", URL,
                              f"Add a winter theme\n\nSnow on the hero.\n\nClaude-Session: {URL}\n"]) + commits.RECORD
    plain = commits.FIELD.join(["def", "90", "2026-11-24T10:00:00+00:00", "", "Local fix\n"]) + commits.RECORD
    rows = commits.parse_log(rec + plain)
    assert [r["hash"] for r in rows] == ["abc"]
    assert rows[0]["session"] == "session_01AbcDEF123" and rows[0]["ts"] == 100
    assert "Claude-Session" not in rows[0]["message"] and "Snow on the hero." in rows[0]["message"]


def test_commit_chunks_point_at_the_session_and_dedupe_clones(tmp_path, monkeypatch):
    msgs = [f"Add a winter theme\n\nClaude-Session: {URL}", "Local fix, no trailer",
            f"Winter theme: smaller flakes\n\nClaude-Session: {URL}"]
    a = _repo(tmp_path / "shop", msgs)
    b = tmp_path / "shop-copy"
    subprocess.run(["git", "clone", "-q", str(a), str(b)], check=True, capture_output=True)
    monkeypatch.setattr(commits, "repos", lambda cfg: [a, b])
    cfg = {"data_dir": str(tmp_path / "data")}
    chunks = list(commits.commit_chunks(cfg))
    assert len(chunks) == 2  # the clone's copies are dropped by hash, the plain commit is not a pointer
    assert {c.source for c in chunks} == {"commit"} and {c.doc_id for c in chunks} == {"session_01AbcDEF123"}
    assert all(URL in c.text and c.archive_path.startswith("commit:") for c in chunks)
    assert len({c.id for c in chunks}) == 2
    rows = commits.sessions(cfg)
    assert len(rows) == 1 and rows[0]["commits"] == 2 and rows[0]["url"] == URL


def test_teleport_records_the_new_transcript(tmp_path):
    projects = tmp_path / "projects"
    projects.mkdir()
    clone = tmp_path / "data" / "cloud" / "clones" / "shop"
    clone.mkdir(parents=True)
    cfg = {"data_dir": str(tmp_path / "data"), "projects_root": str(projects)}

    def fake(cmd, **kw):
        assert cmd[1] == "-p" and cmd[-1] == "/cost" and "--teleport" in cmd and kw["cwd"] == clone
        (projects / "p").mkdir(exist_ok=True)
        (projects / "p" / "new.jsonl").write_text("{}\n")
        return subprocess.CompletedProcess(cmd, 0, "OK", "")

    s = {"session": "session_01AbcDEF123", "repo": "shop"}
    path = commits.teleport(cfg, s, {"shop": tmp_path}, runner=fake)
    assert path and path.endswith("new.jsonl")
    assert commits.done(cfg) == {"session_01AbcDEF123": path}


def _zst(path, lines):
    import json

    import zstandard
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(zstandard.ZstdCompressor().compress("\n".join(json.dumps(x) for x in lines).encode() + b"\n"))


def _session(sid, injected=True):
    u = lambda text, **kw: {"type": "user", "timestamp": "2026-11-25T14:00:00Z", "message": {"role": "user", "content": text}, **kw}  # noqa: E731
    a = lambda text: {"type": "assistant", "timestamp": "2026-11-25T14:01:00Z",  # noqa: E731
                      "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}
    rows = [u("make a winter theme for the shop please"), a("Done: the winter theme is in.")]
    if injected:  # what `claude -p --teleport` adds: a program's prompt and its one reply
        rows += [u("mozuk teleport: reply OK, use no tools.", promptSource="sdk"), a("OK")]
    return rows


def test_the_teleport_turn_is_not_a_request_or_a_chunk(tmp_path):
    from mozuk import history
    data = tmp_path / "data"
    _zst(data / "archive" / "2026" / "11" / "s1" / "s1.jsonl.zst", _session("s1"))
    chunks = list(history.session_chunks(data, "2026/11/s1/s1.jsonl.zst", "s1", "shop"))
    texts = [c.text for c in chunks]
    assert texts == ["make a winter theme for the shop please", "Done: the winter theme is in."]  # no teleport turn, no OK


def test_teleported_sessions_count_as_human_and_the_injected_turn_does_not(tmp_path):
    import sqlite3

    from mozuk import history
    from mozuk.forge import parse
    data = tmp_path / "data"
    _zst(data / "archive" / "2026" / "11" / "s1" / "s1.jsonl.zst", _session("s1"))  # an older Haiku teleport, with its turn
    _zst(data / "archive" / "2026" / "11" / "s2" / "s2.jsonl.zst", _session("s2", injected=False))  # a /cost fetch
    parse.parse_archive(data)
    conn = sqlite3.connect(parse.brain_path(data))
    auto = dict(conn.execute("SELECT session_id, automation FROM session"))
    reqs = dict(conn.execute("SELECT session_id, count(*) FROM request GROUP BY session_id"))
    conn.close()
    assert auto == {"s1": 0, "s2": 0}  # both count in scoring and frustration
    assert reqs == {"s1": 1, "s2": 1}  # the injected "reply OK" prompt is not a request
    assert {r[1] for r in history.human_sessions(data)} == {"s1", "s2"}


def test_other_program_turns_keep_their_replies(tmp_path):
    from mozuk import history
    data = tmp_path / "data"
    rows = _session("s3", injected=False)
    rows += [{"type": "user", "timestamp": "2026-11-25T14:02:00Z", "promptSource": "sdk",
              "message": {"role": "user", "content": "a background task finished"}},
             {"type": "assistant", "timestamp": "2026-11-25T14:03:00Z",
              "message": {"role": "assistant", "content": [{"type": "text", "text": "The task finished, all green."}]}}]
    _zst(data / "archive" / "2026" / "11" / "s3" / "s3.jsonl.zst", rows)
    texts = [c.text for c in history.session_chunks(data, "2026/11/s3/s3.jsonl.zst", "s3", "shop")]
    assert any("The task finished, all green." in t for t in texts)  # replies up to the next user message are one chunk


def _auth(payload):
    import json as _json

    def run(cmd, **kw):
        assert cmd[1:] == ["auth", "status"]
        return subprocess.CompletedProcess(cmd, 0, _json.dumps(payload), "")
    return run


def test_login_problem_reads_claude_auth_status():
    import datetime
    now = datetime.datetime(2026, 12, 7, tzinfo=datetime.timezone.utc)
    ok = {"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": "2027-01-05T14:44:23.091Z"}
    assert commits.login_problem(_auth(ok), now) == ""
    assert commits.login_problem(_auth({**ok, "loginExpiresAt": "2026-12-01T00:00:00Z"}), now) == "claude.ai login expired"
    assert commits.login_problem(_auth({**ok, "loggedIn": False}), now) == "not logged in to claude.ai"


def test_scheduled_run_logs_and_a_failure_warns(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path / "data"), "projects_root": str(tmp_path / "projects")}
    expired = {"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": "2020-01-01T00:00:00Z"}
    assert commits.scheduled(cfg, runner=_auth(expired)) == 1
    e = commits.last_run(cfg)
    assert e["error"] == "claude.ai login expired" and e["fetched"] == 0
    assert commits.warning(cfg).startswith(f"mozuk cloud fetch failed on {e['date'][:10]}: log in to claude")
    monkeypatch.setattr(commits, "sessions", lambda c: [])
    monkeypatch.setattr(commits, "repos", lambda c: [])
    archived = []
    ok = {**expired, "loginExpiresAt": "2099-01-01T00:00:00Z"}
    assert commits.scheduled(cfg, runner=_auth(ok), archive=lambda: archived.append(1)) == 0
    assert commits.last_run(cfg)["error"] == "" and archived == [1] and commits.warning(cfg) == ""
    lines = commits.log_path(cfg).read_text("utf-8").splitlines()
    assert len(lines) == 2 and all({"date", "fetched", "failed", "error"} <= set(__import__("json").loads(x)) for x in lines)


def test_doctor_shows_a_failed_cloud_fetch_as_a_warning(tmp_path):
    from mozuk import doctor
    cfg = {"data_dir": str(tmp_path)}
    assert doctor._check_cloud(cfg, 0).ok is None  # never run: skipped, not a warning
    commits.write_log(cfg, fetched=0, failed=0, error="claude.ai login expired")
    c = doctor._check_cloud(cfg, 0)
    assert c.ok is False and c.warn and "failed on" in c.detail
