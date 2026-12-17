"""Hard rule (Doan, 2026-12-07): Mozuk never reads, stores or reuses Claude OAuth tokens or credentials. Claude-powered
features run only through the user's own installed `claude` CLI or an API key the user provides. This test fails if
any shipped code names a Claude credential file, keychain entry or token field, or reads the keyring for anything but
Mozuk's own entries."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIRS = ("src", "scripts", "docs")
FORBIDDEN = re.compile(
    r"\.credentials|Claude Code-credentials|claudeAiOauth|oauthAccount|oauth_?token|access_?token|refresh_?token|"
    r"sessionKey|ANTHROPIC_AUTH_TOKEN|CLAUDE_CODE_OAUTH_TOKEN",
    re.I,
)
KEYRING_CALL = re.compile(r"keyring\.(?:get|set|delete)_password\(\s*([^,]+),")
OWN_SERVICE = {"SERVICE", '"mozuk"', "'mozuk'"}


def _files():
    for d in DIRS:
        for p in (ROOT / d).rglob("*"):
            if p.is_file() and p.suffix in (".py", ".js", ".mjs", ".ts", ".json", ".toml", ".ps1", ".sh", ".cmd"):
                yield p


def test_no_code_reads_claude_credentials_or_tokens():
    bad = [f"{p.relative_to(ROOT)}:{i}" for p in _files()
           for i, line in enumerate(p.read_text("utf-8", errors="replace").splitlines(), 1) if FORBIDDEN.search(line)]
    assert bad == [], f"Claude credential or token reference: {bad}"


def test_keyring_is_only_used_for_mozuks_own_entries():
    bad = [f"{p.relative_to(ROOT)}: {m.group(1)}" for p in _files()
           for m in KEYRING_CALL.finditer(p.read_text("utf-8", errors="replace")) if m.group(1).strip() not in OWN_SERVICE]
    assert bad == [], f"keyring read outside Mozuk's service: {bad}"


def test_the_guard_catches_a_credentials_read():
    assert FORBIDDEN.search('open(Path.home() / ".claude" / ".credentials.json")')
    assert FORBIDDEN.search('data["claudeAiOauth"]["accessToken"]')
    assert not FORBIDDEN.search('servers = cfg.get("mcpServers")')
