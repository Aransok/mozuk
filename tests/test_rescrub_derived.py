"""rescrub --apply also clears what was built from a rewritten file: search index, parsed sessions, summaries.
Made-up data only; the value is stored by running the first archive with no scrub rules."""
import io
import json

import zstandard

from mozuk import cli, history_index, history_summary, scrub
from mozuk.archive import archive_tree
from mozuk.forge.parse import parse_archive
from test_history_index import Fake

VALUE = "Wintermorgen(Sommerabend"


def _found(root):
    out = []
    for f in root.rglob("*"):
        if not f.is_file():
            continue
        b = f.read_bytes()
        if f.suffix == ".zst":
            b = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(b), read_across_frames=True).read()
        if b"sommerabend" in b.lower():
            out.append(f.relative_to(root).as_posix())
    return out


def test_apply_cleans_index_brain_and_summaries(tmp_path, monkeypatch):
    data, proj = tmp_path / "data", tmp_path / "projects"
    cfg = {"data_dir": data, "projects_root": proj, "claude_home": tmp_path, "zstd_level": 3,
           "history": {"sources": {"code": True}, "exclude_titles": [], "summary": "ollama"}}
    monkeypatch.setattr(history_index, "cached", lambda cfg: Fake())
    (proj / "c--demo").mkdir(parents=True)
    texts = [f'set DB password = "{VALUE}" please', "Done", "add a test for login", "Added", "now deploy", "Deployed"]
    lines = []
    for i, t in enumerate(texts):
        role = "user" if i % 2 == 0 else "assistant"
        lines.append(json.dumps({"type": role, "uuid": f"u{i}", "sessionId": "s1", "cwd": "C:/demo",
                                 "timestamp": f"2026-12-0{i + 1}T10:00:00Z",
                                 "message": {"role": role, "content": [{"type": "text", "text": t}]}}))
    (proj / "c--demo" / "s1.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with monkeypatch.context() as old:  # an older version that did not hide the value
        old.setattr(scrub, "RULES", ())
        archive_tree(proj, data, cfg=cfg, zstd_level=3)
        parse_archive(data)
        history_index.sync(cfg, embedder=Fake())
        conn = history_index.open_db(data)
        # a summary words the value its own way, so no rule can find it there
        made = history_summary.ensure(cfg, conn, Fake(), [("code", "s1")],
                                      runner=lambda p: (f"The database access was set to {VALUE}.", 9))
        conn.close()
    assert made["made"] == 1
    assert {"history/index.sqlite", "sessions.brain"} <= set(_found(data))

    assert cli.run_rescrub(cfg) == 0  # dry run writes nothing
    assert "history/index.sqlite" in _found(data)
    assert cli.run_rescrub(cfg, apply=True) == 0
    assert _found(data) == []
    conn = history_index.open_db(data)
    assert conn.execute("SELECT COUNT(*) FROM chunk WHERE role != 'summary'").fetchone()[0] == len(texts)
    assert conn.execute("SELECT COUNT(*) FROM summary").fetchone()[0] == 0
    conn.close()
