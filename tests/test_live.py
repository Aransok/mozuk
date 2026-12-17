"""A3b: live indexing from the Stop hook. Fake embedder only, no Ollama."""
import json
import os
import subprocess
import sys
import threading
import time
import warnings
from pathlib import Path

import numpy as np
import pytest
from mozuk import heldout, history_index, live
from test_history_index import Fake, _data

SID = "sess-live-1"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return tmp_path


def _cfg(data):
    return {"data_dir": data, "history": {"sources": {"code": True, "claude-ai": True, "commit": False},
                                          "exclude_titles": []}}


def _sync_cfg(data):  # no code archive exists in these tests, so the daily sync reads claude.ai only
    return {"data_dir": data, "history": {"sources": {"code": False, "commit": False}, "exclude_titles": []}}


def _line(kind, text, ts="2026-03-01T09:00:00Z"):
    msg = {"role": kind, "content": text if kind == "user" else [{"type": "text", "text": text}]}
    return json.dumps({"type": kind, "timestamp": ts, "message": msg}) + "\n"


def _transcript(tmp_path, *turns, name="t", ts="2026-03-01T09:00:00Z"):
    p = tmp_path / f"{name}.jsonl"
    with open(p, "a", encoding="utf-8") as f:
        for kind, text in turns:
            f.write(_line(kind, text, ts))
    return p


def _hits(data, query, **kw):
    return history_index.search(_cfg(data), query, mode="keyword", include_old=True, skip=kw.pop("skip", []), **kw)[0]


def test_append_is_keyword_searchable_at_once_and_reads_only_new_lines(env):
    data = env / "data"
    t = _transcript(env, ("user", "why does zebrafish parsing fail"), ("assistant", "the zebrafish parser lacks a comma"))
    assert live.append(_cfg(data), SID, str(t), "proj") == 2
    assert {h["role"] for h in _hits(data, "zebrafish")} == {"user", "assistant"}
    assert live.append(_cfg(data), SID, str(t), "proj") == 0  # nothing new: offset kept
    _transcript(env, ("user", "now fix the quokka bug"))
    assert live.append(_cfg(data), SID, str(t), "proj") == 1
    conn = history_index.open_db(data)
    assert conn.execute("SELECT COUNT(*) FROM vec").fetchone()[0] == 0  # no embedding
    conn.close()


def test_a_half_written_last_line_waits(env):
    data = env / "data"
    t = _transcript(env, ("user", "first narwhal question"))
    with open(t, "ab") as f:
        f.write(_line("user", "second axolotl question").encode()[:20])
    assert live.append(_cfg(data), SID, str(t), "p") == 1


def test_queued_eval_question_is_dropped(env):
    data = env / "data"
    heldout.add(data, "Where did we put the   Kraken ledger?")
    t = _transcript(env, ("user", "where did we put the kraken LEDGER?"), ("assistant", "an unrelated platypus reply"))
    assert live.append(_cfg(data), SID, str(t), "p") == 1
    assert not _hits(data, "kraken")
    assert _hits(data, "platypus")


def test_the_callers_own_live_session_is_never_returned(env, monkeypatch):
    data = env / "data"
    t = _transcript(env, ("user", "own session capybara note"))
    live.append(_cfg(data), SID, str(t), "p")
    live.append(_cfg(data), "other-sess", str(_transcript(env, ("user", "other session capybara note"), name="o")), "p")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    got = history_index.search(_cfg(data), "capybara", mode="keyword", include_old=True)[0]
    assert {h["doc_id"] for h in got} == {"other-sess"}


