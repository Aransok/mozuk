# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model presets and the one place a step finds its model (Phase 4c C1).

[models] preset = "free" | "balanced" | "max" sets the steps; a per-step key always wins; no preset and no keys means
every step keeps the default it had before C1. See specs/phase-4c-model-choice.md, "C1 build notes".

Claude steps run only through the user's own `claude` CLI. When it is missing, a Claude step fails with ModelError.
Mozuk never falls back to anything else and never reads Claude credentials.
"""
import json
import shutil
import subprocess
import tempfile
import urllib.request

STEPS = ("embed", "rerank", "summary", "expand", "answer", "judge")
TEXT_STEPS = ("summary", "expand", "answer", "judge")
LOCAL_LLM = "qwen2.5:3b"
RERANK_MODEL = "bge-reranker-v2-m3"
CLAUDE_MODELS = ("haiku", "sonnet")
OLLAMA_TIMEOUT = 90
CLAUDE_TIMEOUT = 180

# What each step used before C1. Embed is filled in from forge/embed.py at resolve time (no import cycle).
DEFAULTS = {"rerank": ("off", ""), "summary": ("off", ""), "expand": ("off", ""), "answer": ("off", ""),
            "judge": ("claude", "haiku")}
PRESETS = {
    "free": {"summary": ("ollama", LOCAL_LLM), "answer": ("ollama", LOCAL_LLM), "judge": ("ollama", LOCAL_LLM)},
    "balanced": {"summary": ("claude", "haiku"), "answer": ("claude", "haiku"), "judge": ("claude", "haiku")},
    "max": {"summary": ("claude", "sonnet"), "answer": ("claude", "sonnet"), "judge": ("claude", "sonnet")},
}
PRESET_STEPS = ("summary", "answer", "judge")
# Embedding and rerank stay local in every preset (Claude has neither); expand runs inside each search, so presets
# leave it alone until C5 measures it.


class ModelError(RuntimeError):
    """A step is set to something that cannot run: an unknown value, or a Claude step with no `claude` CLI."""


def _text_value(step, value):
    """'off' | 'ollama:<model>' | 'ollama' | 'haiku' | 'sonnet' -> (backend, model)."""
    v = str(value).strip()
    low = v.lower()
    if low in ("off", "", "none"):
        return "off", ""
    if low in CLAUDE_MODELS:
        return "claude", low
    if low == "ollama":
        return "ollama", LOCAL_LLM
    if low.startswith("ollama:") and v[7:].strip():
        return "ollama", v[7:].strip()
    raise ModelError(f"[models] {step} = {v!r} is not a model choice; use off, ollama:<model>, haiku or sonnet")


def _legacy(cfg, step):
    """The per-step key that existed before C1, as (backend, model), or None when it is not set."""
    h = cfg.get("history", {})
    if step == "embed" and cfg.get("embedder"):
        return "local", str(cfg["embedder"])
    if step == "rerank" and h.get("rerank_url"):
        return "http", RERANK_MODEL
    if step in ("summary", "expand") and step in h:
        mode = str(h[step]).lower()
        if mode == "ollama":
            return "ollama", str(h.get(f"{step}_model", LOCAL_LLM))
        if mode in CLAUDE_MODELS:
            return "claude", mode
        return "off", ""
    return None


def preset_name(cfg):
    name = cfg.get("models", {}).get("preset")
    if name is None or name == "":
        return None
    if name not in PRESETS:
        raise ModelError(f"[models] preset = {name!r} is unknown; use one of: {', '.join(PRESETS)}")
    return name


def resolve(cfg, step):
    """{"step", "backend", "model", "source"} for one step. Order: [models] <step>, the older per-step key, the
    preset, today's default."""
    if step not in STEPS:
        raise ModelError(f"unknown step {step!r}; steps: {', '.join(STEPS)}")
    m = cfg.get("models", {})

    def out(backend, model, source):
        return {"step": step, "backend": backend, "model": model, "source": source}

    if step in m and m[step] is not None:
        v = m[step]
        if step == "embed":
            return out("local", str(v), "models.embed")
        if step == "rerank":
            s = str(v).strip()
            if s.lower() in ("off", ""):
                return out("off", "", "models.rerank")
            if not s.startswith(("http://", "https://")):
                raise ModelError(f"[models] rerank = {s!r} is not a reranker; use off or the reranker's http URL")
            return out("http", RERANK_MODEL, "models.rerank")
        return out(*_text_value(step, v), f"models.{step}")
    old = _legacy(cfg, step)
    if old:
        return out(*old, "history." + step if step in ("summary", "expand") else
                   ("embedder" if step == "embed" else "history.rerank_url"))
    preset = preset_name(cfg) if step in PRESET_STEPS else None  # a bad preset is an error only where it applies
    if preset:
        return out(*PRESETS[preset][step], f"preset:{preset}")
    if step == "embed":
        from mozuk.forge.embed import DEFAULT_MODEL
        return out("local", DEFAULT_MODEL, "default")
    return out(*DEFAULTS[step], "default")


