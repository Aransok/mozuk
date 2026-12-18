"""Mozuk Asset Vault (specs/asset-vault.md V1-V12). No Blender, no network: tiny hand-made GLBs and a fake
gltf-transform runner. Never reads the real Mozuk config."""
import json
import struct
from pathlib import Path

import pytest
from mozuk import assets


def glb(path, tris=12, lo=(0, 0, 0), hi=(1, 2, 3)):
    """A minimal valid GLB header + JSON chunk: one mesh, one primitive, indices count = tris * 3."""
    g = {"asset": {"version": "2.0"}, "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
         "accessors": [{"count": 8, "type": "VEC3", "componentType": 5126, "min": list(lo), "max": list(hi)},
                       {"count": tris * 3, "type": "SCALAR", "componentType": 5123}]}
    js = json.dumps(g).encode()
    js += b" " * (-len(js) % 4)
    data = struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(js)) + struct.pack("<I4s", len(js), b"JSON") + js
    Path(path).write_bytes(data)
    return path


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MOZUK_CONFIG", str(tmp_path / "none.toml"))
    return {"data_dir": tmp_path / "data", "assets": {"enabled": True, "compress": False}}


def _script(tmp_path, name, body="import bpy\n# wooden wheel, 16 spokes\n"):
    p = tmp_path / name
    p.write_text(body)
    return p


def _part(cfg, tmp_path, title, tags, snaps=None, tris=12):
    return assets.add(cfg, _script(tmp_path, title.replace(" ", "_") + ".py", f"import bpy\n# {title}\n"),
                      title, tags, glb=glb(tmp_path / f"{title}.glb", tris), snaps=snaps or {}, out=lambda *_: None)


def test_off_by_default(tmp_path):
    with pytest.raises(assets.Refused):
        assets.add({"data_dir": tmp_path}, _script(tmp_path, "a.py"), "wheel")
    assert not (tmp_path / "assets").exists()


def test_add_reads_glb_facts_and_versions_are_append_only(cfg, tmp_path):
    aid, v = _part(cfg, tmp_path, "wooden wheel", ["wheel", "wood"], {"axle": [0, 0, 0]})
    m = assets.meta(cfg, aid)
    assert v == 1 and m["triangles"] == 12 and m["size"] == [1, 2, 3] and m["snaps"] == {"axle": [0, 0, 0]}
    v1 = (assets.root(cfg) / aid / "v1" / "wooden_wheel.py").read_bytes()
    aid2, v2 = assets.add(cfg, _script(tmp_path, "wooden_wheel.py", "import bpy\n# rustier\n"), from_id=aid,
                          out=lambda *_: None)
    assert (aid2, v2) == (aid, 2) and assets.meta(cfg, aid)["version"] == 2
    out = tmp_path / "old"
    assets.get(cfg, aid, out, v=1)
    assert (out / "wooden_wheel.py").read_bytes() == v1  # V5: byte-identical


def test_script_and_meta_are_scrubbed(cfg, tmp_path):
    key = "sk_" + "live_" + "AssetCanary123456789q"
    said = []
    aid, _ = assets.add(cfg, _script(tmp_path, "s.py", f"API = '{key}'\n"), "shop sign", ["sign"],
                        description=f"uses {key}", out=said.append)
    stored = b"".join(p.read_bytes() for p in (assets.root(cfg) / aid).rglob("*") if p.is_file())
    assert key.encode() not in stored and "scrubbed 1 secret" in said[0]


