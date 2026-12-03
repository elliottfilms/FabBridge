"""Drawn icons: one consistent family (1.6px round-capped strokes on a 24-unit grid), no icon-font or image assets.

``icon(name, color)`` returns a crisp QIcon at any size (rendered on demand at device resolution).
"""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap

from . import theme


import math

_C = [math.cos(i * math.pi / 4) for i in range(8)]
_S = [math.sin(i * math.pi / 4) for i in range(8)]
_C6 = [math.cos(i * math.pi / 3) for i in range(6)]
_S6 = [math.sin(i * math.pi / 3) for i in range(6)]


def _p(*pts):
    path = QPainterPath(QPointF(*pts[0]))
    for x, y in pts[1:]:
        path.lineTo(x, y)
    return path


def _poly(pts, closed=True):
    p = _p(*pts)
    if closed:
        p.closeSubpath()
    return p


def _circle(cx, cy, r):
    p = QPainterPath()
    p.addEllipse(QPointF(cx, cy), r, r)
    return p


def _rect(x, y, w, h, r=2):
    p = QPainterPath()
    p.addRoundedRect(QRectF(x, y, w, h), r, r)
    return p


def _arc(cx, cy, r, start, span):
    p = QPainterPath()
    p.arcMoveTo(QRectF(cx - r, cy - r, 2 * r, 2 * r), start)
    p.arcTo(QRectF(cx - r, cy - r, 2 * r, 2 * r), start, span)
    return p


