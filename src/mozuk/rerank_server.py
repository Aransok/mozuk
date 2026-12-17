# SPDX-License-Identifier: AGPL-3.0-or-later
"""`mozuk rerank start`: serve the optional reranker with the llama-server that ships with Ollama (alpha A1).

The model (bge-reranker-v2-m3 Q8_0, the one Phase 4b E1 measured) lives in <data>/models/ and is downloaded once,
checked against a pinned size and sha256. The server runs detached on the CUDA backend; search uses it only when
[history] rerank_url in config.toml points at it (history_rerank turns it off again when it is slow or down).
"""
import hashlib
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from mozuk import history_rerank

MODEL = "bge-reranker-v2-m3-Q8_0.gguf"
URL = "https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF/resolve/main/" + MODEL
SIZE = 635_676_416
SHA256 = "a43c7c9b11a4c1517e5bf95151960e1621d1b72f7a493364b01e386cf1aaa1d3"
LICENCE = "Apache-2.0 (BAAI bge-reranker-v2-m3; GGUF by gpustack)"
PORT = 8799
ARGS = ["--rerank", "-ngl", "99", "-c", "32768", "-b", "8192", "-ub", "8192", "--parallel", "32"]  # as measured in E1
WAIT = 120  # seconds for the server to load the model


def ollama_lib():
    return Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "lib" / "ollama"


def model_path(cfg):
    return Path(cfg["data_dir"]) / "models" / MODEL


def ensure_model(cfg, fetch=urllib.request.urlopen):
    """The model file, downloaded once (with a size and licence line) and checked; a bad download leaves no file."""
    p = model_path(cfg)
    if p.exists():
        return p
    print(f"mozuk: downloading the reranker once: {MODEL}, {SIZE / 1e6:.0f} MB, licence {LICENCE}, from {URL}")
    p.parent.mkdir(parents=True, exist_ok=True)
    part, h, n = p.with_name(p.name + ".part"), hashlib.sha256(), 0
    with fetch(URL, timeout=60) as r, open(part, "wb") as f:
        while b := r.read(1 << 20):
            f.write(b)
            h.update(b)
            n += len(b)
    if n != SIZE or h.hexdigest() != SHA256:
        part.unlink()
        raise RuntimeError(f"reranker download failed its check ({n} bytes, sha256 {h.hexdigest()[:12]}); nothing kept")
    part.replace(p)
    return p


def command(lib, model, port):
    """argv and env: Ollama's llama-server with its CUDA dir first on PATH, else it falls back to the CPU."""
    cuda = lib / "cuda_v12"
    env = {**os.environ, "GGML_BACKEND_PATH": str(cuda / "ggml-cuda.dll"),
           "PATH": os.pathsep.join([str(cuda), str(lib), os.environ.get("PATH", "")])}
    return [str(lib / "llama-server.exe"), "-m", str(model), "--host", "127.0.0.1", "--port", str(port), *ARGS], env


def _up(url):
    try:
        urllib.request.urlopen(url + "/health", timeout=1)
        return True
    except OSError:
        return False


def start(cfg, port=PORT, popen=subprocess.Popen, lib=None, wait=WAIT):
    url = f"http://127.0.0.1:{port}"
    if _up(url):
        print(f"mozuk: a reranker already answers at {url}")
    else:
        lib = lib or ollama_lib()
        if not (lib / "llama-server.exe").exists():
            print(f"mozuk: no llama-server.exe under {lib}; install Ollama for Windows first", file=sys.stderr)
            return 1
        try:
            model = ensure_model(cfg)
        except (OSError, RuntimeError) as e:
            print(f"mozuk: {e}", file=sys.stderr)
            return 1
        argv, env = command(lib, model, port)
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=flags)  # detached: it keeps serving after this command ends
        t = time.monotonic()
        while not _up(url):
            if proc.poll() is not None or time.monotonic() - t > wait:
                if proc.poll() is None:
                    proc.kill()
                print("mozuk: the reranker server did not start", file=sys.stderr)
                return 1
            time.sleep(0.5)
        print(f"mozuk: reranker started at {url} (pid {proc.pid}; stop it with: taskkill /pid {proc.pid})")
    if not history_rerank.healthy(url):  # prints why (CPU backend, or no /rerank answer)
        return 1
    if history_rerank.settings(cfg)["url"] != url:
        print(f'mozuk: to use it, add to ~/.mozuk/config.toml under [history]: rerank_url = "{url}"')
    return 0
