"""mozuk setup (specs/mozuk-setup.md R10): fake home, fake runner; the real claude and ollama CLIs never run."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from mozuk import setup_cmd


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    proj = h / ".claude" / "projects" / "p1"
    proj.mkdir(parents=True)
    (proj / "s1.jsonl").write_text('{"type":"user"}\n' * 50, encoding="utf-8")
    (h / ".claude" / "settings.json").write_text('{"model": "opus"}\n', encoding="utf-8")
    for var in ("MOZUK_CONFIG", "MOZUK_DATA", "MOZUK_PROJECTS", "MOZUK_CLAUDE_HOME", "MOZUK_BACKUP_REPO"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    return h


class Runner:
    """Answers like the CLIs: lists are empty until an add ran; fail names an add to fail."""

    ADDS = {"plugin marketplace add Aransok/mozuk": ("plugin marketplace list", "mozuk"),
            "plugin install mozuk@mozuk": ("plugin list", "mozuk@mozuk"),
            "mcp add --transport stdio --scope user mozuk -- mozuk-mcp": ("mcp list", "mozuk"),
            "pull bge-m3": ("list", "bge-m3")}

    def __init__(self, fail=()):
        self.calls, self.fail, self.have = [], set(fail), {}

    def __call__(self, args, **kw):
        self.calls.append(args[1:])
        a = " ".join(args[1:])
        if a in self.fail:
            return SimpleNamespace(returncode=1, stdout="", stderr="boom")
        if a in self.ADDS:
            lst, item = self.ADDS[a]
            self.have[lst] = item
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        return SimpleNamespace(returncode=0, stdout=self.have.get(a, ""), stderr="")


def make(home, answers="y", runner=None, which=("claude", "ollama"), **kw):
    lines, said = iter(answers) if isinstance(answers, list) else None, []

    def ask(q):
        if lines:
            return next(lines)
        return "" if "Data folder" in q else answers  # blank keeps the default folder

    s = setup_cmd.Setup(ask=ask, out=said.append, runner=runner or Runner(), tty=True,
                        which=lambda n: f"/bin/{n}" if n in which else None,
                        importer=lambda: 0, doctor=lambda cfg: said.append("DOCTOR"), **kw)
    return s, said


def adds(runner):
    return [c for c in runner.calls if c[-1] != "list" and c != ["list"]]


def test_every_step_yes(home):
    r = Runner()
    s, said = make(home, answers="y", runner=r)
    assert s.main() == 0
    assert json.loads((home / ".claude" / "settings.json").read_text())["cleanupPeriodDays"] == 3650
    assert json.loads((home / ".claude" / "settings.json.bak").read_text()) == {"model": "opus"}
    assert (home / ".claude" / "rules").is_dir()
    assert ["plugin", "install", "mozuk@mozuk"] in r.calls and ["pull", "bge-m3"] in r.calls
    assert ["mcp", "add", "--transport", "stdio", "--scope", "user", "mozuk", "--", "mozuk-mcp"] in r.calls
    text = "\n".join(said)
    assert "history import    done" in text and "DOCTOR" in text and "What happens now" in text


def test_every_step_no_changes_nothing(home):
    before = (home / ".claude" / "settings.json").read_text()
    r = Runner()
    s, said = make(home, answers="n", runner=r)
    assert s.main() == 0
    assert (home / ".claude" / "settings.json").read_text() == before
    assert not (home / ".claude" / "rules").exists() and not (home / ".mozuk" / "config.toml").exists()
    assert adds(r) == []
    assert "history import    skipped" in "\n".join(said)


def test_dry_run_changes_nothing_and_prints_the_plan(home):
    r = Runner()
    s, said = make(home, answers="y", runner=r, dry=True)
    assert s.main() == 0
    assert "cleanupPeriodDays" not in (home / ".claude" / "settings.json").read_text()
    assert adds(r) == [] and not (home / ".claude" / "rules").exists()
    assert sum("(dry run) would ask" in x for x in said) >= 5


def test_yes_flag_answers_without_asking(home):
    def ask(q):
        raise AssertionError("asked: " + q)
    s = setup_cmd.Setup(yes=True, ask=ask, out=lambda x: None, runner=Runner(), tty=False,
                        which=lambda n: f"/bin/{n}", importer=lambda: 0, doctor=lambda cfg: None)
    assert s.main() == 0
    assert json.loads((home / ".claude" / "settings.json").read_text())["cleanupPeriodDays"] == 3650


def test_rerun_after_success_is_all_already_set_and_makes_no_second_backup(home):
    r = Runner()
    make(home, answers="y", runner=r)[0].main()
    bak = home / ".claude" / "settings.json.bak"
    stamp = bak.stat().st_mtime_ns
    r.calls.clear()
    s, said = make(home, answers="y", runner=r)
    assert s.main() == 0
    text = "\n".join(said)
    assert "cleanupPeriodDays already set" in text
    assert text.count("already set") >= 5  # 3 claude steps, cleanup, bge-m3
    assert bak.stat().st_mtime_ns == stamp
    assert [c for c in adds(r) if c[0] in ("plugin", "mcp", "pull")] == []


def test_claude_missing_prints_the_commands_and_goes_on(home):
    s, said = make(home, which=("ollama",))
    assert s.main() == 0
    text = "\n".join(said)
    assert "claude plugin marketplace add Aransok/mozuk" in text and "plugin and MCP    skipped" in text
    assert "DOCTOR" in text


def test_one_failing_step_prints_the_hand_command_and_later_steps_run(home):
    r = Runner(fail={"plugin install mozuk@mozuk"})
    s, said = make(home, runner=r)
    assert s.main() == 1
    text = "\n".join(said)
    assert "failed" in text and "run by hand: claude plugin install mozuk@mozuk" in text
    assert ["mcp", "add", "--transport", "stdio", "--scope", "user", "mozuk", "--", "mozuk-mcp"] in r.calls
    assert "history import    done" in text


def test_settings_with_comments_left_alone(home):
    p = home / ".claude" / "settings.json"
    p.write_text('{\n  // my comment\n  "model": "opus"\n}\n', encoding="utf-8")
    before = p.read_text()
    s, said = make(home)
    assert s.main() == 1
    assert p.read_text() == before
    assert 'run by hand: set "cleanupPeriodDays": 3650' in "\n".join(said)


def test_no_terminal_and_no_yes_exits_2_without_changes(home):
    s = setup_cmd.Setup(ask=lambda q: "y", out=lambda x: None, runner=Runner(), tty=False, which=lambda n: None)
    assert s.main() == 2
    assert "cleanupPeriodDays" not in (home / ".claude" / "settings.json").read_text()


def test_data_folder_answer_written_to_config_other_lines_kept(home):
    cfg = home / ".mozuk" / "config.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('images = "keep"\n\n[history]\ndata_dir = "not-top-level"\n', encoding="utf-8")
    new = home / "elsewhere"
    s, said = make(home, answers=[str(new)] + ["n"] * 20)
    s.yes = False
    s.confirm = lambda q: True  # yes to the data folder write; the rest is covered above
    s.main()
    text = cfg.read_text()
    assert text.splitlines()[0] == f'data_dir = "{new.as_posix()}"'
    assert 'images = "keep"' in text and 'data_dir = "not-top-level"' in text


def test_ollama_missing_gives_the_link_for_this_os(home):
    for plat, part in (("win32", "windows"), ("darwin", "mac"), ("linux", "linux")):
        s, said = make(home, answers="n", which=("claude",), platform=plat)
        s.main()
        assert f"https://ollama.com/download/{part}" in "\n".join(said)


def test_timeout_is_a_failed_step_not_a_crash(home):
    def runner(args, **kw):
        raise subprocess.TimeoutExpired(args, 1)
    s, said = make(home, runner=runner)
    assert s.main() == 1
    assert "TimeoutExpired - run by hand" in "\n".join(said)


def test_existing_archive_and_rules_are_already_set_without_asking(home):
    make(home, answers="y")[0].main()
    sid = home / ".mozuk" / "data" / "archive" / "2026" / "12" / "s1"
    sid.mkdir(parents=True)
    (sid / "s1.jsonl.zst").write_bytes(b"x")
    s, said = make(home, answers="y")
    s.importer = lambda: pytest.fail("import ran again")
    assert s.main() == 0
    text = "\n".join(said)
    assert "rules pack        already set" in text and "history import    already set" in text


def test_yes_or_no_typed_at_the_folder_prompt_keeps_the_default(home):
    for typed in ("y", "No"):
        s, said = make(home, answers=[typed] + ["n"] * 20)
        s.main()
        assert not (home / ".mozuk" / "config.toml").exists()


def _setup_with(home, reply_to_cleanup):
    said = []

    def ask(q):
        if "cleanupPeriodDays" in q:
            said.append("ASK " + q)
            return reply_to_cleanup
        return "" if "Data folder" in q else "n"

    s = setup_cmd.Setup(ask=ask, out=said.append, runner=Runner(), tty=True, which=lambda n: None,
                        importer=lambda: 0, doctor=lambda cfg: None)
    return s, said


def test_cleanup_number_answer_sets_that_many_days_and_the_warning_comes_first(home):
    s, said = _setup_with(home, "90")
    assert s.main() == 0
    assert json.loads((home / ".claude" / "settings.json").read_text())["cleanupPeriodDays"] == 90
    text = "\n".join(said)
    assert "stay unscrubbed" in text and "kept whatever the value is" in text
    assert text.index("stay unscrubbed") < text.index("ASK ")
    assert "cleanupPeriodDays done" in text


def test_cleanup_bad_answers_change_nothing_and_setup_goes_on(home):
    before = (home / ".claude" / "settings.json").read_text()
    s, said = _setup_with(home, "-3")
    assert s.main() == 0
    assert (home / ".claude" / "settings.json").read_text() == before
    assert "cleanupPeriodDays skipped" in "\n".join(said)


def test_cleanup_under_30_days_warns(home):
    s, said = _setup_with(home, "10")
    s.main()
    assert any("below Claude Code's own default of 30" in x for x in said)
    assert json.loads((home / ".claude" / "settings.json").read_text())["cleanupPeriodDays"] == 10
