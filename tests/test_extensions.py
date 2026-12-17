"""M1: extension points with free local defaults. Core must work with no paid package installed (open-core rule)."""
import importlib.util

from mozuk import extensions


class _EP:
    def __init__(self, name, obj=None, error=None):
        self.name, self._obj, self._error = name, obj, error

    def load(self):
        if self._error:
            raise self._error
        return self._obj


def test_no_paid_package_is_installed_and_every_point_is_free():
    assert importlib.util.find_spec("mozuk_pro") is None  # the suite runs without the paid package
    assert extensions.active(eps=[]) == {"sync": "local", "team": "none", "capture": "local", "license": "free"}


def test_free_defaults_behave():
    cfg = {"history": {"sources": {"commit": False}}}
    assert extensions.load("sync", eps=[]).push(cfg)["synced"] == 0
    team = extensions.load("team", eps=[])
    assert team.available(cfg) is False and team.decisions(cfg, "router") == []
    assert extensions.load("capture", eps=[]).sources(cfg) == ["code", "claude-ai"]
    assert extensions.load("license", eps=[]).status(cfg) == {"tier": "free", "valid": True, "network": False}


def test_a_plugin_replaces_a_default_and_a_broken_one_falls_back():
    class Paid:
        name = "pro"

        def status(self, cfg):
            return {"tier": "pro", "valid": True, "network": True}
    assert extensions.load("license", eps=[_EP("license", Paid)]).name == "pro"
    assert extensions.load("license", eps=[_EP("license", error=ImportError("gone"))]).name == "free"
    assert extensions.load("license", eps=[_EP("license", object())]).name == "free"  # wrong shape is ignored
    assert extensions.load("sync", eps=[_EP("license", Paid)]).name == "local"  # another point's plugin


def test_core_never_imports_a_paid_package_by_name():
    from pathlib import Path
    src = Path(extensions.__file__).resolve().parent
    bad = [str(p) for p in src.rglob("*.py") if "mozuk_pro" in p.read_text("utf-8", errors="replace")]
    assert bad == []
