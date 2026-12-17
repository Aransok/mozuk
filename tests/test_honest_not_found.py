"""Alpha A4: honest not-found. A weak best match, or a question naming something the history never mentions, answers
"no clear record" with the closest hits marked [weak]; strong evidence and the off switch leave results as they were."""
from test_history_index import CONVS, Fake, _cfg, _data

from conftest import unframed
from mozuk import history_index, mcp_server


def _setup(tmp_path, monkeypatch, **hist):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    cfg["history"].update(hist)
    history_index.sync(cfg, embedder=Fake())
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    monkeypatch.setattr(history_index, "cached", lambda c: Fake())
    return cfg


def test_known_topic_is_answered_normally(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    out = unframed(mcp_server.mozuk_history("where is the login code in broffice", include_old=True))
    assert "no clear record" not in out and "[weak]" not in out and "login" in out


def test_unknown_name_gives_no_clear_record_with_weak_hits(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    out = unframed(mcp_server.mozuk_history("what did we decide about the Elasticsearch cluster", include_old=True))
    assert out.startswith("no clear record") and "never mentioned: Elasticsearch" in out
    assert "[weak]" in out  # the closest hits are still shown, marked


def test_low_similarity_gives_no_clear_record(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, no_record_sim=1.5)  # a floor no cosine can reach (the floor is off at 0)
    out = unframed(mcp_server.mozuk_history("where is the login code in broffice", include_old=True))
    assert out.startswith("no clear record") and "is under 1.50" in out and "[weak]" in out


def test_off_switch_and_missing_vectors_never_refuse(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, no_record=False)
    out = unframed(mcp_server.mozuk_history("what did we decide about the Elasticsearch cluster", include_old=True))
    assert "no clear record" not in out
    cfg = _setup(tmp_path / "b", monkeypatch, no_record_sim=1.5)
    assert history_index.no_record_why(cfg, "where is the login code", None) == ""  # no vector evidence: not a refusal


def test_decisions_fallback_and_trace_say_it_too(tmp_path, monkeypatch):
    cfg = _setup(tmp_path, monkeypatch)
    out = unframed(mcp_server.mozuk_decisions("the Elasticsearch cluster"))
    assert "no clear record" in out and "from history search" in out
    from mozuk import search_trace
    lines = search_trace.trace_path(cfg["data_dir"]).read_text("utf-8").splitlines()
    assert '"no_record": "name"' in lines[-1] and "Elasticsearch" not in lines[-1]  # which signal, never the name


def test_unknown_names_ignore_common_words_and_known_names(tmp_path):
    cfg = _setup_conn(tmp_path)
    conn = history_index.open_db(cfg["data_dir"])
    try:
        assert history_index.unknown_names(conn, "Where is the login code in broffice") == []  # first word, known words
        assert history_index.unknown_names(conn, "why did we pick ClickHouse or Cassandra") == ["ClickHouse", "Cassandra"]
        assert history_index.unknown_names(conn, "что решили за Grafana") == ["Grafana"]  # a Latin name in a Bulgarian question
        assert history_index.unknown_names(conn, "kakvo reshihme za login-a") == []  # Latin-letter Bulgarian words are not names
    finally:
        conn.close()


def _setup_conn(tmp_path):
    cfg = _cfg(_data(tmp_path, CONVS))
    history_index.sync(cfg, embedder=Fake())
    return cfg


def test_rerank_score_is_a_signal_only_when_the_reranker_ran(tmp_path):
    cfg = _setup_conn(tmp_path)
    assert history_index.no_record_why(cfg, "where is the login code", 0.9, rerank_top=-7.0).startswith("best rerank score -7.0")
    assert history_index.no_record_why(cfg, "where is the login code", 0.9, rerank_top=-2.0) == ""
    assert history_index.no_record_why(cfg, "where is the login code", 0.9, rerank_top=None) == ""  # no reranker: no signal
    cfg["history"]["no_record_rerank"] = -9.0
    assert history_index.no_record_why(cfg, "where is the login code", 0.9, rerank_top=-7.0) == ""  # floor moved


def test_cosine_floor_is_off_by_default():
    assert history_index.NO_RECORD_SIM == 0.0 and history_index.NO_RECORD_RERANK == -5.0