def test_hybrid_search_finds_vecless_chunks_and_sync_replaces_live_rows(env):
    data = _data(env, [("Sticker", [("human", "idea for a QR sticker on the bike tire"),
                                    ("assistant", "Put the QR code on the inside of the tire rim")]),
                       ("Camera", [("human", "the camera follows the player"), ("assistant", "Lower the lerp")])])
    cfg, fake = _cfg(data), Fake()
    history_index.sync(_sync_cfg(data), fake)
    # a live row newer than the archive (stays) and one the archive already covers (same doc, older ts)
    live.append(cfg, "c-Sticker", str(_transcript(env, ("user", "ocelot sticker followup"), name="a", ts="2026-04-01T09:00:00Z")), "p")
    live.append(cfg, "c-Camera", str(_transcript(env, ("user", "pangolin camera followup"), name="b", ts="2026-02-01T09:00:00Z")), "p")
    hits = history_index.search(cfg, "ocelot", mode="hybrid", emb=fake, include_old=True, skip=[])[0]
    assert hits and "ocelot" in hits[0]["text"]  # FTS finds it, the matrix skips it
    history_index.sync(_sync_cfg(data), fake)
    conn = history_index.open_db(data)
    left = {r[0] for r in conn.execute("SELECT text FROM chunk WHERE archive_path='live'")}
    fts = [conn.execute("SELECT COUNT(*) FROM chunk_fts WHERE chunk_fts MATCH ?", (w,)).fetchone()[0]
           for w in ("ocelot", "pangolin")]
    conn.close()
    assert left == {"ocelot sticker followup"} and fts == [1, 0]
    assert history_index.sync(_sync_cfg(data), fake)["added"] == 0


def test_live_append_during_sync_loses_nothing(env):
    data = _data(env, [("Sticker", [("human", "idea for a QR sticker"), ("assistant", "inside the rim")])])
    cfg, errors = _cfg(data), []

    class Slow(Fake):
        def embed_docs(self, texts):
            time.sleep(0.5)  # the sync is mid-run while the appends land
            return super().embed_docs(texts)

    th = threading.Thread(target=lambda: _run(errors, history_index.sync, _sync_cfg(data), Slow()))
    th.start()
    time.sleep(0.1)
    n = 0
    for i in range(10):
        t = _transcript(env, ("user", f"concurrent marmot note {i}"), name=f"m{i}")
        _run(errors, live.append, cfg, f"sess-{i}", str(t), "p")
        n += 1
    th.join()
    assert not errors
    conn = history_index.open_db(data)
    assert conn.execute("SELECT COUNT(*) FROM chunk WHERE archive_path='live'").fetchone()[0] == n
    assert conn.execute("SELECT COUNT(*) FROM chunk WHERE text LIKE '%QR sticker%'").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def _run(errors, fn, *a):
    try:
        fn(*a)
    except Exception as e:
        errors.append(repr(e))


def test_stop_hook_process_and_the_worker_finishes_the_append(env):
    data = env / "data"
    t = _transcript(env, ("user", "subprocess wombat check"))
    e = {**os.environ, "MOZUK_DATA": str(data), "MOZUK_CONFIG": str(env / "none.toml")}
    stdin = json.dumps({"session_id": SID, "transcript_path": str(t), "cwd": str(env)})
    walls = []
    for _ in range(3):
        t0 = time.perf_counter()
        r = subprocess.run([sys.executable, "-m", "mozuk", "hook", "stop"], input=stdin, text=True, env=e,
                           capture_output=True, timeout=30)
        walls.append(time.perf_counter() - t0)
        assert r.returncode == 0
    # Claude never waits on this process (hooks.json sets async, asserted in test_hooks_json_has_the_stop_entry), so
    # the time is information, not a gate. Bar changed by Doan, 2026-12-09: soft warning above 500 ms.
    print(f"stop hook wall times: {[round(w * 1000) for w in walls]} ms")
    if min(walls) > 0.5:
        warnings.warn(f"stop hook process took {min(walls) * 1000:.0f} ms at best (soft limit 500 ms)")
    for _ in range(100):
        if live._read_state(data, SID)[0]:
            break
        time.sleep(0.2)
    assert _hits(data, "wombat")


def test_stop_never_raises(env, capsys):
    import io
    assert live.stop(io.StringIO("not json")) == 0
    assert "warning" in capsys.readouterr().err


def test_hooks_json_has_the_stop_entry():
    h = json.loads((Path(__file__).resolve().parent.parent / "plugin" / "hooks" / "hooks.json").read_text())["hooks"]
    assert h["Stop"][0]["hooks"][0]["command"] == "mozuk hook stop"
    assert h["Stop"][0]["hooks"][0]["async"] is True  # Claude never waits on it, whatever Python start costs


def test_root_marketplace_points_at_the_plugin_folder():
    root = Path(__file__).resolve().parents[1]
    m = json.loads((root / ".claude-plugin" / "marketplace.json").read_text("utf-8"))
    entry = next(p for p in m["plugins"] if p["name"] == "mozuk")
    assert m["name"] == "mozuk" and m["owner"]["name"] and entry["source"] == "./plugin"
    assert (root / "plugin" / ".claude-plugin" / "plugin.json").exists()
    assert (root / "plugin" / "hooks" / "hooks.json").exists()


