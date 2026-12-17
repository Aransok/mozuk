"""F7: a prompt a program sent (claude -p, SDK scripts, notifications) is not a user request."""
import pytest
from conftest import user

from mozuk.forge.parse import user_request_text


def _line(**extra):
    return {**user("s", "fix the login bug"), **extra}


@pytest.mark.parametrize("extra", [
    {"promptSource": "sdk"},                                         # scripted claude -p, no human origin
    {"promptSource": "sdk", "origin": {"kind": "task-notification"}},
    {"origin": {"kind": "peer"}},
])
def test_program_prompts_are_skipped(extra):
    assert user_request_text(_line(**extra)) is None


@pytest.mark.parametrize("extra", [
    {},                                                              # older transcripts carry neither field
    {"promptSource": "sdk", "origin": {"kind": "human"}},            # the VS Code extension
    {"promptSource": "typed", "origin": {"kind": "human"}},          # the terminal
    {"promptSource": "typed"},
])
def test_human_prompts_are_kept(extra):
    assert user_request_text(_line(**extra)) == "fix the login bug"


def test_injected_chrome_block_is_not_request_text():
    """The browser extension adds its own text block before what the user typed (100 real requests)."""
    boiler = "<browser_instruction># Claude in Chrome browser automation\n\nYou have access to tools.\n</browser_instruction>"
    line = {"type": "user", "origin": {"kind": "human"}, "promptSource": "sdk",
            "message": {"content": [{"type": "text", "text": boiler}, {"type": "text", "text": "continue"}]}}
    assert user_request_text(line) == "continue"
    line["message"]["content"] = [{"type": "text", "text": boiler}]
    assert user_request_text(line) is None
    own = "<browser_instruction>open the dashboard</browser_instruction>"  # not the extension's boilerplate
    line["message"]["content"] = own
    assert user_request_text(line) == own
