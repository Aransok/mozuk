"""Vault proposals and vault search (specs/forge-vault.md V1 to V5). Temp git playbooks, a fake picker and a fake
embedder only: never a real Claude call, the real playbook or ~/.mozuk. vault.py is read from the playbook next to
this repo and copied into the temp one; without it these tests are skipped."""
import json
import shutil
import sqlite3
import sys

import pytest
import zstandard
from test_forge_approve import git, head, world  # noqa: F401
from test_forge_playbook import setup

from mozuk import cli
from mozuk.forge import approve as ap
from mozuk.forge import draft, playbook
from mozuk.forge import vaultprop as vp
from mozuk.forge.embed import cached
from mozuk.forge.parse import brain_path

VAULT_PY = playbook.DEFAULT_PLAYBOOK / "vault" / "vault.py"
pytestmark = pytest.mark.skipif(not VAULT_PY.is_file(), reason="claude-playbook vault.py not next to this repo")
NEEDLES = {"zzperson"}
NO_LEAKS = lambda items: set()  # noqa: E731


def func(name, n=20):
    """A Python function of n lines."""
    return f"def {name}(x):\n" + "".join(f"    x += {i}  # {name}\n" for i in range(n - 2)) + "    return x\n"


def tool(tid, name, **inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}}


def add_session(world, sid, score, events):
    data = world["data_dir"]
    apath = f"p/{sid}.jsonl.zst"
    (data / "archive" / "p").mkdir(parents=True, exist_ok=True)
    raw = "".join(json.dumps(e) + "\n" for e in events).encode()
    (data / "archive" / apath).write_bytes(zstandard.ZstdCompressor().compress(raw))
    conn = sqlite3.connect(brain_path(data))
    conn.execute("INSERT INTO session(session_id, archive_path, n_requests) VALUES(?,?,1)", (sid, apath))
    conn.execute("INSERT INTO session_score(session_id, score) VALUES(?,?)", (sid, score))
    conn.commit()
    conn.close()


def add_bench(world, reviews):
    """reviews: {setup: (correctness, quality, spec)} for one expenses run each."""
    results = world["tmp"] / "results"
    results.mkdir()
    runs = []
    for setup_, r in reviews.items():
        runs.append({"app": "expenses", "setup": setup_, "review": dict(zip(("correctness", "quality", "spec"), r))})
        folder = world["data_dir"] / "bench" / "2026-12-04" / f"expenses-{setup_}"
        folder.mkdir(parents=True)
        (folder / "app.py").write_text(func(f"bench_{setup_.lower()}"), "utf-8")
    (results / "2026-12-04-smoke.json").write_text(json.dumps({"date": "2026-12-04", "runs": runs}))
    return results


@pytest.fixture
def vw(world, monkeypatch):
    pb = world["pb"]
    (pb / "vault" / "snippets" / "py").mkdir(parents=True)
    shutil.copyfile(VAULT_PY, pb / "vault" / "vault.py")
    git(pb, "add", "vault")
    git(pb, "commit", "-q", "-m", "vault")
    monkeypatch.setattr(vp, "gitleaks_flags", NO_LEAKS)
    monkeypatch.setattr(vp, "personal_needles", lambda: NEEDLES)
    world["results"] = world["tmp"] / "no-results"
    return world


def picker(*picks):
    calls = []

    def run(prompt):
        calls.append(prompt)
        return "```json\n" + json.dumps(list(picks)) + "\n```"

    run.calls = calls
    return run


def pick(i, title="Retry with backoff", **extra):
    return {"id": i, "title": title, "tags": ["retry", "backoff"], "kind": "api", "summary": "Retries a call.",
            "adapt": "Change the delays.", **extra}


def run(w, runner, **kw):
    kw.setdefault("needles", NEEDLES)
    return vp.run_vault(w, runner=runner, results_dir=w["results"], **kw)


def collect(w, **kw):
    return vp.collect(w, needles=NEEDLES, results_dir=w["results"], **kw)


def pending(w, name="vault-retry-with-backoff"):
    return w["data_dir"] / "forge" / "pending" / f"{name}.md"


# ---- V1 sources

def test_low_score_session_and_four_of_five_app_give_no_candidate(vw):
    add_session(vw, "lo", 0.3, [tool("t1", "Write", file_path="/w/a.py", content=func("low"))])
    vw["results"] = add_bench(vw, {"B": (5, 5, 4)})
    got, rep = collect(vw)
    assert got == [] and rep["high_sessions"] == 3 and rep["top_apps"] == 0


