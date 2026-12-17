# SPDX-License-Identifier: AGPL-3.0-or-later
"""Extension points (Phase M, M1): sync, team store, capture sources and license check.

Core ships a free, local default for each. A separate package can replace one by registering an entry point in the
group "mozuk.extensions" under the point's name (sync, team, capture, license). Core never imports such a package by
name and works the same when none is installed: delete the paid code and everything still runs (the open-core rule
in specs/phase-l-m-launch-monetization.md). A plugin that fails to load is skipped and the free default is used.
"""
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Iterable, Protocol, runtime_checkable

GROUP = "mozuk.extensions"


@runtime_checkable
class SyncBackend(Protocol):
    name: str

    def push(self, cfg) -> dict: ...

    def pull(self, cfg) -> dict: ...


@runtime_checkable
class TeamStore(Protocol):
    name: str

    def available(self, cfg) -> bool: ...

    def decisions(self, cfg, topic, project=None) -> list: ...


@runtime_checkable
class CaptureSource(Protocol):
    name: str

    def sources(self, cfg) -> list[str]: ...


@runtime_checkable
class LicenseCheck(Protocol):
    name: str

    def status(self, cfg) -> dict: ...


class LocalOnlySync:
    """No sync: the archive and index live on this machine only."""
    name = "local"

    def push(self, cfg):
        return {"synced": 0, "note": "local only"}

    def pull(self, cfg):
        return {"synced": 0, "note": "local only"}


class NoTeam:
    """No shared team memory: decisions come from your own history (mozuk_decisions)."""
    name = "none"

    def available(self, cfg):
        return False

    def decisions(self, cfg, topic, project=None):
        return []


class LocalCapture:
    """The free sources: Claude Code sessions, claude.ai exports and commit pointers, as configured."""
    name = "local"

    def sources(self, cfg):
        from mozuk.history import history_config
        return [s for s, on in history_config(cfg)["sources"].items() if on and s != "rules"]


class FreeLicense:
    """The free tier: always valid, never calls a server."""
    name = "free"

    def status(self, cfg):
        return {"tier": "free", "valid": True, "network": False}


@dataclass(frozen=True)
class Point:
    protocol: type
    default: type


POINTS = {"sync": Point(SyncBackend, LocalOnlySync), "team": Point(TeamStore, NoTeam),
          "capture": Point(CaptureSource, LocalCapture), "license": Point(LicenseCheck, FreeLicense)}


def _registered(name, eps=None) -> Iterable:
    eps = entry_points(group=GROUP) if eps is None else eps
    return [ep for ep in eps if ep.name == name]


def load(name, eps=None):
    """The implementation for one extension point: a registered plugin that loads and fits the protocol, else the
    free default."""
    point = POINTS[name]
    for ep in _registered(name, eps):
        try:
            obj = ep.load()
            obj = obj() if isinstance(obj, type) else obj
        except Exception:  # noqa: BLE001 - a broken plugin never breaks core
            continue
        if isinstance(obj, point.protocol):
            return obj
    return point.default()


def active(eps=None):
    """{point: implementation name}, for doctor-style reports."""
    return {name: load(name, eps).name for name in POINTS}