def test_compression_used_when_it_works_and_original_kept_when_not(cfg, tmp_path, monkeypatch):
    cfg["assets"]["compress"] = True
    monkeypatch.setattr(assets.shutil, "which", lambda name: "/usr/bin/npx")

    def ok(cmd, **kw):
        glb(cmd[5])  # the same mesh in a smaller file
        return type("R", (), {"returncode": 0})()

    src = glb(tmp_path / "big.glb")
    src.write_bytes(src.read_bytes() + b" " * 4096)  # padding the "optimizer" removes
    aid, _ = assets.add(cfg, _script(tmp_path, "b.py"), "barrel", ["barrel"], glb=src, runner=ok, out=lambda *_: None)
    m = assets.meta(cfg, aid)
    assert m["compressed"] and m["glb_bytes"] <= m["glb_bytes_before"]
    said = []
    bad = lambda cmd, **kw: type("R", (), {"returncode": 1})()  # noqa: E731
    aid, _ = assets.add(cfg, _script(tmp_path, "c.py"), "crate", ["crate"], glb=src, runner=bad, out=said.append)
    m = assets.meta(cfg, aid)
    assert not m["compressed"] and m["glb_bytes"] == src.stat().st_size and "not compressed" in said[0]
    said = []
    broken = lambda cmd, **kw: glb(cmd[5], tris=0) and type("R", (), {"returncode": 0})()  # noqa: E731
    aid, _ = assets.add(cfg, _script(tmp_path, "d.py"), "drum", ["drum"], glb=src, runner=broken, out=said.append)
    m = assets.meta(cfg, aid)
    assert not m["compressed"] and m["triangles"] == 12 and "lost triangles" in said[0]  # found in a real run


def _seed(cfg, tmp_path):
    w, _ = _part(cfg, tmp_path, "bus wheel", ["wheel", "tire", "rubber"], {"axle": [0, 0, 0]})
    s, _ = _part(cfg, tmp_path, "bus seat", ["seat", "blue", "fabric"])
    d, _ = _part(cfg, tmp_path, "folding door", ["door", "glass"])
    win, _ = _part(cfg, tmp_path, "window frame", ["window", "frame", "glass"])
    h, _ = _part(cfg, tmp_path, "round headlight", ["light", "headlight"])
    parts = tmp_path / "parts.json"
    parts.write_text(json.dumps([{"id": w, "count": 4, "transform": {"position": [1, 0, 0]}}, {"id": s, "count": 20},
                                 {"id": d}, {"id": win, "count": 8}, {"id": h, "count": 2}]))
    bus, _ = assets.add(cfg, _script(tmp_path, "bus.py", "import bpy\n# city bus for the adicars login page\n"),
                        "city bus", ["bus", "vehicle", "adicars"], role="assembly",
                        parts=json.loads(parts.read_text()), out=lambda *_: None)
    return {"wheel": w, "seat": s, "door": d, "window": win, "light": h, "bus": bus}


def test_find_ranks_parts_for_part_words_and_assemblies_for_wholes(cfg, tmp_path):
    ids = _seed(cfg, tmp_path)
    assert assets.find(cfg, "rubber wheel")[0]["id"] == ids["wheel"]
    assert assets.find(cfg, "bus")[0]["id"] == ids["bus"]
    assert assets.find(cfg, "bus wheel")[0]["id"] == ids["bus"]  # names a whole: the assembly comes first
    assert assets.find(cfg, "glass door")[0]["id"] == ids["door"]
    assert assets.find(cfg, "zzz nothing") == []


def test_find_quality_on_ten_assets(cfg, tmp_path):
    ids = _seed(cfg, tmp_path)
    more = {"crate": ["crate", "wood", "box"], "street lamp": ["lamp", "street"], "shop shelf": ["shelf", "shop"],
            "traffic cone": ["cone", "orange"]}
    for t, tags in more.items():
        ids[t] = _part(cfg, tmp_path, t, tags)[0]
    queries = {"wheel": "wheel", "seat": "blue seat", "door": "door", "window": "window frame", "light": "headlight",
               "bus": "city bus", "crate": "wooden box", "street lamp": "street lamp", "shop shelf": "shelf",
               "traffic cone": "orange cone"}
    top3 = sum(ids[k] in [m["id"] for m in assets.find(cfg, q)[:3]] for k, q in queries.items())
    assert top3 >= 9  # V3


def test_assembly_needs_parts_in_the_vault(cfg, tmp_path):
    with pytest.raises(assets.Refused):
        assets.add(cfg, _script(tmp_path, "x.py"), "van", ["van"], role="assembly", parts=[{"id": "nope"}])
    with pytest.raises(assets.Refused):
        assets.add(cfg, _script(tmp_path, "y.py"), "van", ["van"], role="assembly")