# N1: embed queue for live rows ------------------------------------------------------------------------------------

GB8 = lambda: 8 * 1024 ** 3  # noqa: E731  plenty of free RAM


def _ecfg(data, **hist):
    cfg = _cfg(data)
    cfg["history"] = {**cfg["history"], "live_embed": True, **hist}
    return cfg


def _fill(env, n, name="n1"):
    t = _transcript(env, *[("user", f"narwhal question number {i} about lagoon{i}") for i in range(n)], name=name)
    live.append(_cfg(env / "data"), "sess-n1", str(t), "p")


def _vecs(data):
    conn = history_index.open_db(data)
    n = conn.execute("SELECT COUNT(*) FROM vec").fetchone()[0]
    conn.close()
    return n


def test_embed_queue_is_off_by_default_and_config_keys_parse():
    from mozuk import history
    hc = history.history_config({})
    assert hc["live_embed"] is False and hc["live_embed_min_ram_gb"] == 2.0
    hc = history.history_config({"history": {"live_embed": True, "live_embed_min_ram_gb": 1.5}})
    assert hc["live_embed"] is True and hc["live_embed_min_ram_gb"] == 1.5


def test_embed_off_embeds_nothing(env):
    data, fake = env / "data", Fake()
    _fill(env, 3)
    assert live.embed_pending(_cfg(data), now=1000, emb=fake, free=GB8) == 0 and fake.embedded == 0


def test_embed_runs_in_batches_of_32_and_waits_60_seconds_for_a_small_rest(env):
    data, fake = env / "data", Fake()
    cfg = _ecfg(data)
    _fill(env, 40)
    assert live.embed_pending(cfg, now=1000, emb=fake, free=GB8) == 32 and _vecs(data) == 32
    assert live.embed_pending(cfg, now=1010, emb=fake, free=GB8) == 0  # 8 left, 10 s later: wait
    assert live.embed_pending(cfg, now=1061, emb=fake, free=GB8) == 8 and _vecs(data) == 40
    assert live.embed_pending(cfg, now=1200, emb=fake, free=GB8) == 0 and fake.embedded == 40  # nothing pending


def test_embed_skips_under_the_ram_floor_and_leaves_rows_queued(env):
    data, fake = env / "data", Fake()
    cfg = _ecfg(data, live_embed_min_ram_gb=2.0)
    _fill(env, 3)
    assert live.embed_pending(cfg, now=1000, emb=fake, free=lambda: int(1.9 * 1024 ** 3)) == 0
    assert fake.embedded == 0 and _vecs(data) == 0
    assert live.embed_pending(cfg, now=1000, emb=fake, free=lambda: int(2.1 * 1024 ** 3)) == 3


def test_embed_failure_is_quiet_and_keeps_the_rows_keyword_searchable(env, capsys):
    data = env / "data"
    cfg = _ecfg(data)
    _fill(env, 3)
    assert live.embed_pending(cfg, now=1000, emb=Fake(fail=True), free=GB8) == 0
    assert capsys.readouterr() == ("", "") and _vecs(data) == 0
    assert _hits(data, "lagoon1")  # still found by keyword
    assert live.embed_pending(cfg, now=1010, emb=Fake(), free=GB8) == 0  # the failed run also waits 60 s
    assert live.embed_pending(cfg, now=1061, emb=Fake(), free=GB8) == 3  # and the rows were not lost


def test_a_second_worker_skips_embedding_while_the_lock_is_held(env):
    data, fake = env / "data", Fake()
    _fill(env, 3)
    lock = data / "live" / "embed.lock"
    lock.write_text(f"{os.getpid()} {time.time()}")
    assert live.embed_pending(_ecfg(data), now=1000, emb=fake, free=GB8) == 0 and fake.embedded == 0
    lock.unlink()
    assert live.embed_pending(_ecfg(data), now=1000, emb=fake, free=GB8) == 3
    assert not lock.exists()


def _fake_ollama(monkeypatch, bodies, fail=None):
    import numpy as np
    from mozuk.forge import embed

    def call(self, path, body=None):
        if fail:
            raise embed.EmbedError(fail)
        if path == "/api/tags":
            return {"models": [{"name": "bge-m3", "digest": "d1"}]}
        bodies.append(body)
        return {"embeddings": np.ones((len(body["input"]), 8)).tolist()}

    monkeypatch.setattr(embed.OllamaEmbedder, "_call", call)
    monkeypatch.setattr(embed.OllamaEmbedder, "_device", lambda self: {})