# Each icon: list of (path, filled?) in a 24x24 box.
SHAPES: dict[str, list] = {
    "search": [(_circle(10.5, 10.5, 6), 0), (_p((15, 15), (20, 20)), 0)],
    "grid": [(_rect(4, 4, 6.5, 6.5), 0), (_rect(13.5, 4, 6.5, 6.5), 0), (_rect(4, 13.5, 6.5, 6.5), 0), (_rect(13.5, 13.5, 6.5, 6.5), 0)],
    "compact": [(_rect(3.5 + 6 * i, 3.5 + 6 * j, 4, 4, 1), 0) for i in range(3) for j in range(3)],
    "list": [(_p((4, 7), (20, 7)), 0), (_p((4, 12), (20, 12)), 0), (_p((4, 17), (20, 17)), 0)],
    "refresh": [(_arc(12, 12, 7.5, 30, 280), 0), (_poly([(17.5, 3.5), (18.5, 8.5), (13.5, 8)], False), 0)],
    "user": [(_circle(12, 8.5, 3.6), 0), (_arc(12, 22, 8, 25, 130), 0)],
    "folder": [(_poly([(3.5, 7), (3.5, 18.5), (20.5, 18.5), (20.5, 9), (11, 9), (9, 6.5), (3.5, 6.5)]), 0)],
    "download": [(_p((12, 4), (12, 15)), 0), (_poly([(7.5, 10.5), (12, 15), (16.5, 10.5)], False), 0), (_p((5, 19.5), (19, 19.5)), 0)],
    "heart": [(_poly([(12, 20), (4.6, 12.4), (4.6, 8.4), (8, 5.4), (12, 8.6), (16, 5.4), (19.4, 8.4), (19.4, 12.4)]), 0)],
    "heart_fill": [(_poly([(12, 20), (4.6, 12.4), (4.6, 8.4), (8, 5.4), (12, 8.6), (16, 5.4), (19.4, 8.4), (19.4, 12.4)]), 1)],
    "settings": [(_p((4, 7), (20, 7)), 0), (_p((4, 12), (20, 12)), 0), (_p((4, 17), (20, 17)), 0),
                 (_circle(9, 7, 2.3), 0), (_circle(15, 12, 2.3), 0), (_circle(8, 17, 2.3), 0)],
    "model": [(_poly([(12, 3.5), (20, 8), (20, 16), (12, 20.5), (4, 16), (4, 8)]), 0), (_p((4, 8), (12, 12.5), (20, 8)), 0), (_p((12, 12.5), (12, 20.5)), 0)],
    "surface": [(_rect(4, 4, 16, 16, 2), 0), (_rect(4, 4, 8, 8, 0), 1), (_rect(12, 12, 8, 8, 0), 1)],
    "texture": [(_poly([(12, 4), (20.5, 8.5), (12, 13), (3.5, 8.5)]), 0), (_poly([(3.5, 12), (12, 16.5), (20.5, 12)], False), 0),
                (_poly([(3.5, 15.5), (12, 20), (20.5, 15.5)], False), 0)],
    "hdri": [(_circle(12, 12, 4), 0)] + [(_p((12 + 6.5 * _C[i], 12 + 6.5 * _S[i]), (12 + 9 * _C[i], 12 + 9 * _S[i])), 0) for i in range(8)],
    "plant": [(_arc(12, 20, 9, 55, 70), 0), (_p((12, 21), (12, 10)), 0), (_poly([(12, 13), (7, 9.5), (6.5, 5), (11, 6), (12, 10)], False), 0),
              (_poly([(12, 11), (17, 7.5), (17.5, 4), (13, 5), (12, 8)], False), 0)],
    "decal": [(_poly([(4, 4), (16, 4), (20, 8), (20, 20), (4, 20)]), 0), (_poly([(16, 4), (16, 8), (20, 8)], False), 0)],
    "environment": [(_poly([(3, 19), (9, 8.5), (13, 15), (15.5, 11.5), (21, 19)], False), 0), (_circle(17, 6.5, 1.8), 0)],
    "industrial": [(_circle(12, 12, 3), 0), (_circle(12, 12, 7.2), 0)] + [(_p((12 + 7.2 * _C6[i], 12 + 7.2 * _S6[i]), (12 + 9.8 * _C6[i], 12 + 9.8 * _S6[i])), 0) for i in range(6)],
    "architecture": [(_rect(5, 4, 14, 16.5, 1), 0), (_rect(8, 7.5, 3, 3, 0), 0), (_rect(13, 7.5, 3, 3, 0), 0), (_rect(10, 14.5, 4, 6, 0), 0)],
    "discover": [(_circle(12, 12, 8.5), 0), (_poly([(15.5, 8.5), (13.2, 13.2), (8.5, 15.5), (10.8, 10.8)]), 0)],
    "featured": [(_poly([(12, 3.8), (14.5, 9.2), (20.4, 9.9), (16, 13.9), (17.2, 19.7), (12, 16.8), (6.8, 19.7), (8, 13.9), (3.6, 9.9), (9.5, 9.2)]), 0)],
    "recent": [(_circle(12, 12, 8.5), 0), (_poly([(12, 7), (12, 12), (15.5, 14)], False), 0)],
    "library": [(_rect(4, 4, 4, 16, 1), 0), (_rect(10, 4, 4, 16, 1), 0), (_poly([(16, 6), (19.6, 5), (22, 18), (18.4, 19)]), 0)],
    "downloaded": [(_circle(12, 12, 8.5), 0), (_poly([(8, 12.5), (11, 15.5), (16.5, 9)], False), 0)],
    "progress": [(_arc(12, 12, 8.5, 90, -250), 0)],
    "missing": [(_poly([(12, 4), (21, 19.5), (3, 19.5)]), 0), (_p((12, 10), (12, 14.5)), 0), (_p((12, 17), (12, 17.1)), 0)],
    "updates": [(_poly([(12, 4), (12, 16)], False), 0), (_poly([(7, 9), (12, 4), (17, 9)], False), 0), (_p((5, 20), (19, 20)), 0)],
    "provider": [(_circle(12, 12, 8.5), 0), (_p((3.5, 12), (20.5, 12)), 0), (_arc(12, 12, 8.5, 0, 0), 0),
                 (_poly([(12, 3.5), (8.5, 12), (12, 20.5)], False), 0), (_poly([(12, 3.5), (15.5, 12), (12, 20.5)], False), 0)],
    "collection": [(_rect(4, 7, 16, 12, 2), 0), (_p((7, 4.5), (17, 4.5)), 0)],
    "chevron_down": [(_poly([(6, 9), (12, 15), (18, 9)], False), 0)],
    "chevron_right": [(_poly([(9, 6), (15, 12), (9, 18)], False), 0)],
    "chevron_up": [(_poly([(6, 15), (12, 9), (18, 15)], False), 0)],
    "close": [(_p((6, 6), (18, 18)), 0), (_p((18, 6), (6, 18)), 0)],
    "pause": [(_p((9, 6), (9, 18)), 0), (_p((15, 6), (15, 18)), 0)],
    "play": [(_poly([(8, 5.5), (18, 12), (8, 18.5)]), 0)],
    "retry": [(_arc(12, 12, 7.5, 60, 290), 0), (_poly([(6.5, 3.5), (5.5, 8.5), (10.5, 8)], False), 0)],
    "external": [(_poly([(13, 4.5), (19.5, 4.5), (19.5, 11)], False), 0), (_p((19.5, 4.5), (11, 13)), 0),
                 (_poly([(17, 14), (17, 19.5), (4.5, 19.5), (4.5, 7), (10, 7)], False), 0)],
    "folder_open": [(_poly([(3.5, 18.5), (3.5, 6.5), (9, 6.5), (11, 9), (18, 9), (18, 11.5)], False), 0),
                    (_poly([(3.5, 18.5), (6, 11.5), (21, 11.5), (18.5, 18.5)], False), 0)],
    "plus": [(_p((12, 5), (12, 19)), 0), (_p((5, 12), (19, 12)), 0)],
    "trash": [(_p((5, 7), (19, 7)), 0), (_poly([(9, 7), (9, 4.5), (15, 4.5), (15, 7)], False), 0),
              (_poly([(6.5, 7), (7.5, 19.5), (16.5, 19.5), (17.5, 7)], False), 0)],
    "log": [(_poly([(6, 3.5), (14, 3.5), (18, 7.5), (18, 20.5), (6, 20.5)]), 0), (_p((9, 11), (15, 11)), 0), (_p((9, 14.5), (15, 14.5)), 0)],
    "link": [(_p((10, 14), (14, 10)), 0), (_poly([(11.5, 7), (14, 4.5), (19.5, 10), (17, 12.5)], False), 0),
             (_poly([(12.5, 17), (10, 19.5), (4.5, 14), (7, 11.5)], False), 0)],
    "check": [(_poly([(5, 12.5), (10, 17.5), (19, 7)], False), 0)],
    "cube3d": [(_poly([(12, 3.5), (20, 8), (20, 16), (12, 20.5), (4, 16), (4, 8)]), 0)],
    "bolt": [(_poly([(13.5, 3.5), (6, 13.5), (11.5, 13.5), (10.5, 20.5), (18, 10.5), (12.5, 10.5)]), 0)],
}