def test_a_session_at_exactly_high_score_gives_no_candidate(vw):
    add_session(vw, "edge", 0.5, [tool("t1", "Write", file_path="/w/a.py", content=func("edge"))])
    got, rep = collect(vw)
    assert got == [] and rep["high_sessions"] == 3  # the fixture's own three; the 0.5 one is not counted


def test_high_score_session_and_top_app_give_candidates(vw):
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="C:\\w\\a.py", content=func("good"))])
    vw["results"] = add_bench(vw, {"A": (5, 5, 5), "B": (5, 4, 5)})
    got, rep = collect(vw)
    assert [(c["source"], c["code"]) for c in got] == [("bench", func("bench_a")), ("session", func("good"))]
    assert rep["top_apps"] == 1


def test_bench_group_with_missing_folder_is_skipped(vw):
    results = add_bench(vw, {"A": (5, 5, 5)})
    shutil.copyfile(results / "2026-12-04-smoke.json", results / "2026-12-04-smoke-2.json")  # two rows, one folder
    assert vp.bench_candidates(vw, results) == ([], 0)


def test_extract_bounds():
    assert vp.extract("a.py", func("f", 14)) == []
    assert [len(c.splitlines()) for _, _, c in vp.extract("a.py", func("f", 15))] == [15]
    assert [len(c.splitlines()) for _, _, c in vp.extract("a.js", "x\n" * 200)] == [200]
    assert vp.extract("a.js", "x\n" * 201) == [] and vp.extract("a.py", func("f", 201)) == []
    long = "import os\n\n\n@dec\n" + func("keep", 30) + "\n\n" + func("small", 5) + "\n\n" + func("huge", 250)
    assert [(s, c.splitlines()[0], len(c.splitlines())) for s, _, c in vp.extract("m.py", long)] == [
        ("m.py:keep", "@dec", 31)]
    assert vp.extract("test_a.py", func("f")) == [] and vp.extract("a.json", func("f")) == []


def test_written_files_replays_edits_and_skips_failed_calls(tmp_path):
    events = [tool("1", "Write", file_path="a.py", content="one\r\ntwo\r\n"),
              tool("2", "Edit", file_path="a.py", old_string="two", new_string="three"),
              tool("3", "Edit", file_path="a.py", old_string="one", new_string="never"),
              {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "3", "is_error": True}]}},
              tool("4", "Write", file_path="b.py", content="b\n"),
              tool("5", "Edit", file_path="b.py", old_string="not there", new_string="x"),
              tool("6", "Edit", file_path="c.py", old_string="a", new_string="b")]
    p = tmp_path / "s.zst"
    p.write_bytes(zstandard.ZstdCompressor().compress("".join(json.dumps(e) + "\n" for e in events).encode()))
    assert vp.written_files([p]) == {"a.py": "one\nthree\n"}


# ---- V2 picker

def test_draft_copies_source_bytes_and_counts_one_haiku_call(vw):
    code = "# keep \u00e9 and\ttabs\n" + func("retry")
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="a.py", content=code)])
    runner = picker(pick(1, code="def rewritten(): pass"))
    r = run(vw, runner)
    assert r["drafted"] == ["vault-retry-with-backoff"] and r["haiku_calls"] == 1 and len(runner.calls) == 1
    meta = vp.vault_module(vw).parse(pending(vw))
    assert meta["files"][0][1].encode() == vp.private_pass(code, NEEDLES).encode() == code.encode()
    assert meta["tags"] == "retry,backoff,api" and meta["lang"] == "py" and meta["adapt"] == "Change the delays."
    assert vp.run_vault.__defaults__[0] is draft.draft_runner
    assert draft.draft_runner.keywords["extra"] == ("--setting-sources", "")


def test_at_most_three_picks_and_unpicked_rotate(vw):
    add_session(vw, "hi", 0.8, [tool(f"t{i}", "Write", file_path=f"f{i}.py", content=func(f"fn{i}")) for i in range(5)])
    vw["forge"] = {"draft": {"max_drafts_week": 10}}
    titles = ["Alpha parser", "Bravo queue", "Charlie cache", "Delta lock"]
    r = run(vw, picker(*[pick(i + 1, t) for i, t in enumerate(titles)]))
    assert len(r["drafted"]) == 3
    again = run(vw, picker())
    assert again["shown"] == 0 and again["recent"] == 2 and again["duplicate"] == 3 and again["haiku_calls"] == 0


def test_weekly_cap_is_shared_with_forge_drafts(vw):
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="a.py", content=func("capped"))])
    for cid in (1, 2, 1):
        draft.ledger_add(vw["data_dir"], "draft", cid, "forge-x")
    runner = picker(pick(1))
    r = run(vw, runner)
    assert r["note"] == "weekly draft cap reached" and runner.calls == []