def test_the_real_embedder_sends_keep_alive_zero_with_every_batch(env, monkeypatch):
    data, bodies = env / "data", []
    _fake_ollama(monkeypatch, bodies)
    _fill(env, 40)
    assert live.embed_pending(_ecfg(data), now=1000, free=GB8) == 32
    assert bodies and all(b["keep_alive"] == 0 and b["model"] == "bge-m3" and len(b["input"]) <= 32 for b in bodies)


def test_ollama_or_model_missing_is_a_quiet_no_op(env, monkeypatch, capsys):
    data = env / "data"
    _fake_ollama(monkeypatch, [], fail="model 'bge-m3' not found in Ollama. Fix: ollama pull bge-m3")
    _fill(env, 3)
    assert live.embed_pending(_ecfg(data), now=1000, free=GB8) == 0
    assert capsys.readouterr() == ("", "") and _vecs(data) == 0 and _hits(data, "lagoon2")


def test_default_embed_requests_send_no_keep_alive_and_query_keeps_its_own():
    from mozuk.forge import embed
    e, bodies = embed.OllamaEmbedder("bge-m3"), []
    e._call = lambda path, body=None: bodies.append(body) or {"embeddings": [[1.0, 0.0]]}
    e._device = lambda: {}
    e.embed_docs(["a"])
    e.query_keep_alive = "10m"
    e.embed_query("b")
    assert "keep_alive" not in bodies[0] and bodies[1]["keep_alive"] == "10m"


def test_a_live_row_is_found_by_embedding_alone_and_sync_drops_its_vector(env):
    class Same(Fake):  # every text maps to one vector: similarity stands in for a paraphrase
        def embed_docs(self, texts):
            self.embedded += len(texts)
            return np.ones((len(texts), 8), dtype=np.float32)

        def embed_query(self, text):
            return np.ones(8, dtype=np.float32)

    data = _data(env, [("Sticker", [("human", "idea for a QR sticker"), ("assistant", "inside the rim")])])
    cfg, emb = _ecfg(data), Same()
    history_index.sync(_sync_cfg(data), emb)
    live.append(cfg, "c-Sticker", str(_transcript(env, ("user", "ocelot sticker followup"), name="z", ts="2026-04-01T09:00:00Z")), "p")
    before = history_index.search(cfg, "completely unrelated words", mode="vector", emb=emb, include_old=True, skip=[])[0]
    assert not any("ocelot" in h["text"] for h in before)  # no vector yet
    assert live.embed_pending(cfg, now=1000, emb=emb, free=GB8) == 1
    after = history_index.search(cfg, "completely unrelated words", mode="vector", emb=emb, include_old=True, skip=[])[0]
    assert any("ocelot" in h["text"] for h in after)  # same process, cache refreshed
    # a live row the archive later covers: the daily sync removes its chunk and its vector
    live.append(cfg, "c-Sticker", str(_transcript(env, ("user", "kiwi covered note"), name="y", ts="2026-02-01T09:00:00Z")), "p")
    live.embed_pending(cfg, now=2000, emb=emb, free=GB8)
    history_index.sync(_sync_cfg(data), emb)
    conn = history_index.open_db(data)
    orphans = conn.execute("SELECT COUNT(*) FROM vec WHERE id NOT IN (SELECT id FROM chunk)").fetchone()[0]
    conn.close()
    assert orphans == 0


def test_the_live_worker_waits_while_the_archive_lock_is_held(env, monkeypatch):
    """`mozuk migrate-markers --apply` (and rescrub, and archive) hold archive.lock: no live append or embed meanwhile."""
    data = env / "data"
    calls = []
    monkeypatch.setattr(live, "append", lambda *a: calls.append("append"))
    monkeypatch.setattr(live, "embed_pending", lambda *a: calls.append("embed"))
    lock = data / "archive" / "archive.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{os.getpid()} {time.time()}")
    assert live.work("s1", str(env / "x.jsonl"), "proj") == 0 and calls == []
    lock.unlink()
    live.work("s1", str(env / "x.jsonl"), "proj")
    assert calls == ["append", "embed"]
