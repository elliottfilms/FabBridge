"""Visual design system. One place for every colour, size and style rule.

Direction: calm graphite surfaces, thin low-contrast borders, one restrained blue accent used only for selection and
the primary action, generous type hierarchy, no heavy rounding. Layers (darkest to lightest):
  BG0 window  <  BG1 panels  <  BG2 controls/cards  <  BG3 hover
"""

BG0 = "#121316"      # window / grid background
BG1 = "#181a1e"      # sidebar, info panel, toolbar, bottom panel
BG2 = "#1f2227"      # inputs, buttons, cards
BG3 = "#292d33"      # hover
BORDER = "#2a2d33"
BORDER_STRONG = "#363a42"
TEXT = "#e6e8ec"
TEXT2 = "#a7acb5"
MUTED = "#6e7480"
ACCENT = "#4c9dff"
ACCENT_DIM = "#2f5f99"
OK = "#4cc38a"
WARN = "#e0a43b"
BAD = "#e5604f"

# Provider identity colours (small dots/chips only)
PROVIDER_COLORS = {"polyhaven": "#e2557b", "fab": "#9d7bff", "local": "#7a8190"}

FONT = '"Segoe UI Variable Text", "Segoe UI", "Noto Sans", "Helvetica Neue", sans-serif'
BASE_PX = 13

# kept for older call sites
CARD, CARD_HOVER = BG2, BG3
PANEL = BG1
BG = BG0

