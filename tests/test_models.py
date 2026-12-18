"""Phase 4c C1: model presets and the per-step resolver. Never reads the real config, never calls a model."""
import pytest

from mozuk import cli, history_eval, history_expand, history_rerank, history_summary, models
from mozuk.config import load_config
from mozuk.forge import embed


@pytest.fixture(autouse=True)
def _no_real_config(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "missing.toml"))
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))


def _cfg(models_section=None, **top):
    cfg = load_config()
    if models_section is not None:
        cfg["models"] = models_section
    cfg.update(top)
    return cfg


def _pick(cfg):
    return {s: (r["backend"], r["model"]) for s in models.STEPS for r in [models.resolve(cfg, s)]}


def test_tests_do_not_see_a_real_config():
    assert "models" not in load_config() and "history" not in load_config()


def test_no_preset_keeps_todays_defaults_exactly():
    cfg = _cfg()
    assert _pick(cfg) == {"embed": ("local", "bge-m3"), "rerank": ("off", ""), "summary": ("off", ""),
                          "expand": ("off", ""), "answer": ("off", ""), "judge": ("claude", "haiku")}
    assert all(models.resolve(cfg, s)["source"] == "default" for s in models.STEPS)
    assert history_summary.settings(cfg)["mode"] == "off" and history_summary.settings(cfg)["model"] == "qwen2.5:3b"
    assert history_expand.settings(cfg)["mode"] == "off" and history_expand.settings(cfg)["model"] == "qwen2.5:3b"
    assert history_rerank.settings(cfg) == {"url": "", "pool": 20}
    assert models.resolve(cfg, "embed")["model"] == embed.DEFAULT_MODEL == "bge-m3"
    assert models.runner(cfg, "summary") is None and models.runner(cfg, "answer") is None


def test_older_per_step_keys_still_work_without_a_preset():
    cfg = _cfg(embedder="embeddinggemma:300m",
               history={"summary": "haiku", "expand": "ollama", "expand_model": "llama3.2:3b",
                        "rerank_url": "http://127.0.0.1:8799"})
    assert history_summary.settings(cfg)["mode"] == "haiku" and history_summary.settings(cfg)["model"] == "haiku"
    assert history_expand.settings(cfg)["mode"] == "ollama" and history_expand.settings(cfg)["model"] == "llama3.2:3b"
    assert history_rerank.settings(cfg)["url"] == "http://127.0.0.1:8799"
    assert models.resolve(cfg, "embed")["model"] == "embeddinggemma:300m"


@pytest.mark.parametrize("preset,backend,model", [("free", "ollama", "qwen2.5:3b"), ("balanced", "claude", "haiku"),
                                                  ("max", "claude", "sonnet")])
