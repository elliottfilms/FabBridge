"""The asset card model, async thumbnail loading and the delegate that draws grid / compact / list views."""
from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (QAbstractListModel, QModelIndex, QObject, QPoint, QRect, QRectF, QRunnable, QSize, Qt,
                            QThreadPool, Signal)
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QImageReader, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QStyle, QStyledItemDelegate

from . import icons, states, theme

log = logging.getLogger(__name__)

CardRole = Qt.UserRole
TYPE_LABEL = {"model": "3D Model", "surface": "Material", "hdri": "HDRI", "decal": "Decal", "plant": "Vegetation",
              "environment": "Environment", "other": "Asset"}
PROVIDER_NAME = {"polyhaven": "Poly Haven", "fab": "Fab", "local": "Local"}
STATUS_TEXT = states.LABEL


@dataclass
class Card:
    """One tile in the browser: a catalogue asset from a provider, a local library asset, or both (downloaded)."""
    key: str                                   # unique: "polyhaven:rock_01" or "local:42"
    title: str
    provider: str = "local"
    asset_type: str = "other"
    category: str = ""
    status: str = "available"                  # available | downloaded | downloading | missing | imported
    favourite: bool = False
    preview: str | None = None                 # local file path or provider image URL
    local_id: int | None = None                # library asset id when it exists locally
    provider_asset: object | None = None       # ProviderAsset when it came from a catalogue
    size_bytes: int = 0
    progress: float | None = None              # 0..1 while a download is running
    extra: dict = field(default_factory=dict)

    @property
    def provider_name(self) -> str:
        return PROVIDER_NAME.get(self.provider, self.provider.title())

    @property
    def type_label(self) -> str:
        return TYPE_LABEL.get(self.asset_type, "Asset")


# --------------------------------------------------------------------------------- thumbnails
class _Done(QObject):
    done = Signal(str, QImage)
    failed = Signal(str)