STYLESHEET = f"""
* {{ font-family: {FONT}; font-size: {BASE_PX}px; color: {TEXT}; outline: 0; }}
QMainWindow, QWidget#root {{ background: {BG0}; }}
QToolTip {{ background: {BG2}; color: {TEXT}; border: 1px solid {BORDER_STRONG}; padding: 4px 6px; }}

/* ---- surfaces ---- */
QWidget#sidebar, QWidget#infoPanel, QWidget#infoBody, QWidget#topbar, QWidget#bottomPanel {{ background: {BG1}; }}
QWidget#topbar {{ border-bottom: 1px solid {BORDER}; }}
QWidget#sidebar {{ border-right: 1px solid {BORDER}; }}
QWidget#infoPanel {{ border-left: 1px solid {BORDER}; }}
QWidget#bottomPanel {{ border-top: 1px solid {BORDER}; }}
QWidget#bottomHeader {{ background: {BG1}; }}
QStatusBar {{ background: {BG1}; border-top: 1px solid {BORDER}; color: {TEXT2}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {TEXT2}; padding: 0 8px; }}
QSplitter::handle {{ background: {BORDER}; width: 1px; height: 1px; }}

/* ---- text ---- */
QLabel {{ background: transparent; }}
QLabel#h1 {{ font-size: 19px; font-weight: 600; }}
QLabel#h2 {{ font-size: 14px; font-weight: 600; }}
QLabel#sectionTitle {{ color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#secondary {{ color: {TEXT2}; }}
QLabel#empty {{ color: {MUTED}; font-size: 14px; }}
QLabel#banner {{ background: {BG2}; border: 1px solid {BORDER_STRONG}; border-radius: 6px; padding: 8px 10px; color: {TEXT2}; }}
QWidget#banner {{ background: {BG2}; border-bottom: 1px solid {BORDER_STRONG}; }}
QLabel#chip {{ background: {BG2}; border: 1px solid {BORDER}; border-radius: 9px; padding: 1px 8px; color: {TEXT2}; font-size: 11px; }}

/* ---- inputs ---- */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: {BG2}; border: 1px solid {BORDER}; border-radius: 6px;
    padding: 6px 10px; selection-background-color: {ACCENT_DIM}; min-height: 18px; }}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{ border-color: {BORDER_STRONG}; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {ACCENT}; }}
QLineEdit#search {{ padding-left: 34px; min-height: 20px; border-radius: 8px; background: {BG2}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: none; width: 0; }}
QComboBox QAbstractItemView {{ background: {BG2}; border: 1px solid {BORDER_STRONG}; selection-background-color: {BG3};
    selection-color: {TEXT}; padding: 4px; outline: 0; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {BORDER_STRONG}; border-radius: 4px; background: {BG2}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}

/* ---- buttons ---- */
QPushButton {{ background: {BG2}; border: 1px solid {BORDER}; border-radius: 6px; padding: 7px 14px; }}
QPushButton:hover {{ background: {BG3}; border-color: {BORDER_STRONG}; }}
QPushButton:pressed {{ background: {BG1}; }}
QPushButton:disabled {{ color: {MUTED}; background: {BG1}; border-color: {BORDER}; }}
QPushButton#primary {{ background: {ACCENT}; border-color: {ACCENT}; color: #07121f; font-weight: 600; }}
QPushButton#primary:hover {{ background: #6cb0ff; border-color: #6cb0ff; }}
QPushButton#primary:disabled {{ background: {BG2}; border-color: {BORDER}; color: {MUTED}; }}
QPushButton#flat {{ background: transparent; border-color: transparent; color: {TEXT2}; padding: 5px 8px; }}
QPushButton#flat:hover {{ background: {BG3}; color: {TEXT}; }}
QPushButton#danger:hover {{ border-color: {BAD}; color: {BAD}; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 5px; color: {TEXT2}; }}
QToolButton:hover {{ background: {BG3}; color: {TEXT}; }}
QToolButton:checked {{ background: {BG3}; border-color: {BORDER_STRONG}; color: {TEXT}; }}
QToolButton#account {{ border-color: {BORDER}; padding: 5px 10px; }}

/* ---- sidebar tree ---- */
QTreeWidget#nav {{ background: transparent; border: none; }}
QTreeWidget#nav::item {{ padding: 6px 8px; margin: 1px 8px; border-radius: 6px; color: {TEXT2}; }}
QTreeWidget#nav::item:hover {{ background: {BG2}; color: {TEXT}; }}
QTreeWidget#nav::item:selected {{ background: {BG3}; color: {TEXT}; }}
QTreeWidget#nav::branch {{ background: transparent; }}

/* ---- lists / views ---- */
QListView {{ background: {BG0}; border: none; }}
QListWidget, QTreeWidget, QTableWidget {{ background: {BG0}; border: 1px solid {BORDER}; border-radius: 6px; }}
QListWidget::item:selected, QTreeWidget::item:selected {{ background: {BG3}; color: {TEXT}; }}
QHeaderView::section {{ background: {BG1}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER}; padding: 5px 8px;
    font-size: 11px; font-weight: 600; }}
QScrollArea {{ border: none; background: transparent; }}

/* ---- scrollbars ---- */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {BORDER_STRONG}; border-radius: 3px; min-height: 36px; }}
QScrollBar::handle:vertical:hover {{ background: {MUTED}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {BORDER_STRONG}; border-radius: 3px; min-width: 36px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; border: none; width: 0; height: 0; }}

/* ---- progress / slider / tabs ---- */
QProgressBar {{ background: {BG2}; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
QProgressBar[state="done"]::chunk {{ background: {OK}; }}
QProgressBar[state="failed"]::chunk {{ background: {BAD}; }}
QProgressBar[state="paused"]::chunk {{ background: {WARN}; }}
QSlider::groove:horizontal {{ height: 4px; background: {BORDER_STRONG}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; background: {TEXT2}; }}
QSlider::handle:horizontal:hover {{ background: {TEXT}; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {BORDER}; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 7px 14px; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom-color: {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QMenu {{ background: {BG2}; border: 1px solid {BORDER_STRONG}; padding: 5px; }}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 4px; }}
QMenu::item:selected {{ background: {BG3}; }}
QMenu::item:disabled {{ color: {MUTED}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 5px 6px; }}
QDialog {{ background: {BG1}; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 8px; margin-top: 10px; padding: 12px 10px 8px 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; color: {MUTED}; font-size: 11px; font-weight: 600; padding: 0 4px; }}
QMessageBox {{ background: {BG1}; }}

/* ---- settings ---- */
QDialog QScrollArea, QDialog QScrollArea > QWidget > QWidget {{ background: transparent; }}
QWidget#settingsSide {{ background: {BG1}; border-right: 1px solid {BORDER}; }}
QWidget#settingsFoot {{ background: {BG1}; border-top: 1px solid {BORDER}; }}
QListWidget#settingsNav {{ background: transparent; border: none; }}
QListWidget#settingsNav::item {{ padding: 8px 12px; margin: 1px 0; border-radius: 6px; color: {TEXT2}; }}
QListWidget#settingsNav::item:hover {{ background: {BG2}; color: {TEXT}; }}
QListWidget#settingsNav::item:selected {{ background: {BG3}; color: {TEXT}; border-left: 2px solid {ACCENT}; }}
QFrame#card {{ background: {BG2}; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame#hairline {{ background: {BORDER}; border: none; max-height: 1px; }}
QCheckBox::indicator:disabled {{ background: {BG1}; }}
QPlainTextEdit {{ background: {BG0}; border: 1px solid {BORDER}; border-radius: 6px; padding: 6px; font-family: Consolas, monospace; font-size: 12px; }}
"""