def test_uses_and_rebuild_with_the_newest_part(cfg, tmp_path):
    ids = _seed(cfg, tmp_path)
    assert assets.uses(cfg, ids["wheel"]) == [(ids["bus"], 1, 1)]
    said = []
    assert assets.rebuild(cfg, ids["bus"], out=said.append) is None and "already" in said[0]
    assets.add(cfg, _script(tmp_path, "w2.py", "import bpy\n# wheel, better tread\n"), from_id=ids["wheel"],
               out=lambda *_: None)
    said = []
    v = assets.rebuild(cfg, ids["bus"], out=said.append)
    m = assets.meta(cfg, ids["bus"])
    assert v == 2 and [p for p in m["parts"] if p["id"] == ids["wheel"]][0]["version"] == 2
    assert [p for p in m["parts"] if p["id"] == ids["wheel"]][0]["count"] == 4
    assert "blender -b -P" in said[-1] and m["glb"] is None  # nothing is executed; the GLB waits for the build
    assert assets.meta(cfg, ids["bus"], 1)["parts"][0]["version"] == 1  # the old version is untouched
    with pytest.raises(assets.Refused):
        assets.rebuild(cfg, ids["wheel"])


def test_mcp_answer_is_small_and_framed(cfg, tmp_path, monkeypatch):
    _seed(cfg, tmp_path)
    from mozuk import mcp_server
    monkeypatch.setattr(mcp_server, "load_config", lambda: cfg)
    out = mcp_server.mozuk_assets("bus")
    assert "city bus" in out and "<mozuk-past-data>" in out and len(out.encode()) < 4096
    monkeypatch.setattr(mcp_server, "load_config", lambda: {"data_dir": cfg["data_dir"]})
    assert "off" in mcp_server.mozuk_assets("bus")


def test_backup_includes_vault_without_glbs(tmp_path):
    src = (Path(assets.__file__).parent / "backup.py").read_text()
    assert 'paths.append("assets")' in src and '"--exclude", "*.glb"' in src


def test_mcp_tool_only_listed_when_the_vault_is_on(tmp_path, monkeypatch):
    import asyncio
    from mozuk import mcp_server
    names = lambda: [t.name for t in asyncio.run(mcp_server.server.list_tools())]  # noqa: E731
    assert "mozuk_assets" not in names()
    assert mcp_server._register_optional_tools({"data_dir": tmp_path, "assets": {"enabled": True}})
    assert "mozuk_assets" in names()


def test_compression_never_simplifies(cfg, tmp_path, monkeypatch):
    """gltf-transform simplifies by default; on Doan's real model that lost triangles (16 Dec)."""
    seen = []
    monkeypatch.setattr(assets.shutil, "which", lambda name: "/usr/bin/npx")
    assets.compress(tmp_path / "a.glb", tmp_path / "b.glb", runner=lambda cmd, **kw: seen.append(cmd) or
                    type("R", (), {"returncode": 1})())
    cmd = seen[0]
    assert cmd[cmd.index("--simplify") + 1] == "false"


def test_size_comes_from_the_original_not_the_quantized_copy(cfg, tmp_path, monkeypatch):
    """Doan's real GLB (16 Dec) read 60414x65534x53134 after meshopt quantized the positions."""
    cfg["assets"]["compress"] = True
    monkeypatch.setattr(assets.shutil, "which", lambda name: "/usr/bin/npx")
    src = glb(tmp_path / "orig.glb", lo=(0, 0, 0), hi=(1.5, 1.63, 1.32))
    src.write_bytes(src.read_bytes() + b" " * 4096)

    def quantized(cmd, **kw):
        glb(cmd[cmd.index("optimize") + 2], lo=(0, 0, 0), hi=(60414, 65534, 53134))
        return type("R", (), {"returncode": 0})()
    aid, _ = assets.add(cfg, _script(tmp_path, "q.py"), "figure", ["figure"], glb=src, runner=quantized,
                        out=lambda *_: None)
    m = assets.meta(cfg, aid)
    assert m["compressed"] and m["size"] == [1.5, 1.63, 1.32]
