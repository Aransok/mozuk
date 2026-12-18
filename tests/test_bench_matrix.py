"""Phase 4c C2-C5: benchmark matrix, baselines, Pareto chart, ranking. Fake model runners only: no Ollama, no Claude,
never the real config, never credentials."""
import argparse
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from mozuk import ask, history_index, models
from mozuk.bench import matrix, runner as bench_runner
from mozuk.config import load_config

QFILE = Path(__file__).parent / "bench_models" / "questions.json"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "missing.toml"))
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(history_index, "no_record_why", lambda *a, **k: "")


HITS = {
    "cart": "We decided to switch the cart from SQLite to Postgres because of locks.",
    "csrf": "Fixed the CSRF token error: the fetch now sends the X-CSRFToken header from the cookie.",
    "map": "We render the map with MapLibre because we need vector tiles and smooth zoom.",
}


def fake_search(cfg, q, k=5):
    low = q.lower()
    key = "cart" if "cart" in low else "csrf" if "csrf" in low else "map" if "map" in low else None
    if key is None:
        return []
    return [{"id": key, "ts": "2026-12-01T10:00:00Z", "project": "demo", "source": "code", "text": HITS[key]}]


def _first_note(prompt):
    m = re.search(r"^\[1\] \S+ \S+: (.*)$", prompt, re.M)
    return m.group(1) if m else ""


def fake_factory(calls=None, smart=("haiku", "sonnet")):
    """A runner per model. Smart models quote note [1] with a citation; the local model says NOT FOUND to anything
    about the map. The judge says yes when the given answer mentions the expected words."""
    def factory(cfg, backend, model, step):
        def run(prompt):
            if calls is not None:
                calls.append((step, backend, model))
            if step == "judge":
                exp = re.search(r"Expected answer: (.*)", prompt).group(1)
                given = re.search(r"Given answer: (.*)", prompt).group(1)
                text = "yes" if exp.split()[0].lower() in given.lower() else "no"
            elif "Notes:" not in prompt:
                text = "NOT FOUND"  # no memory: the model cannot know
            elif model not in smart and "MapLibre" in prompt:
                text = "NOT FOUND"
            else:
                text = _first_note(prompt) + " [1]"
            return {"text": text, "in": 1000, "out": 50, "cache_read": 0, "cache_write": 0, "measured": True}
        return run
    return factory


def _cfg(**extra):
    cfg = load_config()
    cfg.update(extra)
    return cfg


def test_question_file_loads_any_shape(tmp_path):
    qs = matrix.load_questions(QFILE)
    assert [q["id"] for q in qs] == ["t1", "t2", "t3", "t4", "t5"]
    assert qs[1]["expect"] == ["X-CSRFToken"] and qs[3]["expect_none"] and qs[2]["answer"]
    assert [matrix.scored_by(q) for q in qs] == ["expect", "expect", "judge", "none", ""]
    plain = tmp_path / "list.json"
    plain.write_text(json.dumps([{"q": "held-out style", "answer": "x"}]), "utf-8")
    assert matrix.load_questions(plain)[0]["id"] == "1"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([{"id": "a"}]), "utf-8")
    with pytest.raises(matrix.BenchError, match="no 'q'"):
        matrix.load_questions(bad)


