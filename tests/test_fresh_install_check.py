import importlib.util
import json
import os
import tempfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "fresh_install_check.py"
if not SCRIPT.is_file():
    pytest.skip("scripts/fresh_install_check.py is not in this tree", allow_module_level=True)
spec = importlib.util.spec_from_file_location("fresh_install_check", SCRIPT)
fic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fic)


def test_fake_env_points_every_home_variable_at_the_fake_user_and_clears_real_data_variables(tmp_path):
    real = {"PATH": os.pathsep.join(["C:\\x"]), "MOZUK_DATA": "C:\\real\\data", "MOZUK_CONFIG": "C:\\real\\c.toml",
            "CLAUDE_CODE_SESSION_ID": "abc", "CLAUDE_PROJECT_DIR": "C:\\real", "CLAUDE_CONFIG_DIR": "C:\\real\\.claude",
            "USERPROFILE": "C:\\Users\\real"}
    env = fic.fake_env(tmp_path, real=real)
    user = fic.user_dir(tmp_path)
    assert Path(env["USERPROFILE"]) == Path(env["HOME"]) == user
    assert Path(env["APPDATA"]).is_relative_to(user) and Path(env["LOCALAPPDATA"]).is_relative_to(user)
    assert Path(env["CLAUDE_CONFIG_DIR"]) == user / ".claude"
    for k in fic.CLEARED:
        if k != "MOZUK_BACKUP_REPO":
            assert k not in env
    assert Path(env["MOZUK_BACKUP_REPO"]) == user / "mozuk-backup"  # never the machine-wide default
    assert "C:\\real" not in " ".join(env.values())


def test_fake_user_name_is_a_unique_token_not_a_common_word():
    base = Path(tempfile.mkdtemp(prefix=fic.PREFIX))
    try:
        name = fic.user_dir(base).name
        assert len(name) >= 8 and name != "user"
        assert base.name.removeprefix(fic.PREFIX).replace("_", "q").lower() in name
        assert fic.user_dir(base).parent == base
    finally:
        base.rmdir()


def test_path_drops_every_folder_that_holds_a_mozuk_launcher(tmp_path):
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    (bad / "mozuk.exe").write_bytes(b"")
    assert fic.clean_path(os.pathsep.join([str(good), str(bad)])) == [str(good)]


def test_inside_and_overlap_guard_for_real_paths(tmp_path):
    assert fic.inside(tmp_path / "a" / "b", tmp_path) and fic.inside(tmp_path, tmp_path)
    assert not fic.inside(tmp_path, tmp_path / "a") and not fic.inside(tmp_path / "ab", tmp_path / "a")
    paths = fic.real_user_paths({"USERPROFILE": str(tmp_path), "MOZUK_DATA": str(tmp_path / "d")})
    assert tmp_path / ".claude" in paths and tmp_path / ".mozuk" in paths and tmp_path / "d" in paths


def test_delete_guard_only_accepts_a_folder_this_script_made(tmp_path):
    made = Path(tempfile.mkdtemp(prefix=fic.PREFIX))
    try:
        assert not fic.safe_to_delete(made)  # no marker yet
        (made / fic.MARKER).write_text("x")
        assert fic.safe_to_delete(made)
        fic.delete_tree(made)
        assert not made.exists()
    finally:
        if made.exists():
            fic.delete_tree(made) if fic.safe_to_delete(made) else None
    other = tmp_path / "not-ours"
    other.mkdir()
    (other / fic.MARKER).write_text("x")
    assert not fic.safe_to_delete(other)  # wrong prefix
    assert not fic.safe_to_delete(Path.home())
    with pytest.raises(fic.Fail):
        fic.delete_tree(other)
    assert other.exists()


def test_fake_transcript_has_the_last_ask_the_handoff_should_show():
    rows = [json.loads(x) for x in fic.fake_transcript("C:/p/my project", "s1").splitlines()]
    assert [r["type"] for r in rows] == ["user", "assistant", "user"]
    assert "pineapple" in rows[-1]["message"]["content"] and rows[0]["cwd"] == "C:/p/my project"
