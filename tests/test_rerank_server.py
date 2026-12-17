"""A1: `mozuk rerank start` with a fake llama-server: launch, health, config hint, checked download."""
import hashlib
import io
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mozuk import history_rerank, rerank_server as rs


class Fake(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

    def do_POST(self):
        docs = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["documents"]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"results": [{"index": i, "relevance_score": 1.0} for i in range(len(docs))]}).encode())

    def log_message(self, *a):
        pass


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Proc:
    pid = 4242

    def poll(self):
        return None

    def kill(self):
        pass


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(history_rerank, "_health", {})
    lib = tmp_path / "ollama"
    (lib / "cuda_v12").mkdir(parents=True)
    (lib / "llama-server.exe").write_bytes(b"")
    model = tmp_path / "data" / "models" / rs.MODEL
    model.parent.mkdir(parents=True)
    model.write_bytes(b"gguf")
    servers = []
    yield {"data_dir": tmp_path / "data", "history": {}}, lib, servers
    for s in servers:
        s.shutdown()


def fake_popen(servers, seen):
    def popen(argv, env=None, **kw):
        seen.update(argv=argv, env=env, kw=kw)
        srv = HTTPServer(("127.0.0.1", int(argv[argv.index("--port") + 1])), Fake)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return Proc()
    return popen


def test_start_launches_llama_server_on_cuda_and_prints_the_config_line(setup, capsys):
    cfg, lib, servers = setup
    seen, port = {}, free_port()
    assert rs.start(cfg, port=port, popen=fake_popen(servers, seen), lib=lib) == 0
    assert seen["argv"][0] == str(lib / "llama-server.exe") and "--rerank" in seen["argv"]
    assert seen["argv"][seen["argv"].index("-m") + 1] == str(rs.model_path(cfg))
    assert seen["env"]["PATH"].startswith(str(lib / "cuda_v12"))
    out = capsys.readouterr().out
    assert f'rerank_url = "http://127.0.0.1:{port}"' in out and "pid 4242" in out


def test_already_running_is_reused_and_no_hint_when_configured(setup, capsys):
    cfg, lib, servers = setup
    port = free_port()
    fake_popen(servers, {})(["x", "--port", str(port)])  # a server that is already up
    cfg["history"]["rerank_url"] = f"http://127.0.0.1:{port}"
    assert rs.start(cfg, port=port, popen=lambda *a, **k: 1 / 0, lib=lib) == 0
    out = capsys.readouterr().out
    assert "already answers" in out and "rerank_url =" not in out


def test_server_that_dies_is_reported(setup, capsys):
    cfg, lib, _ = setup

    class Dead(Proc):
        def poll(self):
            return 1
    assert rs.start(cfg, port=free_port(), popen=lambda *a, **k: Dead(), lib=lib) == 1
    assert "did not start" in capsys.readouterr().err


def test_no_ollama_is_a_clear_error(setup, tmp_path, capsys):
    cfg, _, _ = setup
    assert rs.start(cfg, port=free_port(), lib=tmp_path / "nowhere") == 1
    assert "install Ollama" in capsys.readouterr().err


def test_download_is_checked_and_a_bad_one_leaves_nothing(tmp_path, monkeypatch, capsys):
    cfg = {"data_dir": tmp_path}
    good = b"x" * 3000
    monkeypatch.setattr(rs, "SIZE", len(good))
    monkeypatch.setattr(rs, "SHA256", hashlib.sha256(good).hexdigest())
    with pytest.raises(RuntimeError):
        rs.ensure_model(cfg, fetch=lambda *a, **k: io.BytesIO(b"y" * 3000))
    assert not list((tmp_path / "models").iterdir())
    assert rs.ensure_model(cfg, fetch=lambda *a, **k: io.BytesIO(good)).read_bytes() == good
    assert "licence Apache-2.0" in capsys.readouterr().out
    assert rs.ensure_model(cfg, fetch=lambda *a, **k: 1 / 0).exists()  # present: no second download