def test_matrix_rows_numbers_and_costs(monkeypatch):
    monkeypatch.setattr(matrix, "grep_hits", fake_search)
    calls = []
    m = matrix.build_matrix(_cfg(), matrix.load_questions(QFILE), runner_factory=fake_factory(calls),
                            search=fake_search)
    by = {r["name"]: r for r in m["rows"]}
    assert list(by) == ["free", "balanced", "max", "free+nomem", "free+grep", "balanced+nomem", "balanced+grep",
                        "max+nomem", "max+grep"]
    assert by["free"]["steps"]["answer"] == "ollama:qwen2.5:3b" and by["max"]["steps"]["answer"] == "claude:sonnet"
    # 4 scored questions (t5 has no gold); free misses the map question, Claude rows get all 4
    assert (by["free"]["scored"], by["free"]["correct"], by["free"]["accuracy"]) == (4, 3, 0.75)
    assert by["balanced"]["accuracy"] == 1.0 and by["max"]["accuracy"] == 1.0
    assert by["balanced"]["per_question"] == {"t1": 1, "t2": 1, "t3": 1, "t4": 1, "t5": None}
    # no memory: only the "not in your history" question is right
    assert by["balanced+nomem"]["accuracy"] == 0.25
    # cost: local is free; haiku 1000 in + 50 out per answered question at the prices.toml rate, per 100 questions
    assert by["free"]["eur_per_100"] == 0
    p = m["prices"]["usd_per_mtok"]["haiku"]
    per_call = (1000 * p["input"] + 50 * p["output"]) / 1e6 / m["prices"]["usd_per_eur"]
    assert by["balanced"]["eur_per_100"] == pytest.approx(per_call * 4 * 100 / 5, abs=1e-4)  # 4 calls, 5 questions
    assert by["max"]["eur_per_100"] > by["balanced"]["eur_per_100"]
    assert by["balanced"]["tokens_in_per_100"] == 4000 * 100 // 5 and by["balanced"]["tokens_measured"]
    assert m["prices"]["source"].startswith("https://") and m["prices"]["copied"]
    assert all(r["p95_s"] >= r["p50_s"] >= 0 for r in m["rows"])
    # the judge is the same for every row (default judge step: haiku) and its tokens are not in the row cost
    assert m["judge"] == "claude:haiku"
    assert {c[2] for c in calls if c[0] == "judge"} == {"haiku"}
    assert by["free"]["judge_calls"] == 0 and by["balanced"]["judge_calls"] == 2  # two agreeing votes


def test_matrix_holds_numbers_only(monkeypatch):
    monkeypatch.setattr(matrix, "grep_hits", fake_search)
    qs = matrix.load_questions(QFILE)
    text = json.dumps(matrix.build_matrix(_cfg(), qs, runner_factory=fake_factory(), search=fake_search))
    for q in qs:
        assert q["q"] not in text
    for h in HITS.values():
        assert h not in text and "Postgres" not in text


def test_try_row_and_bad_options():
    qs = matrix.load_questions(QFILE)
    m = matrix.build_matrix(_cfg(), qs, presets=["free"], tries=[matrix.parse_try("answer=haiku")], baselines=[],
                            runner_factory=fake_factory(), search=fake_search)
    assert [r["name"] for r in m["rows"]] == ["free", "free+answer=haiku"]
    assert m["rows"][1]["kind"] == "try" and m["rows"][1]["steps"]["answer"] == "claude:haiku"
    with pytest.raises(matrix.BenchError, match="own index"):
        matrix.parse_try("embed=embeddinggemma:300m")
    with pytest.raises(matrix.BenchError, match="steps you can try"):
        matrix.parse_try("judge=haiku")
    with pytest.raises(matrix.BenchError, match="STEP=VALUE"):
        matrix.parse_try("answer")
    with pytest.raises(matrix.BenchError, match="unknown preset"):
        matrix.plan(_cfg(), ["cheap"])
    with pytest.raises(models.ModelError, match="not a model choice"):
        matrix.build_matrix(_cfg(), qs, presets=["free"], tries=[("answer", "gpt")], baselines=[],
                            runner_factory=fake_factory(), search=fake_search)


def test_users_own_answer_key_does_not_override_the_preset_rows():
    cfg = _cfg(models={"answer": "sonnet", "expand": "ollama:qwen2.5:3b"})
    rows = {r["name"]: r for r in matrix.plan(cfg, ["free"], baselines=[])}
    assert models.resolve(rows["free"]["cfg"], "answer")["model"] == "qwen2.5:3b"
    assert models.resolve(rows["free"]["cfg"], "expand")["backend"] == "ollama"  # search keys stay


