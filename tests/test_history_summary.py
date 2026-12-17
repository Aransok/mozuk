"""Lazy session summaries and session-grouped results. Synthetic chats only; a fake embedder and a fake model."""
import json

from test_history_index import CONVS, Fake, _cfg, _data
from mozuk import decisions, history_group, history_index, history_summary


def _setup(tmp_path, mode="ollama", convs=CONVS):
    data = _data(tmp_path, convs)
    cfg = _cfg(data)
    cfg["history"]["summary"] = mode
    history_index.sync(cfg, embedder=Fake())
    return cfg


def _roles(cfg):
    conn = history_index.open_db(cfg["data_dir"])
    try:
        return [tuple(r) for r in conn.execute("SELECT doc_id, role, line, text FROM chunk WHERE role='summary'")]
    finally:
        conn.close()


def _ensure(cfg, runner, limit=history_summary.MAX_NEW):
    conn = history_index.open_db(cfg["data_dir"])
    try:
        sessions = [("claude-ai", r[0]) for r in conn.execute("SELECT DISTINCT doc_id FROM chunk")]
        return history_summary.ensure(cfg, conn, Fake(), sessions, runner=runner, limit=limit)
    finally:
        conn.close()


def test_off_by_default_never_calls_a_model(tmp_path):
    cfg = _setup(tmp_path, mode="off")
    called = []
    assert _ensure(cfg, lambda p: called.append(p) or ("x", 1))["made"] == 0
    assert called == [] and _roles(cfg) == []


def test_summary_is_cached_indexed_and_found_by_search(tmp_path):
    cfg = _setup(tmp_path)
    prompts = []

    def runner(p):
        prompts.append(p)
        return "Summary: The user planned a reflective sticker with a zephyr pattern for bicycles.", 120
    st = _ensure(cfg, runner)
    assert st["made"] == 3 and st["tokens"] == 360 and len(prompts) == 3
    assert _ensure(cfg, runner)["made"] == 0 and len(prompts) == 3  # cached: no second call
    rows = _roles(cfg)
    assert len(rows) == 3 and all(r[1] == "summary" and r[2] == 0 and not r[3].lower().startswith("summary:") for r in rows)
    hits, _ = history_index.search(cfg, "zephyr", k=3, mode="keyword", include_old=True)
    assert hits and hits[0]["role"] == "summary"  # a later search finds the session through its summary


def test_limit_and_failure_and_scrubbing(tmp_path):
    cfg = _setup(tmp_path)
    assert _ensure(cfg, lambda p: ("A short summary of the chat.", 10), limit=1)["made"] == 1

    def broken(p):
        raise OSError("ollama down")
    assert _ensure(cfg, broken)["made"] == 0  # a dead model leaves the other sessions without a summary, no error
    seen = []
    secret = "AKIA" + "ABCDEFGHIJKLMNOP"  # a made-up AWS-shaped key
    convs = [("keys", [("human", f"my key is {secret} please keep it"), ("assistant", "ok")])]
    cfg2 = _setup(tmp_path / "b", convs=convs)
    _ensure(cfg2, lambda p: seen.append(p) or ("summary", 1))
    assert seen and secret not in seen[0]


def test_sync_keeps_summaries_and_drops_them_with_their_session(tmp_path):
    cfg = _setup(tmp_path)
    _ensure(cfg, lambda p: ("A short summary of the chat.", 10))
    history_index.sync(cfg, embedder=Fake())
    assert len(_roles(cfg)) == 3  # a sync does not delete what the chunker never made
    cfg["history"]["exclude_titles"] = ["Ember camera"]
    history_index.sync(cfg, embedder=Fake())
    assert len(_roles(cfg)) == 2
    conn = history_index.open_db(cfg["data_dir"])
    try:
        assert conn.execute("SELECT COUNT(*) FROM summary").fetchone()[0] == 2
    finally:
        conn.close()


def test_the_decision_miner_ignores_summaries(tmp_path):
    cfg = _setup(tmp_path)
    cfg["history"]["sources"]["rules"] = False  # the rule files of the real home are not part of this test
    _ensure(cfg, lambda p: ("We decided to use Hetzner for hosting everything.", 10))
    assert decisions.sync(cfg)["decisions"] == 0


def test_grouped_gives_sessions_with_their_best_chunks_and_summary(tmp_path):
    convs = [("tires", [("human", "tire rim sticker idea"), ("assistant", "put the sticker on the tire rim inside"),
                        ("human", "other thing about lunch"), ("assistant", "the tire pressure sticker is separate")]),
             ("camera", [("human", "tire camera view"), ("assistant", "lower the lerp")]),
             ("cooking", [("human", "pasta recipe"), ("assistant", "boil water")])]
    cfg = _setup(tmp_path, convs=convs)
    blocks, st = history_group.grouped(cfg, "tire sticker", mode="keyword", emb=Fake(), include_old=True,
                                       runner=lambda p: ("", 0))  # a model that says nothing
    assert [b["doc_id"] for b in blocks][0].endswith("tires") and len(blocks) == 2  # the cooking chat never matches
    assert len(blocks[0]["chunks"]) >= 2 and all(h["doc_id"] == blocks[0]["doc_id"] for h in blocks[0]["chunks"])
    assert st["made"] == 0 and blocks[0]["summary"] == ""  # a silent model leaves the session without a summary
    history_summary_runner = lambda p: ("Chat about a tire sticker.", 5)  # noqa: E731
    conn = history_index.open_db(cfg["data_dir"])
    try:
        history_summary.ensure(cfg, conn, Fake(), [("claude-ai", blocks[0]["doc_id"])], runner=history_summary_runner)
    finally:
        conn.close()
    blocks, _ = history_group.grouped(cfg, "tire sticker", mode="keyword", emb=Fake(), include_old=True, ensure_summaries=False)
    text = history_group.format_groups(blocks)
    assert "summary: Chat about a tire sticker." in text and text.count("session=") == 2


