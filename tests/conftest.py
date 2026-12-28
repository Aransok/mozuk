"""Synthetic ~/.claude/projects tree. Real key shapes only, no real content.
Fake secrets are built at runtime (plant_secrets) so no literal is committed."""
import base64
import json
import random
import string
import struct
import zlib
from types import SimpleNamespace

import guard
import pytest

FAKE_HOME = guard.isolate()  # before mozuk is imported: nothing may see the real home

from mozuk import frame  # noqa: E402
from mozuk.forge import embed, feedback  # noqa: E402


def unframed(out):
    """A history tool's answer without its "past data" block; asserts the block is there."""
    head = f"{frame.OPEN}\n{frame.NOTE}\n"
    assert out.startswith(head) and out.endswith(f"\n{frame.CLOSE}"), out[:200]
    return out[len(head):-len(frame.CLOSE) - 1]


def pytest_addoption(parser):
    parser.addoption("--ignore-ram", action="store_true", help="run the full suite even with under 3 GB RAM free")


def pytest_configure(config):
    """Hard floor: the full suite reloads bge-m3, so it refuses below 3 GB free RAM unless --ignore-ram is passed.
    Also, before any test module imports mozuk: modules that read the config at import (mcp_server registers optional
    tools from it) must never see the developer's real config (found on Doan's laptop 16 Dec, with [assets] on)."""
    import os
    import tempfile
    os.environ["MOZUK_CONFIG"] = os.path.join(tempfile.gettempdir(), "mozuk-tests-no-config.toml")
    # run from a git hook, GIT_DIR points at the real repo and the tests' own temp repos would write into it
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        del os.environ[name]
    from mozuk import ram
    msg = ram.suite_refusal(config.args, config.rootpath, config.getoption("--ignore-ram"))
    if msg:
        pytest.exit(msg, returncode=2)


def pytest_unconfigure(config):
    if not hasattr(config, "workerinput"):  # only the first process removes the fake home
        guard.cleanup(FAKE_HOME)


_CLOCK = ("time.monotonic() -", "time.perf_counter() -", "time.time() -")


def pytest_collection_modifyitems(config, items):
    """A test that asserts on elapsed time gets the `timing` mark: run the suite in parallel with `-m "not timing"`,
    then the timing tests alone, so a busy CPU never fails a budget it would meet on a quiet one."""
    import inspect
    for item in items:
        fn = getattr(item, "function", None)
        try:
            src = inspect.getsource(fn) if fn else ""
        except (OSError, TypeError):
            src = ""
        if any(c in src for c in _CLOCK):
            item.add_marker(pytest.mark.timing)


@pytest.fixture(autouse=True)
def no_real_lab_repo(monkeypatch, tmp_path_factory):
    """Tests never read, pull or check this checkout as the lab repo; they configure lab_repo themselves."""
    monkeypatch.setattr(feedback, "DEFAULT_ROOT", tmp_path_factory.getbasetemp() / "no-lab-repo")


@pytest.fixture(autouse=True)
def no_real_config(monkeypatch, tmp_path_factory):
    """Tests never read ~/.mozuk/config.toml: with [secrets] on there, archive tests wrote fake secrets into the real
    OS keyring. A test that needs a config sets MOZUK_CONFIG itself."""
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path_factory.getbasetemp() / "no-config.toml"))