def test_claude_step_without_cli_fails_before_any_call(monkeypatch, tmp_path):
    monkeypatch.setattr(models.shutil, "which", lambda name: None)
    ran = []
    monkeypatch.setattr(matrix.subprocess, "run", lambda *a, **k: ran.append(a))
    with pytest.raises(models.ModelError, match="not on PATH"):
        matrix.build_matrix(_cfg(), matrix.load_questions(QFILE), presets=["free", "balanced"], search=fake_search)
    assert ran == []
    out = []
    args = argparse.Namespace(bench_cmd="models", questions=str(QFILE), presets="balanced", tries=[], baselines="none",
                              judge=None, demo=False, out=str(tmp_path / "m.json"))
    assert matrix.run_cli(_cfg(), args, out=out.append) == 2
    assert "`claude` is not on PATH" in out[0] and not (tmp_path / "m.json").exists()


def test_free_preset_with_local_judge_needs_no_claude(monkeypatch):
    monkeypatch.setattr(models.shutil, "which", lambda name: None)
    seen = []
    f = fake_factory(seen)
    m = matrix.build_matrix(_cfg(), matrix.load_questions(QFILE), presets=["free"], baselines=["grep"],
                            judge_value="ollama:qwen2.5:3b", runner_factory=f, search=fake_search)
    assert m["judge"] == "ollama:qwen2.5:3b" and {c[1] for c in seen} == {"ollama"}


def test_runner_errors_are_counted_not_dropped():
    def factory(cfg, backend, model, step):
        def run(prompt):
            raise ConnectionError("ollama down")
        return run
    m = matrix.build_matrix(_cfg(), matrix.load_questions(QFILE), presets=["free"], baselines=[],
                            runner_factory=factory, search=fake_search)
    r = m["rows"][0]
    assert r["errors"] == 4 and r["correct"] == 1 and r["accuracy"] == 0.25  # only the not-found question is right
    always = matrix.build_matrix(_cfg(), [{"id": "n", "q": "x", "expect": [], "expect_none": True, "answer": ""}],
                                 presets=["free"], baselines=[], runner_factory=factory,
                                 search=lambda cfg, q, k=5: fake_search(cfg, "cart"))
    assert always["rows"][0]["correct"] == 0  # an error is never a right "not found"


def test_real_runners_read_token_counts(monkeypatch):
    class Resp:
        def __init__(self, data):
            self.data = data

        def read(self):
            return json.dumps(self.data).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(matrix.urllib.request, "urlopen",
                        lambda req, timeout: Resp({"response": "Postgres [1]", "prompt_eval_count": 812,
                                                   "eval_count": 9}))
    tok = matrix.make_runner({"ollama_url": "http://127.0.0.1:9"}, "ollama", "qwen2.5:3b", "answer")("p")
    assert (tok["text"], tok["in"], tok["out"], tok["measured"]) == ("Postgres [1]", 812, 9, True)
    monkeypatch.setattr(models.shutil, "which", lambda name: "/fake/bin/claude")
    cmds = []

    class Done:
        returncode, stderr = 0, ""
        stdout = json.dumps({"result": "Postgres [1]", "usage": {"input_tokens": 10, "output_tokens": 7,
                                                                  "cache_read_input_tokens": 3000,
                                                                  "cache_creation_input_tokens": 200}})

    monkeypatch.setattr(matrix.subprocess, "run", lambda cmd, **k: cmds.append(cmd) or Done())
    tok = matrix.make_runner({}, "claude", "sonnet", "answer")("p")
    assert tok == {"text": "Postgres [1]", "in": 10, "out": 7, "cache_read": 3000, "cache_write": 200,
                   "measured": True}
    cmd = cmds[0]
    assert cmd[0] == "/fake/bin/claude" and cmd[cmd.index("--model") + 1] == "sonnet"
    assert cmd[cmd.index("--output-format") + 1] == "json" and "--no-session-persistence" in cmd
    Done.stdout = "plain text reply"
    assert matrix.make_runner({}, "claude", "haiku", "answer")("abcd" * 10)["measured"] is False
    with pytest.raises(models.ModelError):
        matrix.make_runner({}, "off", "", "answer")


