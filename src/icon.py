from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPolygon

app = QGuiApplication([])
img = QImage(256, 256, QImage.Format_ARGB32)
img.fill(Qt.transparent)
p = QPainter(img)
p.setRenderHint(QPainter.Antialiasing)
p.setPen(Qt.NoPen)
p.setBrush(QColor("#006c62"))
p.drawRoundedRect(4, 4, 248, 248, 58, 58)
for color in ["#ffffff", "#81f1cd"]:
    p.setPen(QPen(QColor(color), 19, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawLine(55, 91, 194, 91)
    p.drawPolyline(QPolygon([QPoint(157, 54), QPoint(194, 91), QPoint(157, 128)]))
    p.translate(256, 256)
    p.rotate(180)
p.end()
assert img.save(str(Path(__file__).with_name("app.ico")))