def rerank_url(cfg):
    """The reranker URL the rerank step resolves to, or "" when it is off."""
    r = resolve(cfg, "rerank")
    if r["backend"] != "http":
        return ""
    v = cfg.get("models", {}).get("rerank")
    return str(v).strip() if r["source"] == "models.rerank" else str(cfg.get("history", {}).get("rerank_url", ""))


def claude_path(step):
    """The `claude` CLI, or ModelError. Never a fallback, never credentials."""
    path = shutil.which("claude")
    if not path:
        raise ModelError(f"the {step} step is set to a Claude model, which Mozuk runs only through your own `claude` CLI, "
                         "and `claude` is not on PATH. Install Claude Code and log in, or set [models] preset = \"free\" "
                         f"or [models] {step} = \"ollama:{LOCAL_LLM}\" (or \"off\") in config.toml")
    return path


def claude_call(model, prompt, path=None):
    """One fresh, tool-less, non-persisted `claude -p` call with the given model alias, from a temp dir."""
    from mozuk.forge.label import CLAUDE_CMD
    cmd = [path or claude_path(f"{model} call"), *CLAUDE_CMD[1:], "--setting-sources", ""]
    cmd[cmd.index("--model") + 1] = model
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", cwd=tmp,
                           timeout=CLAUDE_TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError(f"claude exited {r.returncode}: {r.stderr.strip()[:200]}")
    return r.stdout


def ollama_call(cfg, model, prompt, timeout=OLLAMA_TIMEOUT, options=None):
    body = json.dumps({"model": model, "prompt": prompt, "stream": False, "keep_alive": "10m",
                       "options": options or {"temperature": 0}}).encode()
    url = cfg.get("ollama_url", "http://127.0.0.1:11434")
    req = urllib.request.Request(url + "/api/generate", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - the configured local Ollama
        return json.loads(r.read())["response"]


def runner(cfg, step):
    """prompt -> reply for a text step, or None when the step is off. A Claude step checks for the CLI here, so a
    missing CLI fails at once with ModelError instead of once per call."""
    if step not in TEXT_STEPS:
        raise ModelError(f"{step} is not a text step; text steps: {', '.join(TEXT_STEPS)}")
    r = resolve(cfg, step)
    if r["backend"] == "off":
        return None
    if r["backend"] == "claude":
        path = claude_path(step)
        if r["model"] == "haiku":
            from mozuk.forge.tags import haiku_runner
            return haiku_runner  # the exact call every Haiku step made before C1
        return lambda prompt: claude_call(r["model"], prompt, path)
    return lambda prompt: ollama_call(cfg, r["model"], prompt)


def table(cfg):
    """[(step, backend, model, source)] for every step; names only, no URLs or keys."""
    rows = []
    for step in STEPS:
        r = resolve(cfg, step)
        rows.append((step, r["backend"], r["model"] or "-", r["source"]))
    return rows


def run_cli(cfg):
    try:
        rows = table(cfg)
        name = preset_name(cfg)
    except ModelError as e:
        print(f"mozuk models: {e}")
        return 2
    print(f"preset: {name or 'none (defaults)'}")
    w = max(len(s) for s in STEPS)
    for step, backend, model, source in rows:
        print(f"{step:<{w}}  {backend:<6}  {model:<20}  {source}")
    if any(r[1] == "claude" for r in rows) and not shutil.which("claude"):
        print("note: the `claude` CLI is not on PATH, so the claude steps above will fail until it is installed")
    return 0
