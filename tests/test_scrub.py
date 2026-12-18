"""R4, R14: secret scrubber. Every fake secret is built at runtime from split
literals so no secret-shaped string is committed (gitleaks stays clean)."""
import json
import random
import re
import string

from conftest import tool_result
from mozuk.scrub import scrub_file, scrub_text

MARK = re.compile(r"\[SECRET:[a-z-]+:[0-9a-f]{8}\]")
AL = string.ascii_letters + string.digits
UP = string.ascii_uppercase + string.digits
r = random.SystemRandom()


def rs(chars, k):
    return "".join(r.choice(chars) for _ in range(k))


def fakes():
    """One runtime-generated fake per rule type."""
    return {
        "github": "gh" + "p_" + rs(AL, 36),
        "github-pat": "github" + "_pat_" + rs(AL, 40),
        "aws": "AS" + "IA" + rs(UP, 16),
        "anthropic": "sk-" + "ant-" + "api03-" + rs(AL, 40),
        "openai": "sk" + "-" + rs(AL, 48),
        "stripe": "sk_" + "live_" + rs(AL, 24),
        "slack": "xo" + "xb-" + rs(string.digits, 12) + "-" + rs(AL, 24),
        "google-api": "AI" + "za" + rs(AL, 35),
        "jwt": "ey" + "J" + rs(AL, 20) + ".ey" + "J" + rs(AL, 30) + "." + rs(AL, 40),
        "pem": "-----BEGIN RSA " + "PRIVATE KEY-----\n" + rs(AL, 64) + "\n" + rs(AL, 40)
               + "\n-----END RSA " + "PRIVATE KEY-----",
        "dburl": "mysql" + "://admin:" + rs(AL, 12) + "@db.local:3306/x",
        "generic": "DB_PASS" + "WORD=" + rs(AL, 14) + "9",
    }


def forms(val):
    """The value as it may sit on disk: raw, JSON-escaped, newline-flattened."""
    return {val, json.dumps(val)[1:-1], val.replace("\n", " ")}


def secret_part(typ, val):
    # connection-string and generic rules replace only the password / value
    return val.split("://")[1].split(":")[1].split("@")[0] if typ == "dburl" else val.split("=")[-1] if typ == "generic" else val


def test_r4_twenty_planted_secrets_all_replaced(projects_tree, plant_secrets):
    planted = plant_secrets(projects_tree, 20)
    total = {}
    for f in projects_tree.project.rglob("*"):
        if f.is_file():
            for k, v in scrub_file(f).items():
                total[k] = total.get(k, 0) + v
    text = "".join(f.read_text(encoding="utf-8") for f in projects_tree.project.rglob("*")
                   if f.is_file() and f.suffix != ".png")
    for _, val, typ in planted:
        for form in forms(val):
            assert form not in text, typ
    assert len(MARK.findall(text)) >= 20
    assert sum(v for k, v in total.items() if not k.startswith("_")) >= 20
    # counts only: no value appears anywhere in the returned log
    assert not any(val in repr(total) for _, val, _ in planted)


def test_every_rule_type_in_raw_and_json_text():
    for typ, val in fakes().items():
        for text in ("note " + val + " end", json.dumps({"content": "x\n" + val + "\ny"})):
            out, counts = scrub_text(text)
            assert secret_part(typ, val) not in out and json.dumps(secret_part(typ, val))[1:-1] not in out, typ
            assert sum(counts.values()) == 1, (typ, counts)
            if text.startswith("{"):
                json.loads(out)  # still valid JSON, escapes intact


def test_r14_tool_results_subagent_and_journal(projects_tree):
    f = fakes()
    big, agent, journal = (projects_tree.tool_results / "big.txt", projects_tree.agent_jsonl[0],
                           projects_tree.wf_dir / "journal.jsonl")
    plants = [(big, f["aws"], "row x " + f["aws"] + " tail\n"),
              (agent, f["github"], json.dumps(tool_result(projects_tree.sid, "toolu_x", "out " + f["github"] + " ok")) + "\n"),
              (journal, f["pem"], json.dumps({"event": "log", "text": "k " + f["pem"] + " z"}) + "\n")]
    for path, _, ln in plants:
        before = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text("".join(before[:1] + [ln] + before[1:]), encoding="utf-8", newline="")
    for path, val, ln in plants:
        orig = path.read_bytes().decode("utf-8").splitlines(keepends=True)
        assert sum(scrub_file(path).values()) == 1
        new = path.read_bytes().decode("utf-8").splitlines(keepends=True)
        assert len(new) == len(orig)
        changed = [i for i, (a, b) in enumerate(zip(orig, new)) if a != b]
        assert changed == [1]
        (m,) = MARK.findall(new[1])
        prefix, suffix = new[1].split(m)
        assert orig[1].startswith(prefix) and orig[1].endswith(suffix)
        assert all(form not in new[1] for form in forms(val))


