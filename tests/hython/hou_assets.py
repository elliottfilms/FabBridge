"""Helpers shared by the hython tests: build real asset folders (meshes via Houdini, textures as PNGs)."""
import hashlib
import struct
import zlib
from pathlib import Path

import hou


def write_png(path, rgb, w=8, h=8):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(t, data):
        return struct.pack(">I", len(data)) + t + data + struct.pack(">I", zlib.crc32(t + data) & 0xffffffff)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def write_obj(path, size=2.0):
    g = hou.node("/obj").createNode("geo", "mk_obj")
    b = g.createNode("box")
    for a in ("sizex", "sizey", "sizez"):
        b.parm(a).set(size)
    r = g.createNode("rop_geometry")
    r.setInput(0, b)
    r.parm("sopoutput").set(Path(path).as_posix())
    r.parm("execute").pressButton()
    g.destroy()


ROLE_RGB = {"base_color": (200, 120, 60), "roughness": (128,) * 3, "metallic": (255,) * 3,
            "normal": (128, 128, 255), "displacement": (160,) * 3, "opacity": (255,) * 3,
            "emissive": (30, 60, 90), "packed": (255, 128, 64), "gloss": (100,) * 3}


def make_asset(tmp: Path, name: str, lods=(0,), textures=(), fmt="obj"):
    """textures: iterable of (filename, role[, resolution]). Returns the payload-style asset dict."""
    src = tmp / name / "source"
    src.mkdir(parents=True)
    meshes = []
    for lod in lods:
        p = src / f"Mesh_LOD{lod}.{fmt}"
        write_obj(p, size=2.0 / (lod + 1))
        meshes.append({"file": str(p), "format": fmt, "lod": lod})
    tex = []
    for item in textures:
        fname, role = item[0], item[1]
        res = item[2] if len(item) > 2 else None
        write_png(src / fname, ROLE_RGB[role])
        tex.append({"file": str(src / fname), "role": role, "colorspace": "x", "resolution": res})
    return {"name": name, "converted_dir": str(tmp / name / "converted"), "meshes": meshes, "textures": tex}


def tree_hashes(root: Path):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}
