import json

from conftest import append_lines, write_partial_line


def test_files_exist_and_jsonl_parses(projects_tree):
    t = projects_tree
    assert len(t.files) == 14
    for p in t.files:
        assert p.exists()
        if p.suffix == ".jsonl":
            for ln in p.read_text(encoding="utf-8").splitlines():
                json.loads(ln)
        if p.suffix == ".json":
            json.loads(p.read_text())
    assert len(t.main.read_text().splitlines()) == t.main_lines


def test_tool_use_ids_link_to_meta(projects_tree):
    t = projects_tree
    used = [b["id"] for ln in t.main.read_text().splitlines()
            for b in (json.loads(ln).get("message") or {}).get("content", [])
            if isinstance(b, dict) and b.get("type") == "tool_use"]
    meta = [json.loads(p.read_text())["toolUseId"] for p in t.agent_meta]
    assert used == meta == t.tool_use_ids
    for p, rep in zip(t.agent_jsonl, t.reports):
        last = json.loads(p.read_text().splitlines()[-1])
        assert last["message"]["content"][0]["text"] == rep


def test_duplicate_image_three_times(projects_tree):
    text = projects_tree.main.read_text()
    assert text.count(projects_tree.image_b64) == 3
    assert text.count(projects_tree.other_image_b64) == 1


def test_plant_secrets_present(projects_tree, plant_secrets):
    planted = plant_secrets(projects_tree, 5)
    assert len(planted) == 5 and {t for _, _, t in planted} == {"github", "aws", "jwt", "pem", "dburl"}
    for f, val, _ in planted:
        assert (json.dumps(val)[1:-1] if f.suffix == ".jsonl" else val) in f.read_text(encoding="utf-8")


def test_append_and_partial(projects_tree):
    t = projects_tree
    append_lines(t.main, 2)
    write_partial_line(t.main)
    data = t.main.read_bytes()
    assert not data.endswith(b"\n")
    assert len(data.splitlines()) == t.main_lines + 3
