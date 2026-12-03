"""Top toolbar: search, provider/category/sort filters, view mode, thumbnail size, refresh, account."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QHBoxLayout, QLineEdit, QSlider, QToolButton, QWidget)

from . import icons, theme
from .cards import COMPACT, GRID, LIST

PROVIDERS = [("All Providers", None), ("Poly Haven", "polyhaven"), ("Fab · All", "fab"),
             ("Fab · Quixel Megascans", "fab:quixel"), ("Fab · Other publishers", "fab:other")]
FORMATS = [("Any format", None), ("Houdini-ready", "houdini"), ("FBX", "fbx"), ("USD", "usd"), ("glTF", "gltf"),
           ("Textures only", "textures"), ("HDRIs", "hdri")]
CATEGORIES = [("All Categories", None), ("3D Assets", "model"), ("Materials", "surface"), ("Textures", "texture"),
              ("HDRIs", "hdri"), ("Vegetation", "plant"), ("Decals", "decal"), ("Environments", "environment"),
              ("Industrial", "industrial"), ("Architecture", "architecture")]
SORTS = [("Most relevant", "popular"), ("Recently added", "newest"), ("Alphabetical", "name"), ("Downloaded first", "downloaded")]


class TopBar(QWidget):
    search_changed = Signal(str)
    provider_changed = Signal(object)
    category_changed = Signal(object)
    format_changed = Signal(object)
    sort_changed = Signal(str)
    mode_changed = Signal(str)
    size_changed = Signal(int)
    refresh_clicked = Signal()
    account_clicked = Signal()
    settings_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("topbar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(8)
        self.search = QLineEdit(objectName="search", placeholderText="Search assets, tags, publishers…", clearButtonEnabled=True)
        self.search.setMinimumWidth(230)
        act = self.search.addAction(icons.icon("search", theme.MUTED), QLineEdit.LeadingPosition)
        self._debounce = QTimer(self, singleShot=True, interval=180)
        self._debounce.timeout.connect(lambda: self.search_changed.emit(self.search.text().strip()))
        self.search.textChanged.connect(lambda _: self._debounce.start())
        self.search.returnPressed.connect(lambda: (self._debounce.stop(), self.search_changed.emit(self.search.text().strip())))
        lay.addWidget(self.search, 1)
        self.provider = self._combo(PROVIDERS, 100)
        self.category = self._combo(CATEGORIES, 100)
        self.format = self._combo(FORMATS, 90)
        self.sort = self._combo(SORTS, 110)
        self.provider.currentIndexChanged.connect(lambda _: self.provider_changed.emit(self.provider.currentData()))
        self.category.currentIndexChanged.connect(lambda _: self.category_changed.emit(self.category.currentData()))
        self.sort.currentIndexChanged.connect(lambda _: self.sort_changed.emit(self.sort.currentData()))
        self.format.currentIndexChanged.connect(lambda _: self.format_changed.emit(self.format.currentData()))
        for w in (self.provider, self.category, self.format, self.sort):
            lay.addWidget(w)
        # view mode (exclusive)
        self.modes = QButtonGroup(self)
        self.mode_buttons = {}
        for mode, ic, tip in ((GRID, "grid", "Large grid"), (COMPACT, "compact", "Compact grid"), (LIST, "list", "List")):
            b = QToolButton(checkable=True, toolTip=tip, iconSize=QSize(18, 18))
            b.setIcon(icons.icon(ic))
            self.modes.addButton(b)
            self.mode_buttons[mode] = b
            b.clicked.connect(lambda _=False, m=mode: self.mode_changed.emit(m))
            lay.addWidget(b)
        self.mode_buttons[GRID].setChecked(True)
        self.slider = QSlider(Qt.Horizontal, minimum=130, maximum=360, singleStep=10, pageStep=30, value=190, fixedWidth=90,
                              toolTip="Thumbnail size")
        self.slider.valueChanged.connect(self.size_changed.emit)
        lay.addWidget(self.slider)
        self.refresh_btn = QToolButton(toolTip="Refresh (re-fetch the catalogue)", iconSize=QSize(18, 18))
        self.refresh_btn.setIcon(icons.icon("refresh"))
        self.refresh_btn.clicked.connect(self.refresh_clicked.emit)
        lay.addWidget(self.refresh_btn)
        self.settings_btn = QToolButton(toolTip="Settings", iconSize=QSize(18, 18))
        self.settings_btn.setIcon(icons.icon("settings"))
        self.settings_btn.clicked.connect(self.settings_clicked.emit)
        lay.addWidget(self.settings_btn)
        self.account_btn = QToolButton(objectName="account", toolTip="Epic Games account", iconSize=QSize(18, 18))
        self.account_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.account_btn.setIcon(icons.icon("user"))
        self.account_btn.setText("Epic · Not connected")
        self.account_btn.clicked.connect(self.account_clicked.emit)
        lay.addWidget(self.account_btn)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = self.width()                                       # the bar sits between the sidebar and the info panel, so it is narrow
        wide = w >= 1150
        self.provider.setVisible(w >= 560)
        self.sort.setVisible(w >= 560)
        self.category.setVisible(wide)                         # the sidebar has the categories; keep the bar readable when narrow
        self.format.setVisible(wide)
        self.slider.setVisible(w >= 720)          # thumbnail size is also a setting; keep the bar from overflowing
        self.settings_btn.setVisible(w >= 820)
        compact = w < 900                          # account: icon only when space is tight (text is the tooltip)
        self.account_btn.setToolButtonStyle(Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextBesideIcon)

    @staticmethod
    def _combo(items, width):
        c = QComboBox()
        # sized to their content (not a fixed width) so the search box keeps real room on a normal-sized window
        c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        c.setMinimumContentsLength(max(6, width // 11))
        c.setMinimumWidth(0)
        for label, value in items:
            c.addItem(label, value)
        return c

    def set_account(self, text: str, connected: bool) -> None:
        self.account_btn.setText(text)
        self.account_btn.setIcon(icons.icon("user", theme.OK if connected else theme.TEXT2, theme.OK if connected else theme.TEXT))

    def set_publisher(self, seller_id: str, name: str) -> None:
        """Add (or reuse) a 'Fab · <publisher>' entry and select it: the publisher filter."""
        data = f"fab:seller:{seller_id}"
        i = self.provider.findData(data)
        self.provider.blockSignals(True)
        if i < 0:
            for k in range(self.provider.count() - 1, -1, -1):          # only one dynamic publisher entry at a time
                if str(self.provider.itemData(k)).startswith("fab:seller:"):
                    self.provider.removeItem(k)
            self.provider.addItem(f"Fab · {name}", data)
            i = self.provider.findData(data)
        self.provider.setCurrentIndex(i)
        self.provider.blockSignals(False)

    def set_provider(self, provider_id) -> None:
        i = max(0, self.provider.findData(provider_id))
        self.provider.blockSignals(True)
        self.provider.setCurrentIndex(i)
        self.provider.blockSignals(False)

    def set_category(self, key) -> None:
        i = max(0, self.category.findData(key))
        self.category.blockSignals(True)
        self.category.setCurrentIndex(i)
        self.category.blockSignals(False)

    def set_mode(self, mode: str) -> None:
        if mode in self.mode_buttons:
            self.mode_buttons[mode].setChecked(True)

    def set_sort_options(self, options: list[tuple[str, str]]) -> None:
        cur = self.sort.currentData()
        self.sort.blockSignals(True)
        self.sort.clear()
        for label, value in options:
            self.sort.addItem(label, value)
        self.sort.setCurrentIndex(max(0, self.sort.findData(cur)))
        self.sort.blockSignals(False)