def test_score_groups_ranks_by_session_and_skips_the_asking_chat(tmp_path):
    cfg = _setup(tmp_path, mode="off")
    gold = [{"source": "claude-ai", "doc_id": "c-Ember camera", "line": 1}]
    qs = [{"id": "Q1", "q": "camera lerp factor in ember", "gold": gold, "tags": ["a"]},
          {"id": "Q2", "q": "camera lerp factor in ember", "gold": gold, "tags": ["b"], "skip": ["c-Ember camera"]}]
    r = history_group.score_groups(cfg, qs, mode="keyword", emb=Fake(), summaries=False)
    assert [x[2] for x in r["rows"]] == [1, 0] and r["hit"] == 1 and len(r["tops"][0]) >= 1
    json.dumps(r["summaries"])


def test_no_model_call_at_query_time_unless_on_demand(tmp_path):
    convs = [("tires", [("human", "tire rim sticker idea"), ("assistant", "put the sticker on the tire rim"),
                        ("human", "tire sticker size"), ("assistant", "ten centimetres")])]
    cfg = _setup(tmp_path, convs=convs)
    calls = []

    def runner(p):
        calls.append(p)
        return "Chat about a tire sticker.", 5
    blocks, st = history_group.grouped(cfg, "tire sticker", mode="keyword", emb=Fake(), include_old=True, runner=runner)
    assert blocks and st["made"] == 0 and calls == []  # default: only existing summaries
    cfg["history"]["summary_on_demand"] = True
    _, st = history_group.grouped(cfg, "tire sticker", mode="keyword", emb=Fake(), include_old=True, runner=runner)
    assert st["made"] == 1 and len(calls) == 1


def test_backfill_takes_new_and_changed_sessions_within_the_cap(tmp_path):
    long = [("human", f"message {i} about topic") for i in range(4)]
    convs = [("alpha", long), ("beta", long), ("gamma", long), ("short", long[:2])]
    cfg = _setup(tmp_path, convs=convs)
    run = lambda p: ("A summary.", 7)  # noqa: E731
    conn = history_index.open_db(cfg["data_dir"])
    try:
        assert len(history_summary.due(conn, 10)) == 3  # the 2-chunk chat is too short to summarize
        st = history_summary.backfill(cfg, conn, Fake(), runner=run, limit=2)
        assert st["made"] == 2 and st["due"] == 2 and st["tokens"] == 14
        assert len(history_summary.due(conn, 10)) == 1
        assert history_summary.backfill(cfg, conn, Fake(), runner=run)["made"] == 1
        assert history_summary.due(conn, 10) == []  # nothing new: the next run makes nothing
        conn.execute("UPDATE summary SET ts='2000-01-01' WHERE key LIKE '%alpha'")  # alpha got a newer message
        conn.commit()
        assert [d for _, d in history_summary.due(conn, 10)] == [r[0] for r in conn.execute(
            "SELECT DISTINCT doc_id FROM chunk WHERE doc_id LIKE '%alpha'")]
        assert history_summary.backfill(cfg, conn, Fake(), runner=run)["made"] == 1
    finally:
        conn.close()


def test_daily_step_skips_when_off_or_low_ram_and_never_raises(tmp_path):
    cfg = _setup(tmp_path, mode="off")
    assert history_summary.daily(cfg) == "summaries off"
    cfg["history"]["summary"] = "ollama"
    assert history_summary.daily(cfg, free=lambda: 1024 ** 3).startswith("skipped: less than 3 GB")

    def boom(cfg, embedder=None):
        raise OSError("disk")
    assert history_summary.daily(cfg, sync=boom, embedder=Fake(), free=lambda: 8 * 1024 ** 3) == "skipped: OSError"
    line = history_summary.daily(cfg, embedder=Fake(), runner=lambda p: ("S.", 1), free=lambda: 8 * 1024 ** 3)
    assert line.startswith("index added=") and "summaries made=" in line


def test_format_groups_keeps_every_head_within_the_budget():
    text = "word " * 400
    blocks = [{"ts": f"2026-12-0{i}T00:00", "source": "code", "project": f"p{i}", "doc_id": f"doc{i}xxxxxxxx",
               "summary": "s " * 60, "terms": ["word"],
               "chunks": [{"archive_path": "a.md", "line": j, "id": f"c{i}{j}", "text": text} for j in range(3)]}
              for i in range(3)]
    full = history_group.format_groups(blocks, budget=10 ** 6)
    assert history_index._tokens(full) > 300
    small = history_group.format_groups(blocks, budget=300)
    assert history_index._tokens(small) <= 300 and small.count("session=") == 3
    assert "c00" in small and "c22" not in small  # last excerpts go first
    heads = history_group.format_groups(blocks, budget=1)
    assert heads.count("session=") == 3 and "summary:" not in heads and "id=" not in heads


def test_ollama_summary_call_sets_temperature(monkeypatch):
    sent = {}

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"response": "A summary.", "prompt_eval_count": 3, "eval_count": 2}).encode()

    def fake_open(req, timeout=None):
        sent.update(json.loads(req.data))
        return Reply()
    monkeypatch.setattr(history_summary.urllib.request, "urlopen", fake_open)
    assert history_summary.summarize({"history": {"summary": "ollama"}}, "user: hi") == ("A summary.", 5)
    assert sent["options"]["temperature"] == history_summary.TEMPERATURE == 0.2