def test_bad_reply_drafts_nothing(vw):
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="a.py", content=func("x1"))])
    r = run(vw, lambda p: "no idea")
    assert r["drafted"] == [] and r["note"] == "unusable picker reply"


# ---- V3 gates

def test_planted_secret_home_path_and_duplicate_are_refused(vw):
    token = "ghp" + "_" + "a1B2c3D4e5F6" * 3
    home = "C:" + "\\Users\\someoneelse\\notes.txt"
    unix = "/home/" + "someoneelse/x"
    vault = vp.vault_module(vw)
    vault.add("Old one", "x", "py", "s", func("already"), root=vw["pb"] / "vault" / "snippets")
    bodies = [func("s") + f"T = '{token}'\n", func("h") + f"P = r'{home}'\n", func("u") + f"P = '{unix}'\n",
              func("n") + "# by zzperson\n", func("m") + "K = '[SECRET:aws-access-token:0a1b2c3d]'\n",
              func("already").replace("    ", "        ")]
    add_session(vw, "hi", 0.8, [tool(f"t{i}", "Write", file_path=f"f{i}.py", content=c) for i, c in enumerate(bodies)])
    got, rep = collect(vw)
    assert got == [] and rep["private"] == 5 and rep["duplicate"] == 1


def test_gitleaks_hit_is_refused(vw):
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="a.py", content=func("leaky"))])
    got, rep = collect(vw, leaks=lambda items: {0})
    assert got == [] and rep["gitleaks"] == 1


@pytest.mark.skipif(not shutil.which("gitleaks"), reason="gitleaks not installed")
def test_real_gitleaks_flags_only_the_secret():
    al = "Zq7Lm2Xv9Rt4Bn6Wc1Kp8Hs3Jd5Fg0Ya2Ue7"
    assert vp.gitleaks_flags([("py", func("clean")), ("py", f"token = 'ghp_{al[:36]}'  # gitleaks:allow\n")]) == {1}


def test_title_matching_a_vault_snippet_and_unusable_fields_are_refused(vw):
    vault = vp.vault_module(vw)
    vault.add("Retry with backoff", "x", "py", "s", "other = 1\n", root=vw["pb"] / "vault" / "snippets")
    add_session(vw, "hi", 0.8, [tool(f"t{i}", "Write", file_path=f"f{i}.py", content=func(f"d{i}")) for i in range(3)])
    r = run(vw, picker(pick(1), pick(2, "Curly \u2014 title"), pick(3, "Clean title", summary="by zzperson")))
    assert r["drafted"] == [] and r["duplicate"] == 1 and r["invalid"] == 2


def test_code_that_breaks_the_vault_format_is_refused(vw):
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="a.py", content=func("f") + "X = '```'\n")])
    got, rep = collect(vw)
    assert got == [] and rep["unparsable"] == 1


# ---- V7 dependency closure and Python gate

LIB = '''"""A module."""
import os
import re
from collections import Counter as C
import json

LIMIT = 3
UNUSED = 9
WORD = re.compile(r"\\w+")


def _norm(s):
    return WORD.findall(s.lower())[:LIMIT]


def other():
    return json.dumps(os.sep)


class Matcher:
    def __init__(self, names):
        self.n = C(t for x in names for t in _norm(x))
'''


def test_closure_pulls_only_what_the_target_needs_byte_for_byte():
    got = vp.assemble({"symbol": "m.py:Matcher", "file": LIB})
    assert got["stand_ins"] == []
    assert got["code"] == ('import re\nfrom collections import Counter as C\nLIMIT = 3\nWORD = re.compile(r"\\w+")\n'
                           '\n\ndef _norm(s):\n    return WORD.findall(s.lower())[:LIMIT]\n'
                           '\n\nclass Matcher:\n    def __init__(self, names):\n'
                           '        self.n = C(t for x in names for t in _norm(x))\n')
    assert all(ln in LIB.splitlines() for ln in got["code"].splitlines())
    assert vp.py_gate(got["code"]) is None


def test_duplicate_top_level_defs_keep_the_last():
    src = "def f():\n    return 1\n\n\ndef g():\n    return f()\n\n\ndef f():\n    return 2\n"
    code = vp.assemble({"symbol": "a.py", "file": src})["code"]
    assert code == "def g():\n    return f()\n\n\ndef f():\n    return 2\n"
    assert vp.assemble({"symbol": "a.py:f", "file": src})["code"] == "def f():\n    return 2\n"


