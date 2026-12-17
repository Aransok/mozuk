"""Per-job RAM floors: suite 2.2 GB, history eval 2.6 GB, history index 3.8 GB (measured peak + 0.7 GB)."""
from mozuk import cli, history_eval, history_index, ram

GB = 1024 ** 3


def test_refusal_below_floor_names_the_override():
    msg = ram.refusal("mozuk history eval", "--ignore-ram", free=lambda: 2.74 * GB)
    assert "2.74 GB RAM free, 3 GB needed" in msg and "--ignore-ram" in msg
    assert ram.refusal("x", "--ignore-ram", free=lambda: 3 * GB) is None


def test_suite_guard_only_for_full_runs(tmp_path):
    low = lambda: 1 * GB  # noqa: E731
    (tmp_path / "tests").mkdir()
    for args in ([str(tmp_path)], [str(tmp_path / "tests")]):
        assert "full test suite refused" in ram.suite_refusal(args, tmp_path, False, low), args
    assert ram.suite_refusal([str(tmp_path / "tests" / "test_a.py")], tmp_path, False, low) is None
    assert ram.suite_refusal([str(tmp_path)], tmp_path, True, low) is None
    assert ram.suite_refusal([str(tmp_path)], tmp_path, False, lambda: 2.3 * GB) is None
    assert "2.2 GB needed" in ram.suite_refusal([str(tmp_path)], tmp_path, False, lambda: 2.1 * GB)


def test_eval_cli_refuses_below_floor_unless_overridden(monkeypatch, capsys, tmp_path):
    ran = []
    monkeypatch.setattr(ram, "free_ram", lambda: 1 * GB)
    monkeypatch.setattr(cli, "load_config", lambda: {"data_dir": tmp_path})
    monkeypatch.setattr(history_eval, "run_cli", lambda cfg, mode, held=False: ran.append(mode) or 0)
    assert cli.main(["history", "eval", "--mode", "all"]) == 2
    assert "mozuk history eval refused" in capsys.readouterr().err and ran == []
    assert cli.main(["history", "eval", "--mode", "all", "--ignore-ram"]) == 0 and ran == ["all"]
    monkeypatch.setattr(ram, "free_ram", lambda: 2.7 * GB)
    assert cli.main(["history", "eval", "--mode", "all"]) == 0


def test_index_cli_refuses_below_the_keyword_floor_and_runs_between_the_floors(monkeypatch, capsys, tmp_path):
    ran = []
    monkeypatch.setattr(cli, "load_config", lambda: {"data_dir": tmp_path})
    monkeypatch.setattr(history_index, "run_cli", lambda cfg, args: ran.append(args.history_cmd) or 0)
    monkeypatch.setattr(ram, "free_ram", lambda: 0.9 * GB)  # under the keyword-only floor (1 GB): refuse
    assert cli.main(["history", "index"]) == 2
    assert "1 GB needed" in capsys.readouterr().err and ran == []
    assert cli.main(["history", "index", "--ignore-ram"]) == 0 and ran == ["index"]
    ran.clear()
    monkeypatch.setattr(ram, "free_ram", lambda: 3.7 * GB)  # over it, under the 3.8 GB embedding floor: runs keyword-only
    assert cli.main(["history", "index"]) == 0 and ran == ["index"]


VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                             50000.
Pages inactive:                           20000.
Pages speculative:                         1000.
Pages purgeable:                            500.
"""


def test_darwin_free_counts_reusable_pages():
    from mozuk import ram
    assert ram.darwin_free(lambda: VM_STAT) == (10000 + 20000 + 1000 + 500) * 16384


def test_darwin_free_unreadable_never_refuses():
    from mozuk import ram

    def boom():
        raise OSError("no vm_stat")
    assert ram.darwin_free(boom) == ram.UNKNOWN_FREE
    assert ram.darwin_free(lambda: "garbage") == ram.UNKNOWN_FREE
    assert ram.refusal("x", "--ignore-ram", free=lambda: ram.UNKNOWN_FREE) is None


def test_free_ram_survives_missing_sysconf(monkeypatch):
    from mozuk import ram

    def bad(name):
        raise ValueError("unrecognized configuration name")
    monkeypatch.setattr(ram.sys, "platform", "linux")
    monkeypatch.setattr(ram.os, "sysconf", bad, raising=False)  # Windows has no os.sysconf
    if ram.os.name != "nt":
        assert ram.free_ram() == ram.UNKNOWN_FREE


def test_free_ram_uses_vm_stat_on_darwin(monkeypatch):
    from mozuk import ram
    if ram.os.name == "nt":
        return
    monkeypatch.setattr(ram.sys, "platform", "darwin")
    monkeypatch.setattr(ram, "_vm_stat", lambda: VM_STAT)
    assert ram.free_ram() == 31500 * 16384