class _Job(QRunnable):
    def __init__(self, key: str, ref: str, fetcher: Callable[[str], bytes] | None, cache: Path | None, edge: int, sig: _Done):
        super().__init__()
        self.key, self.ref, self.fetcher, self.cache, self.edge, self.sig = key, ref, fetcher, cache, edge, sig
        self.setAutoDelete(True)

    def run(self):
        try:
            if self.ref.startswith(("http://", "https://")):
                data = None
                f = None
                if self.cache:
                    f = self.cache / (hashlib.sha1(self.ref.encode()).hexdigest() + ".img")
                    if f.is_file():
                        data = f.read_bytes()
                if data is None:
                    if not self.fetcher:
                        raise ValueError("no fetcher for remote image")
                    data = self.fetcher(self.ref)
                    if f is not None and data:
                        try:
                            f.write_bytes(data)
                        except OSError:
                            pass
                img = QImage.fromData(data)
            else:
                r = QImageReader(self.ref)
                r.setAutoTransform(True)
                sz = r.size()
                if sz.isValid():
                    sz.scale(self.edge, self.edge, Qt.KeepAspectRatio)
                    r.setScaledSize(sz)
                img = r.read()
            if img.isNull():
                raise ValueError("unreadable image")
            if max(img.width(), img.height()) > self.edge:
                img = img.scaled(self.edge, self.edge, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.sig.done.emit(self.key, img)
        except Exception as exc:                       # a bad thumbnail must never break the browser
            log.debug("thumbnail %s failed: %s", self.ref, exc)
            self.sig.failed.emit(self.key)


class ThumbnailLoader(QObject):
    """Loads previews off the GUI thread, caches remote ones on disk and keeps a bounded in-memory pixmap cache."""
    ready = Signal(str)

    def __init__(self, cache_dir: str | Path | None = None, threads: int = 8, memory_items: int = 500, parent=None):
        super().__init__(parent)
        self.cache = Path(cache_dir) if cache_dir else None
        if self.cache:
            self.cache.mkdir(parents=True, exist_ok=True)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(threads)
        self._mem: OrderedDict[str, QPixmap] = OrderedDict()
        self._limit = memory_items
        self._inflight: set[str] = set()
        self._failed: set[str] = set()
        self._sig = _Done()
        self._sig.done.connect(self._on_done)
        self._sig.failed.connect(self._on_failed)

    def pixmap(self, key: str) -> QPixmap | None:
        pm = self._mem.get(key)
        if pm is not None:
            self._mem.move_to_end(key)
        return pm

    def request(self, key: str, ref: str | None, fetcher: Callable[[str], bytes] | None = None, edge: int = 400) -> None:
        if not ref or key in self._mem or key in self._inflight or key in self._failed:
            return
        self._inflight.add(key)
        self.pool.start(_Job(key, ref, fetcher, self.cache, edge, self._sig))

    def forget(self, key: str) -> None:
        self._mem.pop(key, None)
        self._failed.discard(key)

    def clear(self) -> None:
        self._mem.clear()
        self._failed.clear()

    def wait(self, ms: int = 5000) -> bool:
        return self.pool.waitForDone(ms)

    def _on_done(self, key: str, img: QImage) -> None:
        self._inflight.discard(key)
        self._mem[key] = QPixmap.fromImage(img)
        while len(self._mem) > self._limit:
            self._mem.popitem(last=False)
        self.ready.emit(key)

    def _on_failed(self, key: str) -> None:
        self._inflight.discard(key)
        self._failed.add(key)


# ----------------------------------------------------------------------------------- model
class BrowserModel(QAbstractListModel):
    def __init__(self, loader: ThumbnailLoader, fetcher_for: Callable[[Card], Callable | None] | None = None, parent=None):
        super().__init__(parent)
        self.cards: list[Card] = []
        self.loader = loader
        self.fetcher_for = fetcher_for or (lambda c: None)
        self._row_of: dict[str, int] = {}
        self.all_cards: list[Card] = []                # everything received; ``cards`` is what passes the filter
        self.predicate: Callable[[Card], bool] | None = None
        loader.ready.connect(self._thumb_ready)

    # -- content ----------------------------------------------------------------------
    def set_cards(self, cards: list[Card]) -> None:
        self.beginResetModel()
        self.all_cards = list(cards)
        self.cards = self._passing(self.all_cards)
        self._row_of = {c.key: i for i, c in enumerate(self.cards)}
        self.endResetModel()

    def _passing(self, cards: list[Card]) -> list[Card]:
        p = self.predicate
        return [c for c in cards if p is None or p(c)]

    def set_predicate(self, pred) -> None:
        """Filter what is shown without losing what was loaded (None = show everything)."""
        self.predicate = pred
        self.beginResetModel()
        self.cards = self._passing(self.all_cards)
        self._row_of = {c.key: i for i, c in enumerate(self.cards)}
        self.endResetModel()

    def append_cards(self, cards: list[Card]) -> int:
        have = {c.key for c in self.all_cards}
        self.all_cards += [c for c in cards if c.key not in have]
        cards = self._passing(cards)
        new = [c for c in cards if c.key not in self._row_of]
        if new:
            self.beginInsertRows(QModelIndex(), len(self.cards), len(self.cards) + len(new) - 1)
            for c in new:
                self._row_of[c.key] = len(self.cards)
                self.cards.append(c)
            self.endInsertRows()
        return len(new)

    def row_of(self, key: str) -> int | None:
        return self._row_of.get(key)

    def card_at(self, row: int) -> Card | None:
        return self.cards[row] if 0 <= row < len(self.cards) else None

    def update_card(self, key: str, **changes) -> None:
        row = self._row_of.get(key)
        if row is None:
            return
        for k, v in changes.items():
            setattr(self.cards[row], k, v)
        ix = self.index(row)
        self.dataChanged.emit(ix, ix)

    # -- Qt -----------------------------------------------------------------------------
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.cards)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        c = self.cards[index.row()]
        if role == Qt.DisplayRole:
            return c.title
        if role == CardRole:
            return c
        if role == Qt.DecorationRole:
            pm = self.loader.pixmap(c.key)
            if pm is None and c.preview:
                self.loader.request(c.key, c.preview, self.fetcher_for(c))
            return pm
        if role == Qt.ToolTipRole:
            return f"{c.title}\n{c.provider_name} · {c.type_label}" + (f" · {c.category}" if c.category else "")
        return None

    def _thumb_ready(self, key: str) -> None:
        row = self._row_of.get(key)
        if row is not None:
            ix = self.index(row)
            self.dataChanged.emit(ix, ix, [Qt.DecorationRole])


# ----------------------------------------------------------------------------------- delegate
GRID, COMPACT, LIST = "grid", "compact", "list"
GAP = 5
THUMB_ASPECT = 0.75                  # tile height / width: 4:3, so a library page is a grid of assets, not a wall of giant squares


