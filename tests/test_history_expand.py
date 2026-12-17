from test_history_index import CONVS, Fake, _cfg, _data
from mozuk import history_expand, history_index


def _x(tmp_path, mode="ollama", **h):
    return {"data_dir": tmp_path, "history": {"expand": mode, **h}}


def test_off_by_default_and_never_calls_a_model(tmp_path):
    called = []
    assert history_expand.expand({"data_dir": tmp_path}, "where is the login", runner=lambda p: called.append(p)) == ""
    assert history_expand.expand(_x(tmp_path, "off"), "where is the login", runner=lambda p: called.append(p)) == ""
    assert called == []


def test_keywords_are_cleaned_cached_and_a_failure_gives_nothing(tmp_path):
    cfg = _x(tmp_path, work_projects=["broffice"])
    seen = []

    def runner(prompt):
        seen.append(prompt)
        return 'sure: {"keywords": ["login", "auth", "<word>", "broffice", "sign-in"], "other_language": ["вход", "auth"]}'
    out = history_expand.expand(cfg, "where is the login", runner=runner)
    assert out.split() == ["auth", "broffice", "sign", "in", "вход"]  # no query word, no placeholder, no repeats
    assert "broffice" in seen[0] and "where is the login" in seen[0]
    assert history_expand.expand(cfg, "where is the login", runner=runner) == out and len(seen) == 1  # cached

    def broken(prompt):
        raise OSError("ollama down")
    assert history_expand.expand(cfg, "another question here", runner=broken) == ""
    assert history_expand.expand(cfg, "a third question", runner=lambda p: "auth broffice login") == ""  # not JSON: skipped
    assert history_expand.expand(cfg, "a fourth question", runner=lambda p: '{"keywords": []}') == ""


def test_expansion_finds_a_chat_the_typed_words_miss(tmp_path, monkeypatch):
    data = _data(tmp_path, CONVS)
    cfg = _cfg(data)
    cfg["history"]["expand"] = "ollama"
    history_index.sync(cfg, embedder=Fake())
    monkeypatch.setattr(history_index, "MAX_DF", 1.0)  # six chunks: every word would count as common
    monkeypatch.setattr(history_expand, "_ollama", lambda s, p: '{"keywords": ["tire", "rim"], "other_language": ["гума"]}')
    plain, _ = history_index.search({**cfg, "history": {**cfg["history"], "expand": "off"}}, "something about wheels",
                                    k=2, mode="keyword", include_old=True)
    assert plain == []  # none of the typed words is in any chat
    hits, _ = history_index.search(cfg, "something about wheels", k=2, mode="keyword", include_old=True)
    assert hits and "tire" in hits[0]["text"]
