"""Demo data for interface development (``--demo``). Writes real files into a throwaway library;
these are clearly synthetic and never touch the user's real library."""
from __future__ import annotations

import random
from pathlib import Path

from PySide6.QtGui import QColor, QImage, QPainter

from .context import AppContext


def _tex(path: Path, color: QColor, size: int = 256) -> None:
    img = QImage(size, size, QImage.Format_RGB32)
    img.fill(color)
    p = QPainter(img)
    rnd = random.Random(color.rgb())
    for _ in range(60):
        p.setPen(QColor(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256), 90))
        p.drawEllipse(rnd.randrange(size), rnd.randrange(size), rnd.randrange(10, 80), rnd.randrange(10, 80))
    p.end()
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path))


DEMO = [
    ("Mossy Rock Cliff", "model", "#5b6b4a", ["fbx", "usd"], True),
    ("Forest Floor", "surface", "#4a3a2a", [], True),
    ("Cobblestone Road", "surface", "#7a7468", [], True),
    ("Birch Tree", "model", "#cfcab8", ["fbx"], True),
    ("Rusted Barrel", "model", "#8a4b2a", ["fbx"], False),
    ("Concrete Wall Decal", "decal", "#8c8c8c", [], True),
]


def populate(ctx: AppContext, workdir: Path) -> None:
    for name, kind, color, meshes, textured in DEMO:
        d = workdir / name.replace(" ", "_")
        base = name.replace(" ", "")
        if textured:
            _tex(d / f"{base}_BaseColor_2k.png", QColor(color))
            _tex(d / f"{base}_Roughness_2k.png", QColor("#888888"))
            _tex(d / f"{base}_Normal_2k.png", QColor("#8080ff"))
        for fmt in meshes:
            (d / f"{base}_LOD0.{fmt}").parent.mkdir(parents=True, exist_ok=True)
            (d / f"{base}_LOD0.{fmt}").write_bytes(b"demo-mesh-" + name.encode())
        if meshes:
            (d / f"{base}_LOD1.{meshes[0]}").write_bytes(b"demo-lod1-" + name.encode())
        ctx.library.add_from_directory(d, name, "browser", publisher="Demo Publisher (synthetic)",
                                       license="Demo data")
    a = ctx.db.search_assets("Rock")[0]
    ctx.db.add_tags(a["id"], ["rock", "nature"])
    ctx.db.add_to_collection("Forest scene", a["id"])