def test_each_preset_loads(tmp_path, monkeypatch, preset, backend, model):
    path = tmp_path / "preset.toml"
    path.write_text(f'[models]\npreset = "{preset}"\n', "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(path))
    cfg = load_config()
    picked = _pick(cfg)
    for step in ("summary", "answer", "judge"):
        assert picked[step] == (backend, model)
        assert models.resolve(cfg, step)["source"] == f"preset:{preset}"
    assert picked["embed"] == ("local", "bge-m3")  # local in every preset
    assert picked["rerank"] == ("off", "") and picked["expand"] == ("off", "")
    assert history_summary.settings(cfg)["mode"] == ("ollama" if backend == "ollama" else model)


def test_a_per_step_key_wins_over_the_preset():
    cfg = _cfg({"preset": "max", "summary": "ollama:llama3.2:3b", "judge": "haiku", "answer": "off",
                "embed": "embeddinggemma:300m", "rerank": "http://127.0.0.1:9000", "expand": "sonnet"})
    assert _pick(cfg) == {"embed": ("local", "embeddinggemma:300m"), "rerank": ("http", "bge-reranker-v2-m3"),
                          "summary": ("ollama", "llama3.2:3b"), "expand": ("claude", "sonnet"),
                          "answer": ("off", ""), "judge": ("claude", "haiku")}
    assert models.resolve(cfg, "summary")["source"] == "models.summary"
    assert history_rerank.settings(cfg)["url"] == "http://127.0.0.1:9000"


def test_older_per_step_keys_also_win_over_the_preset():
    cfg = _cfg({"preset": "max"}, history={"summary": "ollama", "summary_model": "llama3.2:3b"})
    assert models.resolve(cfg, "summary") == {"step": "summary", "backend": "ollama", "model": "llama3.2:3b",
                                              "source": "history.summary"}
    assert models.resolve(cfg, "judge")["model"] == "sonnet"


def test_models_rerank_off_beats_an_older_rerank_url():
    cfg = _cfg({"rerank": "off"}, history={"rerank_url": "http://127.0.0.1:8799"})
    assert history_rerank.settings(cfg)["url"] == "" and not history_rerank.on(cfg)


def test_bad_values_are_clear_errors_not_fallbacks():
    with pytest.raises(models.ModelError, match="preset"):
        models.resolve(_cfg({"preset": "turbo"}), "summary")
    with pytest.raises(models.ModelError, match="summary"):
        models.resolve(_cfg({"summary": "gpt-4"}), "summary")
    with pytest.raises(models.ModelError, match="rerank"):
        models.resolve(_cfg({"rerank": "bge"}), "rerank")
    assert models.resolve(_cfg({"preset": "turbo"}), "embed")["model"] == "bge-m3"  # presets never touch embed


@pytest.mark.parametrize("step", ["summary", "answer", "judge"])
def test_a_claude_step_without_the_cli_fails_clearly(monkeypatch, step):
    monkeypatch.setattr(models.shutil, "which", lambda name: None)
    called = []
    monkeypatch.setattr(models.subprocess, "run", lambda *a, **k: called.append(a))
    for cfg in (_cfg({"preset": "balanced"}), _cfg({"preset": "max"})):
        with pytest.raises(models.ModelError, match=r"`claude` CLI.*not on PATH") as e:
            models.runner(cfg, step)
        assert "credential" not in str(e.value).lower()
    assert called == []  # failed before any call, nothing else tried


def test_daily_summaries_say_why_when_the_cli_is_missing(monkeypatch):
    monkeypatch.setattr(models.shutil, "which", lambda name: None)
    line = history_summary.daily(_cfg({"preset": "balanced"}), free=lambda: 1 << 40)
    assert line.startswith("skipped:") and "`claude` CLI" in line


def test_held_out_eval_stops_on_a_missing_cli(monkeypatch, capsys):
    monkeypatch.setattr(models.shutil, "which", lambda name: None)
    assert history_eval.run_cli(_cfg({"preset": "max"}), held=True) == 2
    assert "`claude` CLI" in capsys.readouterr().err


def test_the_haiku_runner_is_the_one_used_before(monkeypatch):
    monkeypatch.setattr(models.shutil, "which", lambda name: "/usr/bin/claude")
    from mozuk.forge.tags import haiku_runner
    assert models.runner(_cfg(), "judge") is haiku_runner


def test_a_sonnet_step_calls_the_cli_with_sonnet(monkeypatch):
    monkeypatch.setattr(models.shutil, "which", lambda name: "/usr/bin/claude")
    seen = {}

    class R:
        returncode, stdout, stderr = 0, "ok", ""

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return R()
    monkeypatch.setattr(models.subprocess, "run", fake_run)
    assert models.runner(_cfg({"preset": "max"}), "answer")("hi") == "ok"
    cmd = seen["cmd"]
    assert cmd[0] == "/usr/bin/claude" and cmd[cmd.index("--model") + 1] == "sonnet" and "--tools" in cmd


def test_mozuk_models_prints_each_step(tmp_path, monkeypatch, capsys):
    path = tmp_path / "c.toml"
    path.write_text('[models]\npreset = "balanced"\nsummary = "ollama:qwen2.5:3b"\nrerank = "http://127.0.0.1:8799"\n', "utf-8")
    monkeypatch.setenv("MOZUK_CONFIG", str(path))
    assert cli.main(["models"]) == 0
    out = capsys.readouterr().out
    assert "preset: balanced" in out
    lines = {ln.split()[0]: ln.split()[1:] for ln in out.splitlines()[1:] if ln and ln.split()[0] in models.STEPS}
    assert set(lines) == set(models.STEPS)
    assert lines["summary"][:2] == ["ollama", "qwen2.5:3b"] and lines["answer"][:2] == ["claude", "haiku"]
    assert lines["rerank"][:2] == ["http", "bge-reranker-v2-m3"]
    assert "://" not in out  # names only, never a URL
