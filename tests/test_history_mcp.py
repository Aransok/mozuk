"""Phase 3 T4: decay view (P9), output limits and the MCP tools (P6). Fake embedder."""
import datetime

from test_history_index import CONVS, Fake, _cfg, _data
from mozuk import history_index, mcp_server

TODAY = datetime.date(2026, 12, 6)  # the fixtures are dated 2026-03-01, so 280 days old


def _decay_data(tmp_path):
    return _data(tmp_path, [("Old chat", [("human", "zebra question"),
                                           ("assistant", "zebra plain old reply"),
                                           ("human", "zebra user follow up in the middle"),
                                           ("assistant", "zebra we decided to use sqlite here"),
                                           ("assistant", "zebra last reply of the chat")])])


def test_decay_hides_old_plain_assistant_chunks_only_never_user(tmp_path):
    data = _decay_data(tmp_path)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())

    def texts(**kw):
        hits, _ = history_index.search(cfg, "zebra", k=10, emb=Fake(), today=TODAY, **kw)
        return {h["text"] for h in hits}

    default = texts()
    assert "zebra plain old reply" not in default
    assert {"zebra question", "zebra user follow up in the middle", "zebra we decided to use sqlite here", "zebra last reply of the chat"} <= default
    assert "zebra plain old reply" in texts(include_old=True)
    # the archive itself keeps everything
    conn = history_index.open_db(data)
    try:
        assert conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0] == 5
    finally:
        conn.close()


def test_recent_assistant_chunks_stay(tmp_path):
    data = _decay_data(tmp_path)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    hits, _ = history_index.search(cfg, "zebra", k=10, emb=Fake(), today=datetime.date(2026, 3, 10))
    assert len(hits) == 5


def test_format_hits_limits():
    hits = [{"ts": "2026-03-01T10:00:00Z", "source": "claude-ai", "project": "P" * 80, "archive_path": "a/b.zst",
             "line": i, "id": f"id{i}", "text": "word " * 2000} for i in range(20)]
    out = history_index.format_hits(hits)
    assert out.count("id=") <= 6
    assert history_index._tokens(out) <= history_index.HIT_TOKENS
    assert history_index.format_hits([]) == "no hits"
    assert "keyword results only" in history_index.format_hits(hits[:1], note="keyword results only")


def test_get_chunk_neighbours_and_limit(tmp_path):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    conn = history_index.open_db(data)
    try:
        cid = conn.execute("SELECT id FROM chunk WHERE text LIKE '%camera lerp%'").fetchone()[0]
    finally:
        conn.close()
    out = history_index.get_chunk(cfg, cid, expand=1)
    assert ">> assistant" in out and "the camera in ember follows the player" in out
    assert "QR" not in out  # another chat
    assert history_index.get_chunk(cfg, "nope") == "no chunk with id nope"
    assert out.startswith("page 1 of 1\n")
    big = _data(tmp_path / "b", [("Big", [("human", "x " * 20000), ("assistant", "y " * 20000)])])
    cfg2 = _cfg(big)
    history_index.sync(cfg2, embedder=Fake())
    conn = history_index.open_db(big)
    try:
        cid = conn.execute("SELECT id FROM chunk LIMIT 1").fetchone()[0]
    finally:
        conn.close()
    first = history_index.get_chunk(cfg2, cid, expand=5)
    n = int(first.split("\n", 1)[0].split(" of ")[1].split(";")[0])
    pages = [history_index.get_chunk(cfg2, cid, expand=5, page=p) for p in range(1, n + 1)]
    assert sum(history_index._tokens(p) for p in pages) <= history_index.GET_TOKENS + 50 * n


def test_mcp_tools_end_to_end(tmp_path, monkeypatch):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "cached", lambda c: Fake())
    out = mcp_server.mozuk_history("login code broffice", k=50, include_old=True)
    assert out.count("id=") <= 6 and "Broffice login" in out
    cid = out.split("id=")[1].split()[0]
    assert "login" in mcp_server.mozuk_get(cid, expand=1)


def test_grouped_switch_returns_session_blocks(tmp_path, monkeypatch):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "cached", lambda c: Fake())
    assert "session=" not in mcp_server.mozuk_history("login code broffice", include_old=True)  # off by default
    cfg["history"]["grouped"] = True
    out = mcp_server.mozuk_history("login code broffice", include_old=True)
    assert out.count("session=") >= 1 and "Broffice login" in out and "id=" in out


def test_keep_alive_only_on_history_query_embeds(tmp_path, monkeypatch):
    from mozuk.forge import embed
    monkeypatch.setattr(embed, "gpu_memory", lambda: None)
    sent = []
    e = embed.OllamaEmbedder("bge-m3")
    monkeypatch.setattr(e, "_call", lambda path, body=None: sent.append(body) or {"embeddings": [[0.1, 0.2]] * len(body["input"])})
    e.embed_query("a")
    e.query_keep_alive = "10m"
    e.embed_query("b")
    e.embed_docs(["c"])
    assert ["keep_alive" in b for b in sent] == [False, True, False]
    assert sent[1]["keep_alive"] == "10m"
    # history search sets it from config, default 10m; other callers never get it
    assert history_index._search_embedder({"data_dir": tmp_path}).inner.query_keep_alive == "10m"
    cfg = {"data_dir": tmp_path, "history": {"keep_alive": "2m"}}
    assert history_index._search_embedder(cfg).inner.query_keep_alive == "2m"
    assert embed.cached({"data_dir": tmp_path}).inner.query_keep_alive is None


