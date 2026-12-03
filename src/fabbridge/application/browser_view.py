"""The central asset grid: slider-driven columns, grid/compact/list modes, banners, empty and loading states."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QModelIndex, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QListView, QPushButton, QStackedLayout, QVBoxLayout,
                               QWidget)

from .cards import COMPACT, GAP, GRID, LIST, BrowserModel, Card, CardDelegate, CardRole, ThumbnailLoader


class _View(QListView):
    heart_clicked = Signal(object)
    context_requested = Signal(object, object)         # Card or None, global QPoint
    reached_end = Signal()

    def __init__(self, delegate: CardDelegate):
        super().__init__()
        self.delegate = delegate
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self.setFrameShape(QListView.NoFrame)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._ctx)
        self.setItemDelegate(delegate)
        self.verticalScrollBar().valueChanged.connect(self._scrolled)
        self._press_heart: QModelIndex | None = None
        self._anim = QVariantAnimation(self, duration=150, easingCurve=QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(lambda v: self.verticalScrollBar().setValue(int(v)))
        self._target = 0

    def wheelEvent(self, e):
        """Smooth, predictable wheel scrolling: a fixed distance per notch, eased, and consumed here so no parent scroll
        area ever also moves (the sidebar, the grid and the info panel scroll independently)."""
        bar = self.verticalScrollBar()
        px = e.pixelDelta().y()
        dy = px if px else e.angleDelta().y() / 120.0 * 96            # touchpads give pixels, wheels give notches
        if not dy:
            e.accept()
            return
        base = self._target if self._anim.state() == QVariantAnimation.Running else bar.value()
        self._target = max(bar.minimum(), min(bar.maximum(), int(base - dy)))
        if px:
            bar.setValue(self._target)                                    # touchpad: 1:1, no easing on top of its own inertia
        else:
            self._anim.stop()
            self._anim.setStartValue(bar.value())
            self._anim.setEndValue(self._target)
            self._anim.start()
        e.accept()

    def _scrolled(self, v):
        bar = self.verticalScrollBar()
        if bar.maximum() > 0 and v >= bar.maximum() - 400:
            self.reached_end.emit()

    def _ctx(self, pos):
        ix = self.indexAt(pos)
        if ix.isValid() and not self.selectionModel().isSelected(ix):
            self.setCurrentIndex(ix)
        self.context_requested.emit(ix.data(CardRole) if ix.isValid() else None, self.viewport().mapToGlobal(pos))

    def _on_heart(self, pos) -> QModelIndex | None:
        ix = self.indexAt(pos)
        if ix.isValid() and self.delegate.heart_rect(self.visualRect(ix), self.delegate.mode).contains(pos):
            return ix
        return None

    def mousePressEvent(self, e):
        self._press_heart = self._on_heart(e.position().toPoint()) if e.button() == Qt.LeftButton else None
        if self._press_heart is None:
            super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if self._press_heart is not None:
            if self._on_heart(e.position().toPoint()) == self._press_heart:
                self.heart_clicked.emit(self._press_heart.data(CardRole))
            self._press_heart = None
            return
        super().mouseReleaseEvent(e)


class BrowserView(QWidget):
    selection_changed = Signal(list)               # list[Card]
    activated = Signal(object)                     # Card (double-click / Enter)
    heart_clicked = Signal(object)
    context_requested = Signal(object, object)
    load_more = Signal()
    retry_clicked = Signal()

    def __init__(self, loader: ThumbnailLoader, fetcher_for=None, parent=None):
        super().__init__(parent)
        self.model = BrowserModel(loader, fetcher_for, self)
        self.delegate = CardDelegate(self)
        self.mode = GRID
        self.target_width = 190
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.banner = QWidget(objectName="banner")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(18, 8, 12, 8)
        self.banner_text = QLabel(wordWrap=True)
        self.banner_btn = QPushButton("Retry", objectName="flat")
        self.banner_btn.clicked.connect(self.retry_clicked.emit)
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(self.banner_btn)
        self.banner.hide()
        lay.addWidget(self.banner)
        holder = QWidget()
        self.stack = QStackedLayout(holder)
        self.stack.setStackingMode(QStackedLayout.StackAll)
        self.view = _View(self.delegate)
        self.view.setModel(self.model)
        self.view.selectionModel().selectionChanged.connect(self._sel)
        self.view.doubleClicked.connect(lambda ix: self.activated.emit(ix.data(CardRole)))
        self.view.heart_clicked.connect(self.heart_clicked.emit)
        self.view.context_requested.connect(self.context_requested.emit)
        self.view.reached_end.connect(self.load_more.emit)
        self.view.viewport().installEventFilter(self)
        self.empty = QLabel(objectName="empty", alignment=Qt.AlignCenter, wordWrap=True)
        self.empty.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.empty)
        self.stack.setCurrentWidget(self.view)
        lay.addWidget(holder, 1)
        self.footer = QLabel("", objectName="muted", alignment=Qt.AlignCenter)
        self.footer.setFixedHeight(0)
        lay.addWidget(self.footer)
        self.model.modelReset.connect(self._refresh_empty)
        self.model.rowsInserted.connect(self._refresh_empty)

    # ------------------------------------------------------------------ layout
    def eventFilter(self, obj, ev):
        if obj is self.view.viewport() and ev.type() == ev.Type.Resize:
            self._relayout()
        return super().eventFilter(obj, ev)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.delegate.mode = mode
        self._relayout()

    def set_target_width(self, px: int) -> None:
        self.target_width = px
        self._relayout()

    def columns(self) -> int:
        w = max(1, self._usable_width())
        if self.mode == LIST:
            return 1
        target = self.target_width if self.mode == GRID else int(self.target_width * 0.72)
        return max(1, round(w / max(110, target)))        # nearest column count, so tiles stay close to the chosen size at any window width

    def _usable_width(self) -> int:
        # Always reserve the scrollbar's width: otherwise the bar appearing shrinks the viewport after layout and
        # the last column wraps, leaving a ragged gap on the right.
        return self.view.width() - 2 * self.view.frameWidth() - max(18, self.view.verticalScrollBar().sizeHint().width() + 6)

    def _relayout(self) -> None:
        w = self._usable_width()
        if w < 50:
            return
        cols = self.columns()
        cw = w // cols
        self.view.setGridSize(QSize(cw, self.delegate.cell_height(self.mode, cw)))
        self.view.doItemsLayout()
        self.view.viewport().update()

    # ------------------------------------------------------------------ state
    def _sel(self, *_):
        cards = [i.data(CardRole) for i in self.view.selectionModel().selectedIndexes()]
        self.selection_changed.emit(cards)

    def selected_cards(self) -> list[Card]:
        return [i.data(CardRole) for i in self.view.selectionModel().selectedIndexes()]

    def current_card(self) -> Card | None:
        ix = self.view.currentIndex()
        return ix.data(CardRole) if ix.isValid() else None

    def select_key(self, key: str) -> None:
        row = self.model.row_of(key)
        if row is not None:
            ix = self.model.index(row)
            self.view.setCurrentIndex(ix)
            self.view.scrollTo(ix)

    def set_empty_message(self, text: str) -> None:
        self._empty_text = text
        self._refresh_empty()

    def _refresh_empty(self, *_):
        empty = self.model.rowCount() == 0
        self.empty.setText(getattr(self, "_empty_text", "") if empty else "")
        self.empty.setVisible(empty and bool(getattr(self, "_empty_text", "")))

    def set_banner(self, text: str | None, retry: bool = False) -> None:
        self.banner.setVisible(bool(text))
        self.banner_text.setText(text or "")
        self.banner_btn.setVisible(retry)

    def set_footer(self, text: str) -> None:
        self.footer.setText(text)
        self.footer.setFixedHeight(26 if text else 0)