class CardDelegate(QStyledItemDelegate):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode = GRID
        self.f_title = QFont(theme.FONT.split(",")[0].strip('"'), 10)
        self.f_title.setWeight(QFont.DemiBold)
        self.f_sub = QFont(self.f_title)
        self.f_sub.setWeight(QFont.Normal)
        self.f_sub.setPointSizeF(8.6)

    @staticmethod
    def cell_height(mode: str, width: int) -> int:
        if mode == LIST:
            return 64
        if mode == COMPACT:
            return CardDelegate.thumb_height(width) + 2 * GAP + 26
        return CardDelegate.thumb_height(width) + 2 * GAP + 44

    @staticmethod
    def thumb_height(cell_width: int) -> int:
        return int((cell_width - 2 * GAP) * THUMB_ASPECT)

    def sizeHint(self, option, index):
        w = option.rect.width() if option.rect.width() > 40 else 240
        return QSize(w, self.cell_height(self.mode, w))

    # ---- helpers
    @staticmethod
    def _cover(p: QPainter, pm: QPixmap, rect: QRect, radius: float):
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect), radius, radius)
        p.save()
        p.setClipPath(path)
        s = pm.size()
        ratio = (s.width() / s.height()) / (rect.width() / rect.height())
        if ratio < 0.6 or ratio > 1.7:                  # a very different shape: show the whole picture on a quiet backdrop, don't crop it
            p.fillRect(rect, QColor(theme.BG2))
            scale = min(rect.width() / s.width(), rect.height() / s.height())
        else:
            scale = max(rect.width() / s.width(), rect.height() / s.height())
        w, h = s.width() * scale, s.height() * scale
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawPixmap(QRectF(rect.left() + (rect.width() - w) / 2, rect.top() + (rect.height() - h) / 2, w, h), pm, QRectF(pm.rect()))
        p.restore()

    @staticmethod
    def _placeholder(p: QPainter, rect: QRect, card: Card, radius: float):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.BG2))
        p.drawRoundedRect(QRectF(rect), radius, radius)
        size = min(40, max(18, rect.height() // 3))
        pm = icons.pixmap(card.asset_type if card.asset_type in icons.SHAPES else "model", theme.MUTED, size)
        p.drawPixmap(rect.center().x() - size // 2, rect.center().y() - size // 2, size, size, pm)

    def _status_badge(self, p: QPainter, rect: QRect, card: Card):
        icon = states.BADGE.get(card.status)
        if icon:
            r = QRect(rect.left() + 8, rect.top() + 8, 20, 20)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawEllipse(r)
            p.drawPixmap(r.adjusted(3, 3, -3, -3), icons.pixmap(icon, states.COLOR.get(card.status, theme.MUTED), 14))
        if card.status == "downloading" and card.progress is not None:      # thin progress bar along the bottom edge
            bar = QRect(rect.left() + 8, rect.bottom() - 9, rect.width() - 16, 4)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(bar, 2, 2)
            p.setBrush(QColor(theme.ACCENT))
            p.drawRoundedRect(QRect(bar.left(), bar.top(), int(bar.width() * max(0.02, min(1.0, card.progress))), bar.height()), 2, 2)

    def _heart(self, p: QPainter, rect: QRect, card: Card, hover: bool):
        if card.favourite or hover:
            d = 22
            r = QRect(rect.right() - d - 8, rect.top() + 8, d, d)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawEllipse(r)
            p.drawPixmap(r.adjusted(4, 4, -4, -4), icons.pixmap("heart_fill" if card.favourite else "heart",
                                                                  "#ff6b8b" if card.favourite else theme.TEXT2, 14))

    @staticmethod
    def heart_rect(cell: QRect, mode: str) -> QRect:
        inner = cell.adjusted(GAP, GAP, -GAP, -GAP)
        if mode == LIST:
            return QRect(cell.right() - 40, cell.center().y() - 11, 22, 22)
        return QRect(inner.right() - 30, inner.top() + 8, 22, 22)

    def _provider_dot(self, p: QPainter, x: int, y: int, provider: str):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.PROVIDER_COLORS.get(provider, theme.MUTED)))
        p.drawEllipse(QPoint(x + 4, y), 3, 3)

    # ---- painting
    def paint(self, p: QPainter, option, index):
        card: Card = index.data(CardRole)
        pm: QPixmap | None = index.data(Qt.DecorationRole)
        selected = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        cell = option.rect
        inner = cell.adjusted(GAP, GAP, -GAP, -GAP)
        if self.mode == LIST:
            self._paint_row(p, cell, card, pm, selected, hover)
            p.restore()
            return
        thumb = QRect(inner.left(), inner.top(), inner.width(), self.thumb_height(cell.width()))
        radius = 6
        if selected or hover:                           # the whole tile (picture + text) lifts; no loud border
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 22 if selected else 9))
            p.drawRoundedRect(QRectF(cell.adjusted(1, 1, -1, -1)), radius + 3, radius + 3)
        if pm is not None:
            self._cover(p, pm, thumb, radius)
        else:
            self._placeholder(p, thumb, card, radius)
        if hover and not selected:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 12))
            p.drawRoundedRect(QRectF(thumb), radius, radius)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 120 if selected else 16), 1.2 if selected else 1))
        p.drawRoundedRect(QRectF(thumb).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        self._status_badge(p, thumb, card)
        self._heart(p, thumb, card, hover)
        # text
        p.setFont(self.f_title)
        p.setPen(QColor(theme.TEXT if (selected or hover) else "#d3d6dc"))
        ty = thumb.bottom() + 6
        fm = QFontMetrics(self.f_title)
        p.drawText(QRect(inner.left() + 2, ty, inner.width() - 4, fm.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(card.title, Qt.ElideRight, inner.width() - 4))
        if self.mode == GRID:
            p.setFont(self.f_sub)
            sy = ty + fm.height() + 3
            self._provider_dot(p, inner.left() + 2, sy + 8, card.provider)
            sub = " · ".join(x for x in (card.provider_name, card.type_label if not card.category else card.category.title()) if x)
            fs = QFontMetrics(self.f_sub)
            p.setPen(QColor(theme.MUTED))
            p.drawText(QRect(inner.left() + 14, sy, inner.width() - 16, fs.height()), Qt.AlignLeft | Qt.AlignVCenter,
                       fs.elidedText(sub, Qt.ElideRight, inner.width() - 16))
        p.restore()

    def _paint_row(self, p: QPainter, cell: QRect, card: Card, pm, selected: bool, hover: bool):
        row = cell.adjusted(8, 3, -8, -3)
        if selected or hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.BG3 if selected else theme.BG2))
            p.drawRoundedRect(QRectF(row), 8, 8)
            if selected:
                p.setPen(QPen(QColor(theme.ACCENT), 1.6))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(QRectF(row).adjusted(0.8, 0.8, -0.8, -0.8), 8, 8)
        t = QRect(row.left() + 6, row.top() + 4, row.height() - 8, row.height() - 8)
        if pm is not None:
            self._cover(p, pm, t, 6)
        else:
            self._placeholder(p, t, card, 6)
        x = t.right() + 14
        p.setFont(self.f_title)
        p.setPen(QColor(theme.TEXT))
        fm = QFontMetrics(self.f_title)
        width = max(60, row.width() - t.width() - 330)
        p.drawText(QRect(x, row.top() + 8, width, fm.height()), Qt.AlignLeft | Qt.AlignVCenter, fm.elidedText(card.title, Qt.ElideRight, width))
        p.setFont(self.f_sub)
        fs = QFontMetrics(self.f_sub)
        self._provider_dot(p, x, row.top() + 12 + fm.height() + 8, card.provider)
        p.setPen(QColor(theme.MUTED))
        p.drawText(QRect(x + 12, row.top() + 12 + fm.height(), width, fs.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   fs.elidedText(f"{card.provider_name} · {card.category.title() or '—'}", Qt.ElideRight, width))
        cols = row.right() - 300
        p.setPen(QColor(theme.TEXT2))
        p.drawText(QRect(cols, row.top(), 90, row.height()), Qt.AlignLeft | Qt.AlignVCenter, card.type_label)
        col = states.COLOR.get(card.status, theme.MUTED)
        p.setPen(QColor(col))
        p.drawText(QRect(cols + 100, row.top(), 120, row.height()), Qt.AlignLeft | Qt.AlignVCenter, STATUS_TEXT.get(card.status, card.status))
        if card.favourite:
            p.drawPixmap(QRect(row.right() - 30, row.center().y() - 8, 16, 16), icons.pixmap("heart_fill", "#ff6b8b", 16))
