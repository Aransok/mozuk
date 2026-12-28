"""The generic rule leaves code alone, but never a password that only looks like a call. Made-up values only."""
import json

import pytest

from mozuk.scrub import scrub_text

HIDDEN = [
    # value, line ({v} is the value)
    ("Zq7Zq7(Zq7Zq7pw", 'password = "{v}"'),
    ("Kx9mTr(4vLp2Qw8n", "DB_PASSWORD={v}"),
    ("Ab3dEf6(Hj9KlMn2Pq", '{{"api_key": "{v}"}}'),
    ("@(9fK2mQ7xLp4Rz8", 'token: "{v}"'),
    ("(get-9fK2mQ7xLp4", "secret = {v}"),
    ("Kx9mTr(4vLp2Qw8n", "password = {v}"),
    # letters only: in quotes, .env, YAML
    ("Summer(winter", 'password = "{v}"'),
    ("Summer(winter", "password = '{v}'"),
    ("Summer(winter", "DB_PASSWORD={v}"),
    ("Summer(winter", "export DB_PASSWORD={v}"),
    ("Summer(winter", "DB_PASSWORD: {v}"),
    ("@(summerwinter", 'token: "{v}"'),
    ("(get-summerwinter", 'token: "{v}"'),
    # other brackets
    ("Zq7Zq7[Zq7Zq7pw", 'password = "{v}"'),
    ("Zq7Zq7{{Zq7Zq7pw", 'password = "{v}"'),
    ("Kx9mTr[4vLp2Qw8n", "DB_PASSWORD={v}"),
    ("Kx9mTr{{4vLp2Qw8n", "DB_PASSWORD={v}"),
    ("Summer[winter", 'password = "{v}"'),
    ("Summer{{winter", 'password = "{v}"'),
    ("Summer[winter", "DB_PASSWORD={v}"),
    ("Summer{{winter", "DB_PASSWORD={v}"),
]
CODE = [
    "password = get_password(user)",  # secret-gate: allow
    "password = config.get_password(user)",  # secret-gate: allow
    "token = os.environ.get(NAME)",
    "api_key: getKey(user)",  # secret-gate: allow
    "API_KEY = load_key(path)",  # secret-gate: allow
    "secret = getpass.getpass()",  # secret-gate: allow
    "$keys=@((Get-Content $f -Raw | ConvertFrom-Json).Keys)",
    "$tokens = @(Get-ChildItem -Recurse)",
    "$keys=(Get-Content $f -Raw).Keys",
]


@pytest.mark.parametrize("wrap", [lambda s: s, json.dumps, lambda s: json.dumps(json.dumps(s))],
                         ids=["plain", "json", "escaped-json"])
@pytest.mark.parametrize("value,line", HIDDEN)
def test_a_password_that_looks_like_a_call_is_hidden(value, line, wrap):
    value = value.replace("{{", "{")
    text = wrap(line.replace("{v}", value).replace("{{", "{").replace("}}", "}"))
    assert value in text
    out, counts = scrub_text(text)
    assert value not in out and counts


@pytest.mark.parametrize("wrap", [lambda s: s, json.dumps], ids=["plain", "json"])
@pytest.mark.parametrize("line", CODE)
def test_normal_code_stays_readable(line, wrap):
    assert scrub_text(wrap(line)) == (wrap(line), {})
