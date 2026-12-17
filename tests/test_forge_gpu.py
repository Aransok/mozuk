"""Embedding falls back to CPU when other work fills the GPU."""
import subprocess

import pytest

from mozuk.forge import embed
from mozuk.forge.embed import OllamaEmbedder

GB = 1024 ** 3


class Recorder(OllamaEmbedder):
    def __init__(self, own_vram=0):
        super().__init__("m1")
        self.own_vram, self.bodies = own_vram, []

    def _call(self, path, body=None):
        if path == "/api/ps":
            return {"models": [{"name": "m1:latest", "size_vram": self.own_vram},
                               {"name": "other:latest", "size_vram": 5 * GB}]}
        self.bodies.append(body)
        return {"embeddings": [[1.0, 2.0] for _ in body["input"]]}


@pytest.mark.parametrize("used, own, cpu", [
    (7.0, 0.0, True),    # other work above 80 percent
    (4.0, 0.0, False),   # room left
    (6.4, 0.0, False),   # exactly 80 percent is not above
    (7.0, 1.2, False),   # above only because of our own loaded model: no flapping
    (7.8, 1.0, True),    # above even without our model
])
def test_cpu_when_gpu_full(monkeypatch, used, own, cpu):
    monkeypatch.setattr(embed, "gpu_memory", lambda: (int(used * GB), 8 * GB))
    e = Recorder(int(own * GB))
    e.embed_docs(["a"])
    assert e.bodies[0].get("options") == ({"num_gpu": 0} if cpu else None)


def test_no_gpu_reading_leaves_request_alone(monkeypatch):
    monkeypatch.setattr(embed, "gpu_memory", lambda: None)
    e = Recorder()
    e.embed_docs(["a"])
    assert "options" not in e.bodies[0]


def test_checked_per_batch(monkeypatch):
    readings = iter([(1 * GB, 8 * GB), (7 * GB, 8 * GB)])
    monkeypatch.setattr(embed, "gpu_memory", lambda: next(readings))
    e = Recorder()
    e.embed_docs(["a"] * (embed.BATCH + 1))
    assert [b.get("options") for b in e.bodies] == [None, {"num_gpu": 0}]


def test_gpu_memory_parses_nvidia_smi(real_gpu_memory, monkeypatch):
    done = subprocess.CompletedProcess([], 0, stdout="6660, 8188\n")
    monkeypatch.setattr(embed.subprocess, "run", lambda *a, **k: done)
    assert real_gpu_memory() == (6660 * 1024 ** 2, 8188 * 1024 ** 2)


@pytest.mark.parametrize("boom", [FileNotFoundError(), subprocess.TimeoutExpired("nvidia-smi", 5)])
def test_gpu_memory_without_nvidia_smi(real_gpu_memory, monkeypatch, boom):
    def run(*a, **k):
        raise boom
    monkeypatch.setattr(embed.subprocess, "run", run)
    assert real_gpu_memory() is None