def test_same_secret_same_marker_different_secret_different_marker():
    a, b = fakes()["github"], fakes()["github"]
    out, _ = scrub_text(f"{a} and {a} and {b}")
    m = MARK.findall(out)
    assert len(m) == 3 and m[0] == m[1] != m[2]


def test_no_false_positives_on_normal_transcript_text():
    sha = rs("0123456789abcdef", 40)
    line = json.dumps({"sessionId": "11111111-2222-3333-4444-555555555555", "uuid": "9f1c2d3e-4b5a-6c7d-8e9f-0a1b2c3d4e5f",
                       "text": f"commit {sha} touched C:\\work\\demo\\src\\mozuk\\scrub\\__init__.py and "
                               "tests/test_scrub.py, see the key idea in the token budget doc",
                       "usage": {"input_tokens": 12345678, "output_tokens": 3}})
    assert scrub_text(line) == (line, {})


def test_binary_png_skipped_and_unchanged(projects_tree):
    before = projects_tree.png.read_bytes()
    assert scrub_file(projects_tree.png) == {"_skipped_binary": 1}
    assert projects_tree.png.read_bytes() == before
    odd = projects_tree.tool_results / "blob.bin"
    odd.write_bytes(b"\xff\xfe" + before)
    assert scrub_file(odd) == {"_skipped_binary": 1}
    assert odd.read_bytes() == b"\xff\xfe" + before


def test_json_structure_survives_token_count_fields():
    """Real transcripts have usage fields like "..._tokens":123456789}}: the
    generic rule must not eat the closing braces (found on real data)."""
    line = json.dumps({"usage": {"input_tokens": 123456789, "output_tokens": 987654321}}) + "\n"
    assert scrub_text(line)[0] == line
    raw = '{"u":{"cache_read_input_tokens":123456789}}\n'
    out, counts = scrub_text(raw)
    assert out == raw and not counts
    json.loads(out)


ID_LINE = {
    "uuid": "0a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9",
    "parentUuid": "11111111-2222-3333-4444-555555555555",
    "sessionId": "f435329c-6257-49f0-b803-91faa16f4cce",
    "agentId": "a081a29c1b2a9e6e5",
    "toolUseId": "toolu_019gHCy7D11MwNLiRmYwhyng",
    "tool_use_id": "toolu_016sFZFaL1JGC8VBjdpqsuED",
    "promptId": "b1b2e973-7e45-46e7-970a-f27ffb36b33d",
    "turnAttributionKey": "AbCdEf" + "123456" + "GhIjKl" + "Mn7890",
    "turnKey": "TurnKey" + "Value" + "123456789",
    "id": "msg_01AbCdEfGhIjKlMnOpQr",
}


def test_structural_ids_are_never_rewritten():
    line = json.dumps(ID_LINE) + "\n"
    assert scrub_text(line) == (line, {})
    nested = json.dumps({"payload": json.dumps(ID_LINE)}) + "\n"  # ids inside an escaped JSON string
    assert scrub_text(nested) == (nested, {})


def test_id_field_holding_a_secret_is_still_scrubbed():
    bad = fakes()["github"]
    line = json.dumps({"sessionId": bad, "uuid": ID_LINE["uuid"]}) + "\n"
    out, counts = scrub_text(line)
    assert bad not in out and counts.get("github") == 1
    assert ID_LINE["uuid"] in out
    json.loads(out)


def test_linking_survives_scrubbing_with_planted_secrets(projects_tree, plant_secrets):
    plant_secrets(projects_tree, 20)
    ids = set()
    for ln in projects_tree.main.read_text(encoding="utf-8").splitlines():
        out, _ = scrub_text(ln)
        o = json.loads(out)
        assert o.get("uuid") == json.loads(ln).get("uuid")
        assert o.get("parentUuid") == json.loads(ln).get("parentUuid")
        assert o.get("sessionId") == json.loads(ln).get("sessionId")
        for b in (o.get("message") or {}).get("content", []) if isinstance((o.get("message") or {}).get("content"), list) else []:
            if b.get("type") == "tool_use":
                ids.add(b["id"])
    assert set(projects_tree.tool_use_ids) <= ids


def test_powershell_assignment_to_a_keys_variable_is_code_not_a_secret():
    """$keys=@((Get-Content $f -Raw | ...).Keys) was replaced as a KEY=value secret (found on a real chat)."""
    for line in ("$keys=@((Get-Content $f -Raw | ConvertFrom-Json -AsHashtable).Keys)\n",
                 "$keys=(Get-Content $f -Raw | ConvertFrom-Json).Keys\n",
                 "$tokens = @(Get-ChildItem -Recurse)\n"):
        out, counts = scrub_text(line)
        assert out == line and not counts
    # a real value after the same kind of name is still replaced
    real = "API_KEY=" + "".join(random.Random(7).choice(string.ascii_letters) for _ in range(14)) + "9"
    out, counts = scrub_text(real + "\n")
    assert out != real + "\n" and counts.get("generic") == 1
