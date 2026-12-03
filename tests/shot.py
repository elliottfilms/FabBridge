"""Render the real main window (demo data, offscreen) to PNGs for visual review: python tests/shot.py OUTDIR [WxH ...]"""
import os, sys, tempfile
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from PySide6.QtWidgets import QApplication
from fabbridge.application import demo, theme
from fabbridge.application.context import AppContext
from fabbridge.application.main_window import MainWindow

out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
sizes = [tuple(map(int, a.split("x"))) for a in sys.argv[2:]] or [(1400, 860)]
app = QApplication.instance() or QApplication([])
from PySide6.QtGui import QFontDatabase
for f in ("segoeui.ttf", "segoeuib.ttf", "seguisb.ttf", "segoeuil.ttf"):
    QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + f)
app.setStyleSheet(theme.STYLESHEET)
tmp = tempfile.TemporaryDirectory()
ctx = AppContext.create(str(Path(tmp.name) / "cfg"), str(Path(tmp.name) / "lib"))
demo.populate(ctx, Path(tmp.name) / "incoming")
w = MainWindow(ctx, start_services=False)
w.sidebar.select({"view": "library"}, emit=True)
for (W, H) in sizes:
    w.resize(W, H); w.show()
    for _ in range(40):
        app.processEvents()
    w.browser.select_key(w.browser.model.card_at(0).key) if w.browser.model.rowCount() else None
    for _ in range(40):
        app.processEvents()
    w.grab().save(str(out / f"main_{W}x{H}.png"))
print("ok")