@pytest.fixture(autouse=True)
def fixed_calling_session(monkeypatch):
    """History search skips the caller's own session; a fixed id that matches no fixture keeps tests from depending
    on the session they run in or on the clock (the unknown-session fallback looks at the last 30 minutes)."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "test-session")


@pytest.fixture(autouse=True)
def no_ollama_in_asset_tests(request, monkeypatch):
    """The asset vault tests never reach a real Ollama: a closed port makes the configured embedder fail at once, so
    keyword-only search is what they test unless a test passes its own fake embedder."""
    if request.module.__name__.startswith("test_assets"):
        monkeypatch.setattr(embed, "DEFAULT_URL", "http://127.0.0.1:9")


PROJ = "C--work-demo"
TS = "2026-01-01T00:00:00.000Z"
META_KEYS = dict(agentType="general-purpose", isBuiltIn=True, launchedWithDefaults=True,
                 description="demo task", spawnDepth=1, requestShape="shape",
                 requestNonInteractive=True, model="demo-model", pickedEffortModel="demo",
                 finished=True)


def png_bytes(w, h, seed):
    rnd = random.Random(seed)
    raw = b"".join(b"\x00" + bytes(rnd.randrange(256) for _ in range(w * 3)) for _ in range(h))

    def chunk(tag, data):
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def b64(b):
    return base64.b64encode(b).decode()


def line(sid, type_, message=None, agent=None, **extra):
    d = dict(parentUuid=None, isSidechain=agent is not None, type=type_, message=message,
             uuid=f"u-{random.Random(str(extra) + str(message)).random():.12f}",
             timestamp=TS, sessionId=sid, version="0.0.0", cwd="C:\\work\\demo",
             gitBranch="main", userType="external", entrypoint="cli")
    if agent:
        d["agentId"] = agent
    d.update(extra)
    return d


def user(sid, content, agent=None):
    return line(sid, "user", {"role": "user", "content": content}, agent)


def tool_use(sid, tid, prompt, agent=None):
    msg = {"model": "demo-model", "id": "msg_" + tid, "type": "message", "role": "assistant",
           "content": [{"type": "tool_use", "id": tid, "name": "Agent",
                        "input": {"description": "demo", "prompt": prompt, "subagent_type": "general-purpose"}}],
           "stop_reason": "tool_use",
           "usage": {"input_tokens": 1, "cache_creation_input_tokens": 0,
                     "cache_read_input_tokens": 0, "output_tokens": 1}}
    return line(sid, "assistant", msg, agent)


def text_reply(sid, text, agent=None):
    msg = {"model": "demo-model", "id": "msg_t", "type": "message", "role": "assistant",
           "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
           "usage": {"input_tokens": 1, "cache_creation_input_tokens": 0,
                     "cache_read_input_tokens": 0, "output_tokens": 1}}
    return line(sid, "assistant", msg, agent)


def tool_result(sid, tid, text):
    return user(sid, [{"tool_use_id": tid, "type": "tool_result", "content": text, "is_error": False}])


def image_line(sid, data):
    return user(sid, [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}])


def write_jsonl(path, objs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(o) + "\n" for o in objs), encoding="utf-8", newline="")


def append_lines(path, n):
    """Append n valid JSONL lines (for R2 incremental tests)."""
    with open(path, "a", encoding="utf-8", newline="") as f:
        for i in range(n):
            f.write(json.dumps(user("appended", f"appended {i}")) + "\n")


def write_partial_line(path):
    """Append a half-written JSON line with no trailing newline (R13 crash)."""
    with open(path, "ab") as f:
        f.write(b'{"type": "user", "message": {"role": "us')


@pytest.fixture
def projects_tree(tmp_path):
    root = tmp_path / "projects"
    pdir = root / PROJ
    sid = "11111111-2222-3333-4444-555555555555"
    sdir = pdir / sid
    sub = sdir / "subagents"
    aids = [f"a{i:016x}" for i in range(3)]
    tids = [f"toolu_demo{i}" for i in range(3)]
    reports = [f"report number {i}" for i in range(3)]

    for aid, tid, rep in zip(aids, tids, reports):
        write_jsonl(sub / f"agent-{aid}.jsonl",
                    [user(sid, f"do task {tid}", aid), text_reply(sid, rep, aid)])
        (sub / f"agent-{aid}.meta.json").write_text(json.dumps(dict(META_KEYS, toolUseId=tid)))
    wf = sub / "workflows" / "wf-1"
    aid4 = "b" + "0" * 16
    write_jsonl(wf / f"agent-{aid4}.jsonl", [user(sid, "wf task", aid4), text_reply(sid, "wf done", aid4)])
    (wf / f"agent-{aid4}.meta.json").write_text(json.dumps(dict(META_KEYS, toolUseId="toolu_wf")))
    write_jsonl(wf / "journal.jsonl", [{"event": "start", "ts": TS}, {"event": "end", "ts": TS}])
    (sdir / "workflows").mkdir(parents=True)
    (sdir / "workflows" / "wf_run1.json").write_text(json.dumps({"id": "wf_run1", "steps": []}))

    tr = sdir / "tool-results"
    tr.mkdir()
    (tr / "small.txt").write_text("small tool output\n")
    (tr / "big.txt").write_text("".join(f"row {i} some filler text\n" for i in range(600)))
    (tr / "shot.png").write_bytes(png_bytes(1, 1, 0))

    img_a = b64(png_bytes(40, 40, 1))
    img_b = b64(png_bytes(40, 40, 2))
    assert len(img_a) >= 2000
    main = [{"type": "last-prompt", "lastPrompt": "demo", "sessionId": sid},
            {"type": "mode", "mode": "normal", "sessionId": sid},
            user(sid, "start the demo")]
    for tid, rep in zip(tids, reports):
        main += [tool_use(sid, tid, "do " + tid), tool_result(sid, tid, rep)]
    main += [image_line(sid, img_a), image_line(sid, img_a), image_line(sid, img_a), image_line(sid, img_b),
             {"type": "attachment", "sessionId": sid, "attachment": {"type": "demo", "content": "x"}},
             {"type": "api-request-shape", "sessionId": sid, "shapeHash": "h1", "shape": {"keys": ["a"]}},
             {"type": "api-request-blob", "sessionId": sid, "hash": "h1", "message": {"role": "user"}}]
    main_path = pdir / f"{sid}.jsonl"
    write_jsonl(main_path, main)

    files = sorted(p for p in pdir.rglob("*") if p.is_file())
    return SimpleNamespace(
        root=root, project=pdir, sid=sid, session_dir=sdir, main=main_path, subagents=sub,
        agent_jsonl=[sub / f"agent-{a}.jsonl" for a in aids],
        agent_meta=[sub / f"agent-{a}.meta.json" for a in aids],
        agent_ids=aids, tool_use_ids=tids, reports=reports,
        wf_dir=wf, tool_results=tr, png=tr / "shot.png",
        image_b64=img_a, other_image_b64=img_b, image_dupes=3,
        main_lines=len(main), files=files)


@pytest.fixture
def plant_secrets():
    """Return plant(tree, n, files=None) -> [(file, value, type)]; values are random at runtime."""
    def plant(tree, n, files=None):
        files = files or [tree.main, tree.tool_results / "big.txt"]
        al = string.ascii_letters + string.digits
        up = string.ascii_uppercase + string.digits
        r = random.SystemRandom()

        def rs(chars, k):
            return "".join(r.choice(chars) for _ in range(k))

        def part():
            return base64.urlsafe_b64encode(r.randbytes(24)).decode().rstrip("=")

        makers = [
            ("github", lambda: "ghp" + "_" + rs(al, 36)),
            ("aws", lambda: "AKIA" + rs(up, 16)),
            ("jwt", lambda: ".".join(part() for _ in range(3))),
            ("pem", lambda: "-----BEGIN " + "PRIVATE KEY-----\n" + part() + part() + "\n-----END " + "PRIVATE KEY-----"),
            ("dburl", lambda: "postgres" + "://" + rs(string.ascii_lowercase, 5) + ":" + rs(al, 10) + "@host/db"),
        ]
        out = []
        for i in range(n):
            typ, mk = makers[i % len(makers)]
            f, val = files[i % len(files)], mk()
            with open(f, "a", encoding="utf-8", newline="") as fh:
                if f.suffix == ".jsonl":
                    fh.write(json.dumps(user(tree.sid, "note " + val)) + "\n")
                else:
                    fh.write("note " + val.replace("\n", " ") + "\n")
            out.append((f, val.replace("\n", " ") if f.suffix != ".jsonl" else val, typ))
        return out
    return plant


_REAL_GPU_MEMORY = embed.gpu_memory


@pytest.fixture(autouse=True)
def no_gpu_reading(monkeypatch):
    """Tests never depend on how full this machine's GPU is."""
    monkeypatch.setattr(embed, "gpu_memory", lambda: None)


@pytest.fixture
def real_gpu_memory():
    return _REAL_GPU_MEMORY


@pytest.fixture(autouse=True)
def no_network_in_ci(monkeypatch):
    """In CI (MOZUK_CI=1) a connection to any host but this machine fails at once instead of hanging.
    A test that really needs the network gets the needs_network marker, which CI skips."""
    if __import__("os").environ.get("MOZUK_CI") != "1":
        return
    import socket
    real = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(host, str) and host not in ("127.0.0.1", "::1", "localhost") and not host.startswith("/"):
            raise OSError(f"network blocked in CI: {host}; mark the test needs_network")
        return real(self, address)
    monkeypatch.setattr(socket.socket, "connect", connect)


TEST_MARKER_KEY = b"\x01" * 32


@pytest.fixture(autouse=True)
def fixed_marker_key(monkeypatch):
    """Secret markers are keyed (mozuk.markers). Tests get a fixed key and never touch the real keyring entry."""
    from mozuk import markers
    monkeypatch.setattr(markers, "current_key", lambda: TEST_MARKER_KEY)
