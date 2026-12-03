"""Generate the FabBridge app icon (resources/fabbridge.ico + .png). Needs PySide6; run once.

Run on a real display platform (NOT QT_QPA_PLATFORM=offscreen): the offscreen backend has no fonts."""
import sys
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen

app = QGuiApplication([])
out = Path(__file__).resolve().parents[1] / "src" / "fabbridge" / "resources"
out.mkdir(parents=True, exist_ok=True)
N = 256
img = QImage(N, N, QImage.Format_ARGB32)
img.fill(Qt.transparent)
p = QPainter(img)
p.setRenderHint(QPainter.Antialiasing)
g = QLinearGradient(0, 0, N, N)
g.setColorAt(0, QColor("#2b2f3a")); g.setColorAt(1, QColor("#16181d"))
p.setBrush(g); p.setPen(Qt.NoPen)
p.drawRoundedRect(QRectF(8, 8, N - 16, N - 16), 52, 52)
# a bridge: arch + deck, in the app's accent blue
accent = QColor("#3ba1ff")
pen = QPen(accent, 16, Qt.SolidLine, Qt.RoundCap)
p.setPen(pen); p.setBrush(Qt.NoBrush)
arch = QPainterPath(QPointF(46, 170)); arch.quadTo(QPointF(128, 40), QPointF(210, 170))
p.drawPath(arch)
p.drawLine(QPointF(34, 170), QPointF(222, 170))
pen.setWidth(10); p.setPen(pen)
for x in (84, 128, 172):
    p.drawLine(QPointF(x, 170), QPointF(x, 170 - (130 * 4 * (x - 46) * (210 - x) / (210 - 46) ** 2) * 0.5 - 6))
f = QFont("Segoe UI", 54); f.setBold(True); p.setFont(f); p.setPen(QColor("white"))
p.drawText(QRectF(0, 178, N, 70), Qt.AlignHCenter | Qt.AlignVCenter, "Fab")
p.end()
ok_png = img.save(str(out / "fabbridge.png"))
ok_ico = img.save(str(out / "fabbridge.ico"))
print("png", ok_png, "ico", ok_ico, out)
sys.exit(0 if ok_png and ok_ico else 1)