def _row(name, kind, acc, eur, p50=1.0, answer="ollama:qwen2.5:3b"):
    return {"name": name, "kind": kind, "accuracy": acc, "eur_per_100": eur, "p50_s": p50, "p95_s": p50 * 2,
            "steps": {"answer": answer, "expand": "off", "rerank": "off"}}


def _matrix(rows, default="free"):
    return {"version": 1, "dataset": "fake", "questions": 4, "judge": "claude:haiku", "default_preset": default,
            "rows": rows}


def test_ranking_flags_a_default_that_is_not_top():
    m = _matrix([_row("free", "preset", 0.75, 0), _row("balanced", "preset", 1.0, 0.04, answer="claude:haiku"),
                 _row("max", "preset", 1.0, 0.4, answer="claude:sonnet"), _row("free+grep", "baseline", 0.5, 0)])
    rk = matrix.ranking(m)
    assert rk["rows"] == ["balanced", "max", "free", "free+grep"]
    assert [t["value"] for t in rk["steps"]["answer"]] == ["claude:haiku", "claude:sonnet", "ollama:qwen2.5:3b"]
    assert "expand" not in rk["steps"]  # no row varies it
    assert rk["flags"] == ["answer: default preset 'free' uses ollama:qwen2.5:3b, top row is claude:haiku (balanced)"]
    md = matrix.ranking_md(m)
    assert "| 1 | balanced | preset | claude:haiku | 100.0% |" in md and "FLAG answer" in md
    m["default_preset"] = "balanced"
    assert matrix.ranking(m)["flags"] == []
    assert "none: the default preset is the top row" in matrix.ranking_md(m)


def test_pareto_front():
    rows = [_row("a", "preset", 0.75, 0), _row("b", "preset", 1.0, 0.04), _row("c", "preset", 1.0, 0.4),
            _row("d", "baseline", 0.5, 0.01), _row("e", "baseline", None, 0)]
    assert [r["name"] for r in matrix.pareto(rows)] == ["a", "b"]


def test_chart_is_drawn_from_the_matrix_file(tmp_path, monkeypatch):
    monkeypatch.setattr(matrix, "grep_hits", fake_search)
    m = matrix.build_matrix(_cfg(), matrix.load_questions(QFILE), runner_factory=fake_factory(), search=fake_search,
                            dataset="fake-5")
    path = tmp_path / "matrix.json"
    path.write_text(json.dumps(m), "utf-8")
    out = []
    args = argparse.Namespace(bench_cmd="chart", matrix=str(path), out=str(tmp_path / "pareto.svg"))
    assert matrix.run_cli(_cfg(), args, out=out.append) == 0
    svg = (tmp_path / "pareto.svg").read_text("utf-8")
    root = ET.fromstring(svg)
    ns = "{http://www.w3.org/2000/svg}"
    assert len(root.findall(f".//{ns}g/{ns}circle")) == 3  # the three presets
    assert len(root.findall(f".//{ns}g/{ns}rect")) == 6  # the six baselines
    assert root.find(f"{ns}polyline") is not None  # the Pareto front
    titles = [t.text for t in root.iter(f"{ns}title")]
    assert any(t.startswith("balanced: 100.0%") for t in titles)
    assert "fake-5, 5 questions" in svg and "—" not in svg
    args = argparse.Namespace(bench_cmd="rank", matrix=str(path), out=str(tmp_path / "rank.md"))
    assert matrix.run_cli(_cfg(), args, out=out.append) == 0
    assert "FLAG answer: default preset 'free'" in (tmp_path / "rank.md").read_text("utf-8")
    empty = _matrix([_row("a", "preset", None, 0)])
    with pytest.raises(matrix.BenchError, match="nothing to chart"):
        matrix.chart_svg(empty)
    bad = tmp_path / "bad.json"
    bad.write_text("{}", "utf-8")
    assert matrix.run_cli(_cfg(), argparse.Namespace(bench_cmd="chart", matrix=str(bad), out="x.svg"),
                          out=out.append) == 2


