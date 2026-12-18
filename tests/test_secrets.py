"""0.3 secret pointers (specs/secret-pointers.md R1-R13). A fake keyring whose get_password fails the test: Mozuk
never reads a secret value back. Canary values are built at runtime so no scanner sees a key in this file."""
import base64
import datetime
import json
import re
import urllib.parse
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend

from mozuk import doctor, frame, report, secrets, uninstall
from mozuk.archive import archive_tree
from mozuk.scrub import marker, scrub_text
from mozuk.secrets import review

CANARY = "sk_" + "live_" + "Zq8CanaryValue4471xYw"
OTHER = "sk_" + "live_" + "Pp2OtherValue9902kLm"
PKG = Path(__file__).parents[1] / "src" / "mozuk" / "secrets"


class NoReadKeyring(KeyringBackend):
    priority = 1

    def __init__(self, fail=False):
        super().__init__()
        self.store, self.fail, self.sets, self.deletes = {}, fail, 0, 0

    def get_password(self, service, username):
        raise AssertionError("Mozuk read a secret value back (R13)")

    def set_password(self, service, username, password):
        if self.fail:
            raise RuntimeError("locked")
        self.sets += 1
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        self.deletes += 1
        self.store.pop((service, username), None)


@pytest.fixture
def kr():
    old = keyring.get_keyring()
    mem = NoReadKeyring()
    keyring.set_keyring(mem)
    yield mem
    keyring.set_keyring(old)


@pytest.fixture
def env(tmp_path, monkeypatch, kr):
    conf = tmp_path / "on.toml"
    conf.write_text("[secrets]\nenabled = true\n")
    monkeypatch.setenv("MOZUK_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOZUK_CONFIG", str(conf))
    secrets._cache["key"] = None
    return tmp_path


def _cfg(env, on=True):
    return {"data_dir": env / "data", "claude_home": env / "claude", "secrets": {"enabled": on}}


def _session(env, *texts, project="-w-shop", sid="s1"):
    d = env / "projects" / project
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"{sid}.jsonl", "a", encoding="utf-8") as f:
        for t in texts:
            f.write(json.dumps({"type": "user", "timestamp": "2026-12-15T10:00:00Z",
                                "message": {"role": "user", "content": t}}) + "\n")
    return env / "projects"


def _id(value):
    return marker("stripe", value)[-9:-1]


# ---------------------------------------------------------------- R1 off by default

def test_off_touches_no_keyring_and_writes_nothing(env, kr, monkeypatch):
    monkeypatch.setenv("MOZUK_CONFIG", str(env / "none.toml"))
    archive_tree(_session(env, f"STRIPE_KEY={CANARY}"), env / "data", cfg=_cfg(env, on=False))
    assert kr.sets == 0 and kr.deletes == 0
    assert not secrets.folder(env / "data").exists()
    assert secrets.apply_labels(f"x {marker('stripe', CANARY)}", _cfg(env, on=False)).endswith("]")


# ---------------------------------------------------------------- R2, R3 capture

def test_capture_parks_each_value_once_and_queue_holds_no_value(env, kr):
    root = _session(env, f"STRIPE_KEY={CANARY}", f"again {CANARY}", f'"backup_key": "{OTHER}"')
    rep = archive_tree(root, env / "data", cfg=_cfg(env))
    assert rep.secrets_queued == 2 and kr.sets == 2
    assert kr.store[(secrets.entry_name(_id(CANARY)), "mozuk")] == CANARY
    q = secrets.queue(env / "data")
    assert q[_id(CANARY)]["name"] == "STRIPE_KEY" and q[_id(OTHER)]["name"] == "backup_key"
    assert q[_id(CANARY)]["project"] == "-w-shop" and q[_id(CANARY)]["rule"] == "stripe"
    raw = b"".join(p.read_bytes() for p in secrets.folder(env / "data").iterdir())
    assert CANARY.encode() not in raw and OTHER.encode() not in raw
    archive_tree(_session(env, f"third time {CANARY}"), env / "data", cfg=_cfg(env))  # seen before: no second keyring write
    assert kr.sets == 2


def test_collision_kept_apart_and_flagged():
    c = secrets.Collector()
    c("stripe", "abcd1234", CANARY, "", 0)
    c("stripe", "abcd1234", OTHER, "", 0)
    c("stripe", "abcd1234", OTHER, "", 0)
    assert set(c.found) == {"abcd1234", "abcd1234-2"} and c.collisions == 1


