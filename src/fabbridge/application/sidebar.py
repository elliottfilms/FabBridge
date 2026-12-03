"""Left navigation: grouped, collapsible, with user collections and provider filters."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import icons, theme

RESCAN = {"action": "rescan"}
NAV = [
    ("DISCOVER", [("Discover", "discover", {"view": "discover"}),
                  ("Featured", "featured", {"view": "featured"}),
                  ("Recently Added", "recent", {"view": "recent"})]),
    ("MY ASSETS", [("My Library", "library", {"view": "library"}),
                   ("Fab Library", "fab", {"view": "fablib"}),
                   ("Favourites", "heart", {"view": "favourites"}),
                   ("Updates", "updates", {"view": "updates"}),
                   ("Rescan library", "refresh", RESCAN)]),
    ("DOWNLOADS", [("Downloaded", "downloaded", {"view": "downloaded"}),
                   ("Recently Downloaded", "recent", {"view": "recent_downloaded"}),
                   ("Recently Imported", "progress", {"view": "recent_imported"}),
                   ("In Progress", "progress", {"view": "progress"}),
                   ("Missing Files", "missing", {"view": "missing"})]),
    ("COLLECTIONS", []),
    ("CATEGORIES", [("3D Assets", "model", {"view": "category", "category": "model"}),
                    ("Materials", "surface", {"view": "category", "category": "surface"}),
                    ("Textures", "texture", {"view": "category", "category": "texture"}),
                    ("HDRIs", "hdri", {"view": "category", "category": "hdri"}),
                    ("Vegetation", "plant", {"view": "category", "category": "plant"}),
                    ("Decals", "decal", {"view": "category", "category": "decal"}),
                    ("Environments", "environment", {"view": "category", "category": "environment"}),
                    ("Industrial", "industrial", {"view": "category", "category": "industrial"}),
                    ("Architecture", "architecture", {"view": "category", "category": "architecture"})]),
    ("PROVIDERS", [("All providers", "provider", {"view": "provider", "provider": None}),
                   ("Poly Haven", "provider", {"view": "provider", "provider": "polyhaven"}),
                   ("Quixel Megascans", "quixel", {"view": "provider", "provider": "fab:quixel"}),
                   ("Fab · all", "provider", {"view": "provider", "provider": "fab"}),
                   ("Fab · other publishers", "provider", {"view": "provider", "provider": "fab:other"})]),
]
NEW_COLLECTION = {"action": "new_collection"}


class Sidebar(QWidget):
    navigated = Signal(dict)
    groups_changed = Signal()                       # the user folded or unfolded a group (the window remembers it)
    new_collection_requested = Signal()
    rescan_requested = Signal()
    collection_menu = Signal(str, QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setMinimumWidth(212)
        self.setMaximumWidth(260)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 8)
        lay.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(18, 16, 14, 12)
        logo = QLabel()
        logo.setPixmap(icons.pixmap("cube3d", theme.ACCENT, 22))
        name = QLabel("FabBridge", objectName="h2")
        head.addWidget(logo)
        head.addSpacing(8)
        head.addWidget(name)
        head.addStretch(1)
        lay.addLayout(head)
        self.tree = QTreeWidget(objectName="nav", headerHidden=True, indentation=0, rootIsDecorated=False,
                                expandsOnDoubleClick=False, iconSize=QSize(17, 17))
        self.tree.setFocusPolicy(Qt.NoFocus)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemClicked.connect(self._clicked)
        lay.addWidget(self.tree, 1)
        self.groups: dict[str, QTreeWidgetItem] = {}
        self.items: dict[str, QTreeWidgetItem] = {}
        self._current_key: str | None = None
        for title, entries in NAV:
            g = QTreeWidgetItem([title])
            g.setFlags(Qt.ItemIsEnabled)
            f = QFont(g.font(0))
            f.setPointSizeF(8.2)
            f.setBold(True)
            f.setLetterSpacing(QFont.AbsoluteSpacing, 1.1)
            g.setFont(0, f)
            g.setForeground(0, QColor(theme.MUTED))
            g.setSizeHint(0, QSize(0, 28))
            self.tree.addTopLevelItem(g)
            self.groups[title] = g
            for label, ic, flt in entries:
                self._add(g, label, ic, flt)
            g.setExpanded(True)
            self._set_chevron(g)
        self.tree.itemExpanded.connect(self._folded)
        self.tree.itemCollapsed.connect(self._folded)

    # -- building -------------------------------------------------------------------
    def _add(self, parent, label, ic, flt):
        it = QTreeWidgetItem([label])
        it.setData(0, Qt.UserRole + 1, label)                 # the plain label; counts are appended to the shown text
        it.setIcon(0, icons.icon(ic))
        it.setData(0, Qt.UserRole, flt)
        it.setSizeHint(0, QSize(0, 29))
        parent.addChild(it)
        self.items[self._key(flt)] = it
        return it

    @staticmethod
    def _key(flt: dict) -> str:
        return "|".join(f"{k}={flt[k]}" for k in sorted(flt))

    def _set_chevron(self, item=None):
        for g in self.groups.values():
            g.setIcon(0, icons.icon("chevron_down" if g.isExpanded() else "chevron_right", theme.MUTED))

    def _folded(self, item=None):
        self._set_chevron(item)
        self.groups_changed.emit()

    def collapsed_groups(self) -> list[str]:
        return [t for t, g in self.groups.items() if not g.isExpanded()]

    def set_collapsed_groups(self, titles) -> None:
        self.tree.blockSignals(True)
        for t, g in self.groups.items():
            g.setExpanded(t not in set(titles))
        self.tree.blockSignals(False)
        self._set_chevron()

    def set_collections(self, names: list[str]) -> None:
        g = self.groups["COLLECTIONS"]
        keep = self._current_key
        for key in [k for k in self.items if k.startswith("collection=") or k == self._key(NEW_COLLECTION)]:
            self.items.pop(key, None)
        g.takeChildren()
        for n in names:
            self._add(g, n, "collection", {"view": "collection", "collection": n})
        self._add(g, "New collection…", "plus", NEW_COLLECTION)
        if keep and keep in self.items:
            self.tree.blockSignals(True)
            self.tree.setCurrentItem(self.items[keep])
            self.tree.blockSignals(False)

    def set_counts(self, counts: dict[str, int]) -> None:
        """Show '(n)' after the entries named by their filter key; entries not listed keep their plain label."""
        for key, n in counts.items():
            it = self.items.get(key)
            if it is not None:
                it.setText(0, f"{it.data(0, Qt.UserRole + 1)} ({n})")

    # -- interaction ----------------------------------------------------------------------
    def select(self, flt: dict, emit: bool = False) -> None:
        it = self.items.get(self._key(flt))
        if it is None:
            return
        self._current_key = self._key(flt)
        self.tree.setCurrentItem(it)
        if emit:
            self.navigated.emit(flt)

    def _clicked(self, item: QTreeWidgetItem, _col):
        if item in self.groups.values():
            item.setExpanded(not item.isExpanded())
            return
        flt = item.data(0, Qt.UserRole)
        if flt == RESCAN:
            self.rescan_requested.emit()
            if self._current_key and self._current_key in self.items:
                self.tree.setCurrentItem(self.items[self._current_key])
            return
        if flt == NEW_COLLECTION:
            self.new_collection_requested.emit()
            if self._current_key and self._current_key in self.items:
                self.tree.setCurrentItem(self.items[self._current_key])       # "New collection" is an action, not a place
            return
        self._current_key = self._key(flt)
        self.navigated.emit(flt)

    def _menu(self, pos: QPoint):
        item = self.tree.itemAt(pos)
        flt = item.data(0, Qt.UserRole) if item else None
        if flt and flt.get("collection"):
            self.collection_menu.emit(flt["collection"], self.tree.viewport().mapToGlobal(pos))