ALIASES = {"3d": "model", "materials": "surface", "textures": "texture", "hdris": "hdri", "vegetation": "plant",
           "decals": "decal", "environments": "environment", "all": "provider", "fab": "provider", "polyhaven": "provider",
           "favourites": "heart", "quixel": "featured"}


def _render(name: str, color: str, px: int, dpr: float) -> QPixmap:
    shapes = SHAPES.get(ALIASES.get(name, name)) or SHAPES["cube3d"]
    size = int(px * dpr)
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 24.0, size / 24.0)
    pen = QPen(QColor(color), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    for path, fill in shapes:
        p.setPen(pen)
        p.setBrush(QColor(color) if fill else Qt.NoBrush)
        p.drawPath(path)
    p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(dpr)
    return pm


@lru_cache(maxsize=512)
def icon(name: str, color: str = theme.TEXT2, active: str = theme.TEXT) -> QIcon:
    ic = QIcon()
    for px in (16, 18, 20, 24, 32):
        ic.addPixmap(_render(name, color, px, 2.0), QIcon.Normal, QIcon.Off)
        ic.addPixmap(_render(name, active, px, 2.0), QIcon.Active, QIcon.Off)
        ic.addPixmap(_render(name, active, px, 2.0), QIcon.Normal, QIcon.On)
        ic.addPixmap(_render(name, theme.MUTED, px, 2.0), QIcon.Disabled, QIcon.Off)
    return ic


def pixmap(name: str, color: str = theme.TEXT2, px: int = 16) -> QPixmap:
    return _render(name, color, px, 2.0)