def test_no_marker_key_means_no_capture():
    c = secrets.Collector()
    c("stripe", secrets.NO_KEY, CANARY, "", 0)
    assert c.found == {}


def test_locked_keyring_still_scrubs_and_never_fails(env, kr, capsys):
    kr.fail = True
    rep = archive_tree(_session(env, f"STRIPE_KEY={CANARY}"), env / "data", cfg=_cfg(env))
    assert rep.secrets_queued == 0 and rep.scrub_counts.get("stripe") == 1
    assert "keyring unavailable" in capsys.readouterr().err
    assert secrets.queue(env / "data") == {}


def test_scrub_output_unchanged_by_capture():
    text = f"STRIPE_KEY={CANARY} and {OTHER}"
    plain = scrub_text(text)
    c = secrets.Collector()
    from mozuk.scrub import capture
    with capture(c):
        assert scrub_text(text) == plain
    assert len(c.found) == 2


# ---------------------------------------------------------------- R4 expiry

def test_expiry_day_13_keeps_day_15_removes(env, kr):
    archive_tree(_session(env, f"STRIPE_KEY={CANARY}"), env / "data", cfg=_cfg(env))
    t0 = datetime.datetime.fromisoformat(secrets.queue(env / "data")[_id(CANARY)]["first_seen"])
    assert secrets.sweep(env / "data", now=t0 + datetime.timedelta(days=13)) == 0
    assert secrets.sweep(env / "data", now=t0 + datetime.timedelta(days=15)) == 1
    assert secrets.queue(env / "data") == {} and (secrets.entry_name(_id(CANARY)), "mozuk") not in kr.store


# ---------------------------------------------------------------- R5, R6, R9 review

def _review(env, answers, tty=True):
    it = iter(answers)
    out = []
    rc = review.review(_cfg(env), ask=lambda _p: next(it), out=out.append, tty=tty)
    return rc, "\n".join(out)


def test_review_needs_a_terminal(env):
    assert _review(env, [], tty=False)[0] == 2


def test_review_keep_ignore_delete(env, kr):
    archive_tree(_session(env, f"STRIPE_KEY={CANARY}", f"BACKUP={OTHER}"), env / "data", cfg=_cfg(env))
    order = sorted(secrets.queue(env / "data"), key=lambda k: secrets.queue(env / "data")[k]["first_seen"])
    sets_before = kr.sets
    rc, out = _review(env, ["k", "SHOP_STRIPE", "d"])
    assert rc == 0 and CANARY not in out and OTHER not in out
    lab = secrets.labels(env / "data")
    kept, deleted = (order[0], order[1]) if order[0] in lab else (order[1], order[0])
    assert lab[kept]["name"] == "SHOP_STRIPE" and lab[kept]["entry"] == secrets.entry_name(kept)
    assert (secrets.entry_name(kept), "mozuk") in kr.store  # keep never touches the entry (R6)
    assert (secrets.entry_name(deleted), "mozuk") not in kr.store and deleted in secrets.never(env / "data")
    assert kr.sets == sets_before
    archive_tree(_session(env, f"once more {CANARY} {OTHER}"), env / "data", cfg=_cfg(env))  # deleted: never asked again
    assert secrets.queue(env / "data") == {}


def test_review_ignore_drops_parked_copy(env, kr):
    archive_tree(_session(env, f"STRIPE_KEY={CANARY}"), env / "data", cfg=_cfg(env))
    _review(env, ["i"])
    assert secrets.queue(env / "data") == {} and secrets.labels(env / "data") == {}
    assert (secrets.entry_name(_id(CANARY)), "mozuk") not in kr.store


def test_name_that_looks_like_a_secret_is_refused(env):
    archive_tree(_session(env, f"STRIPE_KEY={CANARY}"), env / "data", cfg=_cfg(env))
    rc, out = _review(env, ["k", OTHER, "k", "bad name!", "k", "GOOD"])
    assert out.count("not kept") == 2
    assert [v["name"] for v in secrets.labels(env / "data").values()] == ["GOOD"]
    assert secrets.check_name(OTHER) and secrets.check_name("ok_NAME-1") is None


def test_collided_id_cannot_be_kept(env):
    d = env / "data"
    secrets._save(d, "queue.json", {"abcd1234": {"rule": "stripe", "project": "p", "name": "K", "collision": True,
                                                 "first_seen": "2026-12-15T10:00:00+00:00",
                                                 "expires": "2026-12-29T10:00:00+00:00"}})
    with pytest.raises(ValueError):
        secrets.keep(d, "abcd1234", "K")