def test_cli_parser_has_the_new_commands(tmp_path, monkeypatch):
    p = argparse.ArgumentParser()
    bench_runner.add_bench_parser(p.add_subparsers(dest="cmd"))
    a = p.parse_args(["bench", "models", "--questions", "q.json", "--presets", "free", "--try", "answer=haiku",
                      "--try", "expand=ollama", "--baselines", "none", "--out", "m.json"])
    assert (a.bench_cmd, a.presets, a.tries, a.baselines) == ("models", "free", ["answer=haiku", "expand=ollama"],
                                                              "none")
    assert p.parse_args(["bench", "chart", "m.json", "--out", "p.svg"]).bench_cmd == "chart"
    assert p.parse_args(["bench", "rank", "m.json"]).out is None
    seen = []
    monkeypatch.setattr(matrix, "run_cli", lambda cfg, args: seen.append(args.bench_cmd) or 0)
    assert bench_runner.run_from_args({}, p.parse_args(["bench", "rank", "m.json"])) == 0 and seen == ["rank"]


def test_cli_writes_matrix_with_fake_runners(tmp_path, monkeypatch):
    monkeypatch.setattr(matrix, "grep_hits", fake_search)
    monkeypatch.setattr(history_index, "lookup", lambda cfg, q, k=5, **kw: fake_search(cfg, q, k))
    monkeypatch.setattr(history_index, "evidence", lambda hits: None)
    out = []
    args = argparse.Namespace(bench_cmd="models", questions=str(QFILE), presets="free,balanced", tries=[],
                              baselines="grep", judge=None, demo=False, out=str(tmp_path / "m.json"))
    assert matrix.run_cli(_cfg(), args, out=out.append, runner_factory=fake_factory()) == 0
    m = json.loads((tmp_path / "m.json").read_text("utf-8"))
    assert [r["name"] for r in m["rows"]] == ["free", "balanced", "free+grep", "balanced+grep"]
    assert m["dataset"] == "questions" and m["question_ids"] == ["t1", "t2", "t3", "t4", "t5"]
    assert out[0].startswith("wrote ") and "acc=" in out[1]
    args.questions = None
    assert matrix.run_cli(_cfg(), args, out=out.append) == 2 and "--questions FILE is required" in out[-1]


def test_end_to_end_on_the_demo_history(tmp_path):
    """Real search and real grep over the synthetic demo index (keyword only: no Ollama), fake answer models."""
    cfg = {"data_dir": tmp_path / "mozuk" / "data", "projects_root": tmp_path / "claude" / "projects",
           "claude_home": tmp_path / "claude", "zstd_level": 3, "ollama_url": "http://127.0.0.1:9"}
    cfg["projects_root"].mkdir(parents=True)
    out = []
    args = argparse.Namespace(bench_cmd="models", questions=None, presets="free,balanced", tries=[],
                              baselines="nomem,grep", judge=None, demo=True, out=str(tmp_path / "demo.json"))
    assert matrix.run_cli(cfg, args, out=out.append, runner_factory=fake_factory(smart=("haiku", "sonnet",
                                                                                       "qwen2.5:3b"))) == 0
    m = json.loads((tmp_path / "demo.json").read_text("utf-8"))
    assert m["dataset"] == "mozuk-demo" and m["questions"] == len(matrix.DEMO_QUESTIONS)
    by = {r["name"]: r for r in m["rows"]}
    assert by["balanced+nomem"]["correct"] == 1  # only the never-discussed question
    assert by["balanced"]["accuracy"] > by["balanced+nomem"]["accuracy"]
    assert by["balanced+grep"]["accuracy"] > by["balanced+nomem"]["accuracy"]
    assert by["free"]["eur_per_100"] == 0 < by["balanced"]["eur_per_100"]
    assert not (Path(cfg["data_dir"]) / "history").exists()  # the real data dir is untouched
    assert ask.NOT_FOUND not in json.dumps(m)