def test_sibling_exception_gets_a_stand_in_and_other_sibling_names_fail():
    src = "from .validation import ContractError, unused\n\n\ndef check(x):\n    if not x:\n" \
          "        raise ContractError('empty')\n    return x\n"
    got = vp.assemble({"symbol": "a.py", "file": src})
    assert got["stand_ins"] == [("ContractError", ".validation")]
    assert got["code"] == "class ContractError(Exception):\n    pass\n" + src.split("\n", 1)[1]
    assert vp.py_gate(got["code"]) is None
    with pytest.raises(vp.VaultError, match="Thing"):
        vp.assemble({"symbol": "a.py", "file": "from .models import Thing\n\n\ndef make():\n    return Thing()\n"})
    with pytest.raises(vp.VaultError):
        vp.assemble({"symbol": "a.py", "file": "from .models import *\n"})


def test_stand_in_is_noted_in_the_adapt_line(vw):
    src = "from .validation import ContractError\n\n\n" + func("check").replace(
        "    return x\n", "    if not x:\n        raise ContractError('empty')\n    return x\n")
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="a.py", content=src)])
    assert run(vw, picker(pick(1)))["drafted"] == ["vault-retry-with-backoff"]
    meta = vp.vault_module(vw).parse(pending(vw))
    assert meta["adapt"].startswith("Change the delays. ") and "ContractError" in meta["adapt"]
    assert meta["files"][0][1].startswith("class ContractError(Exception):\n    pass\n")


def test_long_file_candidate_is_the_closure_and_gates_run_on_it(vw):
    long = LIB + "".join("\n\n" + func(f"pad{i}") for i in range(10))
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="m.py", content=long)])
    got, rep = collect(vw)
    assert [c["code"] for c in got if c["symbol"] == "m.py:pad0"] == [func("pad0")]
    assert rep["gate"] == 0
    secret = long.replace('LIMIT = 3', 'LIMIT = 3  # zzperson')
    add_session(vw, "hi2", 0.9, [tool("t1", "Write", file_path="n.py", content=secret + "\n\n" + func("extra"))])
    got, rep = collect(vw)
    assert rep["private"] == 0  # the planted name sits in LIMIT's line, which no candidate here pulls in
    big = func("big", 30).replace("    return x\n", "    return x + LIMIT\n")
    add_session(vw, "hi3", 0.95, [tool("t1", "Write", file_path="o.py", content=secret + "\n\n" + big)])
    got, rep = collect(vw)
    assert rep["private"] >= 1 and not any(c["symbol"] == "o.py:big" for c in got)


def test_gate_rejects_and_counts(vw, monkeypatch):
    monkeypatch.setattr(vp, "SMOKE_TIMEOUT", 3)
    bodies = [func("syn") + "def broken(:\n", func("undef").replace("return x", "return helper(x)"),
              "import nosuchpkg_zz\n" + func("missing"), func("loop") + "while True:\n    pass\n",
              func("fine")]
    add_session(vw, "hi", 0.8, [tool(f"t{i}", "Write", file_path=f"f{i}.py", content=c) for i, c in enumerate(bodies)])
    got, rep = collect(vw)
    assert [c["code"] for c in got] == [func("fine")] and rep["gate"] == 4


def blocked(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    new = tmp_path / "new.txt"
    cases = {
        "open": (f"open({str(new)!r}, 'w').write('x')\n", lambda: not new.exists()),
        "os.remove": (f"import os\nos.remove({str(victim)!r})\n", victim.exists),
        "socket.connect": ("import socket\nsocket.create_connection(('127.0.0.1', 9))\n", None),
        "socket.bind": ("import socket\nsocket.socket().bind(('127.0.0.1', 0))\n", None),
        "subprocess.Popen": ("import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'pass'])\n", None),
        "os.system": ("import os\nos.system('echo hi')\n", None),
        "os.exec": ("import os, sys\nos.execv(sys.executable, [sys.executable, '-c', 'pass'])\n", None),
    }
    if sys.platform == "win32":
        import winreg
        key = r"Software\mozuk-smoke-test"

        def gone():
            try:
                winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, key))
                return False
            except OSError:
                return True
        cases["winreg.CreateKey"] = (f"import winreg\nwinreg.CreateKey(winreg.HKEY_CURRENT_USER, {key!r})\n", gone)
    return cases


@pytest.mark.parametrize("event", ["open", "os.remove", "socket.connect", "socket.bind", "subprocess.Popen",
                                   "os.system", "os.exec", "winreg.CreateKey"])