# ---------------------------------------------------------------- R7, R8 output and leaks

def test_kept_marker_becomes_label_on_every_output_path(env, kr):
    archive_tree(_session(env, f"STRIPE_KEY={CANARY}", f"BACKUP={OTHER}"), env / "data", cfg=_cfg(env))
    secrets.keep(env / "data", _id(CANARY), "SHOP_STRIPE")
    text = f"kept {marker('stripe', CANARY)} pending {marker('stripe', OTHER)}"
    framed = frame.past_data(text)
    assert f"[secret: -w-shop/SHOP_STRIPE in OS keyring, entry {secrets.entry_name(_id(CANARY))}]" in framed
    assert marker("stripe", OTHER) in framed and marker("stripe", CANARY) not in framed
    from mozuk import errfix
    assert "SHOP_STRIPE" in secrets.apply_labels(text, _cfg(env))  # the F3 hook path uses the same function
    assert "apply_labels" in Path(errfix.__file__).read_text() and \
        "apply_labels" in (Path(frame.__file__).parent / "mcp_server.py").read_text()


def test_canary_never_reaches_any_output(env, kr, capsys):
    root = _session(env, f"STRIPE_KEY={CANARY}", f"BACKUP={OTHER}")
    archive_tree(root, env / "data", cfg=_cfg(env))
    secrets.keep(env / "data", _id(CANARY), "SHOP_STRIPE")
    outs = [frame.past_data(f"STRIPE_KEY={CANARY}"), secrets.apply_labels(f"x {CANARY}", _cfg(env))]
    review.list_(_cfg(env), out=outs.append)
    report.run(_cfg(env))
    outs.append(doctor._check_secrets(_cfg(env), 0).detail)
    outs.append(capsys.readouterr().out)
    blob = "\n".join(outs[:1] + outs[2:])  # outs[1] is apply_labels on raw text, which never scrubs by itself
    for form in (CANARY, base64.b64encode(CANARY.encode()).decode(), urllib.parse.quote(CANARY)):
        assert form not in blob
    archived = b"".join(p.read_bytes() for p in (env / "data").rglob("*") if p.is_file() and p.suffix != ".zst")
    assert CANARY.encode() not in archived


# ---------------------------------------------------------------- R10, R11, R12, R13

def test_purge_lists_kept_and_removes_pending(env, kr, capsys):
    archive_tree(_session(env, f"STRIPE_KEY={CANARY}", f"BACKUP={OTHER}"), env / "data", cfg=_cfg(env))
    secrets.keep(env / "data", _id(CANARY), "SHOP_STRIPE")
    ok, line = uninstall._purge(env / "data", lambda _p: uninstall.CONFIRM)
    out = capsys.readouterr().out
    assert ok and "removed 1 pending" in out and "SHOP_STRIPE" in out and "kept, not deleted" in out
    assert (secrets.entry_name(_id(OTHER)), "mozuk") not in kr.store and (secrets.entry_name(_id(CANARY)), "mozuk") in kr.store


def test_doctor_warns_after_10_days(env, kr):
    d = env / "data"
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=11))
    secrets._save(d, "queue.json", {"abcd1234": {"rule": "stripe", "project": "p", "name": "K", "collision": False,
                                                 "first_seen": old.isoformat(), "expires": (old + datetime.timedelta(
                                                     days=14)).isoformat()}})
    c = doctor._check_secrets(_cfg(env), 0)
    assert c.ok is False and c.warn and "11 days" in c.detail
    assert doctor._check_secrets in doctor.CHECKS
    assert doctor._check_secrets(_cfg(env, on=False), 0).ok is None


def test_no_command_returns_a_value():
    from mozuk import cli
    parser_src = Path(cli.__file__).read_text()
    assert re.search(r'secrets_cmd", choices=\["review", "list"\]', parser_src)
    assert "secrets get" not in parser_src


def test_package_never_reads_a_store():
    src = "\n".join(p.read_text() for p in PKG.rglob("*.py"))
    assert "get_password" not in src.replace('"get_password"', "")
    assert not re.search(r"\bbw\b.*\bget\b", src)


def test_doctor_says_when_no_marker_key_blocks_capture(env, monkeypatch):
    from mozuk import markers
    monkeypatch.setattr(markers, "current_key", lambda: None)
    c = doctor._check_secrets(_cfg(env), 0)
    assert c.ok is False and c.warn and "no marker key" in c.detail