def test_warm_fills_caches_without_model_and_first_search_reuses_them(tmp_path, monkeypatch):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    history_index._CACHE.clear()
    history_index.warm(cfg, today=TODAY)  # no embedder anywhere: it must not need one
    assert len(history_index._CACHE) == 3
    built = []
    real = history_index._matrix
    monkeypatch.setattr(history_index, "_matrix", lambda *a, **k: built.append(1) or real(*a, **k))
    hits, _ = history_index.search(cfg, "camera", emb=Fake(), today=TODAY)
    assert hits and built == []
    history_index.warm({"data_dir": tmp_path / "nothing"})  # no index file: quiet no-op


def test_compact_answer_for_k4_stays_under_2kb_with_files_and_a_short_snippet(tmp_path, monkeypatch):
    msgs = [("human", f"blender render settings run {i} see C:/proj/adicars/scene{i}.blend and src/render/cfg{i}.py " + "word " * 400)
            for i in range(8)]
    data = _data(tmp_path, [("Adicars video", msgs)])
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "cached", lambda c: Fake())
    out = mcp_server.mozuk_history("blender render settings", k=4, include_old=True)
    assert len(out.encode()) <= 2048  # context-mode replaces a tool result over 4,096 B; this stays far under
    assert "id=" in out and "files=" in out and "adicars/scene" in out
    assert all(len(line) <= 400 for line in out.splitlines())  # snippet <= 300 plus the head
    assert len(mcp_server.mozuk_history("blender render settings", k=6, include_old=True).encode()) < 4096


def test_fit_keeps_every_head_and_shortens_the_rest():
    text = "\n".join(f"2026-03-01 P{i} claude-ai session=s{i}\n  summary: " + "w" * 400 + f"\n  a/b/c.jsonl.zst:{i} id=x{i}  " + "z" * 400
                     for i in range(4))
    out = history_index.fit(text, 4)
    assert len(out.encode()) <= 2048
    assert all(f"P{i} claude-ai" in out for i in range(4))  # no session disappears
    assert ".zst:" not in out
    assert all(f"id=x{i}" in out for i in range(4))  # every session keeps an id for mozuk_get
    assert history_index.fit("short", 4) == "short"


def test_compact_can_be_turned_off(tmp_path, monkeypatch):
    data = _data(tmp_path, [("Chat", [("human", "zebra " + "word " * 600) for _ in range(6)])])
    cfg = {**_cfg(data), "history": {**_cfg(data)["history"], "compact": False}}
    history_index.sync(cfg, embedder=Fake())
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "cached", lambda c: Fake())
    assert "more cut" not in mcp_server.mozuk_history("zebra", k=1, include_old=True)


def test_blender_adicars_question_finds_the_adicars_session_in_the_top_3(tmp_path):
    """Regression for a real miss report: the long, wordy question must still reach the right session (synthetic data)."""
    convs = [("Adicars video", [("human", "make the blender video for the adicars login page"),
                                ("assistant", "render settings: 1080p, 60 fps, eevee, the adicars logo on the login card")]),
             ("Bike QR", [("human", "idea for a QR sticker on the bike tire"), ("assistant", "put it on the inside of the rim")]),
             ("Camera", [("human", "the camera in ember follows the player"), ("assistant", "lower the lerp factor to 0.1")]),
             ("LinkedIn", [("human", "add my portfolio to the LinkedIn profile intro section"),
                           ("assistant", "click Me, then View profile, then add a custom button")]),
             ("Voice", [("human", "generate a video with a cloned voice presentation"), ("assistant", "use the free flow credits")])]
    data = _data(tmp_path, convs)
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    hits, _ = history_index.search(cfg, "blender video for adicars login render settings", k=10, emb=Fake(), include_old=True)
    seen = []
    for h in hits:
        if h["project"] not in seen:
            seen.append(h["project"])
    assert "Adicars video" in seen[:3]


def test_mozuk_get_pages_stay_under_4000_bytes_and_break_between_messages(tmp_path, monkeypatch):
    msgs = [("human" if i % 2 else "assistant", f"msg{i} " + "word " * 300) for i in range(7)]  # about 1.5 KB each
    msgs[3] = ("human", "big " * 2500)  # 10 KB: bigger than a page, cut inside
    data = _data(tmp_path, [("Long", msgs)])
    cfg = _cfg(data)
    history_index.sync(cfg, embedder=Fake())
    conn = history_index.open_db(data)
    try:
        cid = conn.execute("SELECT id FROM chunk WHERE text LIKE 'big %' ORDER BY part LIMIT 1").fetchone()[0]
    finally:
        conn.close()
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    first = mcp_server.mozuk_get(cid, expand=3)
    head = first.split("\n")[2]
    assert head.startswith("page 1 of ") and "page=2" in head
    n = int(head.split(" of ")[1].split(";")[0])
    pages = [mcp_server.mozuk_get(cid, expand=3, page=p) for p in range(1, n + 1)]
    assert n >= 2 and all(len(p.encode()) < 4000 for p in pages)
    assert pages == [mcp_server.mozuk_get(cid, expand=3, page=p) for p in range(1, n + 1)]  # stable
    for p in pages:  # a page starts at a message head unless it continues a message bigger than a page
        body = p.split("\n")[3]
        assert body.startswith((">> ", "   ")) or body.startswith("big")
    assert "no page 99" in mcp_server.mozuk_get(cid, expand=3, page=99)