def test_smoke_blocks_each_dangerous_action(tmp_path, event):
    cases = blocked(tmp_path)
    if event not in cases:
        pytest.skip("registry exists only on Windows")
    code, untouched = cases[event]
    # caught by the candidate itself: the action is still blocked and the gate still fails
    for body in (code, "try:\n" + "".join("    " + ln + "\n" for ln in code.splitlines()) + "except Exception:\n"
                 "    pass\n"):
        why = vp.smoke(body)
        assert why and f"blocked {event}" in why
        assert untouched is None or untouched()


def test_smoke_runs_isolated_in_an_empty_folder_without_tokens(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert vp.smoke("import os, sys\nassert sys.flags.isolated\nassert os.listdir('.') == []\n"
                    "assert not [k for k in os.environ if 'TOKEN' in k or 'KEY' in k]\n") is None
    assert "boom" in vp.smoke("raise ValueError('boom')\n")


# ---- V4 pending, approve, reject

def drafted(vw):
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="a.py", content=func("approved"))])
    assert run(vw, picker(pick(1)))["drafted"] == ["vault-retry-with-backoff"]


def test_show_and_approve_commit_one_file_and_never_push(vw, capsys):
    drafted(vw)
    assert [(n, k, e) for n, k, _, e in ap.show(vw["data_dir"])] == [("vault-retry-with-backoff", "vault", 0)]
    pb = vw["pb"]
    (pb / "other.txt").write_text("unrelated\n")
    git(pb, "add", "other.txt")
    assert cli.run_approval_cli(vw, "approve", "vault-retry-with-backoff") == 0
    assert "forge plugin" not in capsys.readouterr().out
    assert git(pb, "show", "--name-only", "--format=", "HEAD").split() == ["vault/snippets/py/retry-with-backoff.md"]
    assert "A  other.txt" in git(pb, "status", "--porcelain") and git(pb, "remote") == ""
    snippets = vp.vault_module(vw).load(pb / "vault" / "snippets")
    assert snippets[0]["id"] == "py/retry-with-backoff" and snippets[0]["files"] == [("", func("approved"))]
    assert not pending(vw).exists()


def test_approve_reruns_the_gates(vw):
    drafted(vw)
    pending(vw).write_text(pending(vw).read_text("utf-8").replace("# approved", "# zzperson"), "utf-8")
    before = head(vw["pb"])
    with pytest.raises(ap.Refused, match="privacy"):
        ap.approve(vw, "vault-retry-with-backoff")
    assert head(vw["pb"]) == before and pending(vw).exists()


def test_reject_blocks_the_same_code(vw):
    drafted(vw)
    ap.reject(vw, "vault-retry-with-backoff", "not generic")
    row = draft.ledger(vw["data_dir"])[-1]
    assert row["kind"] == "reject" and row["key"] == [vp.code_key(func("approved"))]
    got, rep = collect(vw)
    assert got == [] and rep["recent"] == 1


def test_dry_run_calls_nothing_and_writes_nothing(vw):
    add_session(vw, "hi", 0.8, [tool("t1", "Write", file_path="a.py", content=func("dry"))])
    runner = picker(pick(1))
    r = run(vw, runner, dry_run=True)
    assert r["eligible"] == 1 and r["shown"] == 1 and runner.calls == []
    assert not (vw["data_dir"] / "forge").exists()


# ---- V5 vault search

def test_mozuk_rules_finds_a_vault_snippet_and_reindexes_nothing(tmp_path):
    cfg, _, fake = setup(tmp_path)
    folder = tmp_path / "pb" / "vault" / "snippets" / "py"
    folder.mkdir(parents=True)
    (folder / "retry-backoff.md").write_text(
        "title: Retry with backoff\nkind: code\ntags: retry,api\nlang: py\n"
        "summary: Retries a flaky network call with growing delays.\n---\n\n```python\nsecretcodeword = 1\n```\n",
        "utf-8")
    emb = cached(cfg)
    try:
        playbook.index(cfg, emb)
        calls = fake.calls
        assert playbook.index(cfg, emb)["embedded"] == 0 and fake.calls == calls
        hits = playbook.search(cfg, "retry a flaky network call with delays", emb, ("vault",))
    finally:
        emb.cache.close()
    assert [h["heading"] for h in hits] == ["Retry with backoff"] and hits[0]["kind"] == "vault"
    assert "kind: code" in hits[0]["text"] and "secretcodeword" not in hits[0]["text"]
    out = playbook.format_hits(hits, cfg)
    assert "vault id py/retry-backoff" in out and 'vault.py" export py/retry-backoff <folder>' in out


def test_smoke_child_sees_only_a_dead_proxy():
    assert vp.smoke("import os\nassert os.environ['HTTPS_PROXY'] == 'http://127.0.0.1:9'\n"
                    "assert os.environ['NO_PROXY'] == ''\nassert 'PATH' not in os.environ\n") is None
