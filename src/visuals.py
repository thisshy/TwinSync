"""Local artwork and live status surfaces for the two-device workspace."""

from math import cos, pi, sin

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QSizePolicy, QWidget

from motion import edge, enabled, tint, tween


def dark():
    return bool(QApplication.instance().property("twDark"))


def gradient(rect, first, last):
    brush = QLinearGradient(rect.topLeft(), rect.bottomRight())
    brush.setColorAt(0, QColor(first))
    brush.setColorAt(1, QColor(last))
    return brush


def droplets(p, center, distance, radius, color):
    """Two round lobes share a narrowing, curved neck as they separate."""
    p.save()
    p.translate(center)
    p.setBrush(color)
    p.setPen(Qt.NoPen)
    d, r = distance, radius
    if d < 2.3 * r:
        waist = r * min(1, (2.3 - d / r) * 0.58)
        path = QPainterPath(QPointF(-d, -r))
        path.cubicTo(-0.5 * d, -r, -0.52 * d, -waist, 0, -waist)
        path.cubicTo(0.52 * d, -waist, 0.5 * d, -r, d, -r)
        path.lineTo(d, r)
        path.cubicTo(0.5 * d, r, 0.52 * d, waist, 0, waist)
        path.cubicTo(-0.52 * d, waist, -0.5 * d, r, -d, r)
        p.drawPath(path)
    for x in (-d, d):
        p.drawEllipse(QPointF(x, 0), r, r)
    p.restore()


class Island(QLabel):
    """Morph inside a reserved header slot so nearby controls never shift."""

    def __init__(self):
        super().__init__()
        self.setObjectName("island")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumWidth(110)
        self.setFixedHeight(42)
        self.activity = ""
        self.online = None
        self.start_width = 34
        self.expand = tween(self, self.advance, 365)
        self.expand.setEasingCurve(QEasingCurve.OutBack)
        self.clock = tween(self, self.advance, 1800, repeat=True)
        self.update_state(None, "正在连接")

    def advance(self, _):
        self.update()

    def target_width(self):
        return min(self.width() - 4, self.fontMetrics().horizontalAdvance(self.text()) + 54)

    def face_width(self):
        w = self.target_width()
        if self.expand.state() == QAbstractAnimation.Running:
            w = self.start_width + (w - self.start_width) * self.expand.currentValue()
        return min(self.width() - 2, w)

    def update_state(self, online, connection, activity=""):
        old = self.face_width()
        self.online, self.activity = online, activity
        self.setText(activity or connection)
        self.setAccessibleName(self.text())
        if self.isVisible() and enabled() and abs(old - self.target_width()) > 4:
            self.start_width = old
            self.expand.stop()
            self.expand.start()
        self.animate()
        self.update()

    def animate(self):
        if self.isVisible() and enabled() and (self.activity or self.online is None):
            self.clock.start()
        else:
            self.clock.stop()

    def showEvent(self, event):
        super().showEvent(event)
        if enabled():
            self.start_width = 34
            self.expand.start()
        self.animate()

    def hideEvent(self, event):
        self.clock.stop()
        self.expand.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.face_width()
        # Unfurl from one droplet. Reserve the whole header slot throughout.
        stretch = (
            sin(self.expand.currentValue() * pi)
            if self.expand.state() == QAbstractAnimation.Running
            else 0
        )
        r = QRectF((self.width() - w) / 2, 4 + 1.6 * stretch, w, 34 - 3.2 * stretch)
        active = self.clock.state() == QAbstractAnimation.Running
        t = self.clock.currentValue() if active else 0
        p.setPen(QPen(QColor("#384f60" if dark() else "#223848"), 1))
        p.setBrush(gradient(r, "#213945", "#12212f"))
        p.drawRoundedRect(r, 17, 17)
        if active:
            edge(p, r, t, 17)
        center = QPointF(r.left() + min(w / 2, 22), r.center().y())
        if self.activity or self.online is None:
            droplets(p, center, 3.4 * (1 - cos(2 * pi * t)), 3.65, QColor("#65efdb"))
        else:
            c = "#5ef0bc" if self.online else "#ffbb71"
            p.setPen(Qt.NoPen)
            p.setBrush(tint(c, 0.16))
            p.drawEllipse(center, 8, 8)
            p.setBrush(QColor(c))
            p.drawEllipse(center, 4, 4)
        if w > 56:
            p.setPen(QColor("#f2f9ff"))
            p.setClipRect(r.adjusted(37, 0, -9, 0))
            available = int(self.target_width() - 51)
            text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, available)
            if w < self.target_width():
                p.setOpacity(max(0, (w - 56) / max(1, self.target_width() - 56)))
            p.drawText(
                QRectF(r.left() + 39, 4, available + 3, 34), Qt.AlignVCenter | Qt.AlignLeft, text
            )
        p.end()


class Deck(QFrame):
    """Stacked surfaces share one layout. Only actionable cards lift on hover."""

    activated = Signal()

    def __init__(self):
        super().__init__()
        self.clickable = False
        self.lift = tween(self, self.advance, 175)
        self.lift.setEasingCurve(QEasingCurve.OutCubic)
        self.setMinimumHeight(68)

    def advance(self, _):
        self.update()

    def action(self, name, callback):
        self.clickable = True
        self.setAccessibleName(name)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.activated.connect(callback)

    def enterEvent(self, event):
        super().enterEvent(event)
        if self.clickable and enabled():
            self.lift.setDirection(QAbstractAnimation.Forward)
            self.lift.start()
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self.clickable and enabled():
            self.lift.setDirection(QAbstractAnimation.Backward)
            self.lift.start()
        self.update()

    def mouseReleaseEvent(self, event):
        if self.clickable and event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.activated.emit()
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if self.clickable and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.activated.emit()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.6, 2, -0.6, -6)
        emphasis = (
            self.lift.currentValue() if enabled() else float(self.underMouse() and self.clickable)
        )
        accent = "#53dfc2" if dark() else "#008979"
        p.setPen(Qt.NoPen)
        for inset, dy, alpha in ((13, 5, 0.06), (6, 2.5, 0.1)):
            p.setBrush(tint("#75b9df" if dark() else "#437599", alpha + emphasis * 0.05))
            p.drawRoundedRect(r.adjusted(inset, 0, -inset, dy), 13, 13)
        r.translate(0, -1.3 * emphasis)
        p.setBrush(self.palette().base())
        p.setPen(QPen(QColor("#314553" if dark() else "#dce7ed"), 1))
        p.drawRoundedRect(r, 13, 13)
        if self.hasFocus() or emphasis:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(tint(accent, 1 if self.hasFocus() else 0.65 * emphasis), 1.35))
            p.drawRoundedRect(r, 13, 13)
        p.end()


class Bridge(QWidget):
    """Draw the desktop, notebook and their live connection without external assets."""

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(58)
        self.setMaximumHeight(126)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.online = None
        self.busy = False
        self.verified = False
        self.clock = tween(self, self.advance, 2100, repeat=True)

    def advance(self, _):
        self.update()

    def set_verified(self, value):
        self.verified = bool(value)
        self.state(self.online, self.busy)

    def state(self, online, busy=False):
        self.online, self.busy = online, busy
        if online is not True or busy:
            self.verified = False
        self.setAccessibleName(
            "正在核对" if busy else "正在连接" if online is None else "另一台设备离线"
            if not online else "所选范围已对齐" if self.verified else "两台设备在线"
        )
        if self.isVisible() and enabled() and (busy or online is None):
            self.clock.start()
        else:
            self.clock.stop()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.state(self.online, self.busy)

    def hideEvent(self, event):
        self.clock.stop()
        super().hideEvent(event)

    @staticmethod
    def device(p, x, y, laptop):
        p.save()
        p.translate(x, y)
        blue = ("#5378ed", "#83dcff") if laptop else ("#00a897", "#72f0ce")
        outline = "#83a1b7" if dark() else "#45617a"
        p.setPen(Qt.NoPen)
        p.setBrush(tint(blue[0], 0.10))
        p.drawEllipse(QPointF(0, 1), 45, 40)
        p.setBrush(tint(blue[0], 0.10))
        p.drawEllipse(QPointF(0, 24), 36, 5)
        p.setPen(QPen(QColor(outline), 2, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(QColor("#182e3d" if dark() else "#ffffff"))
        screen = QRectF(-25, -17, 50, 34) if laptop else QRectF(-29, -23, 58, 37)
        p.drawRoundedRect(screen, 5, 5)
        if laptop:
            p.drawLine(-30, 20, 30, 20)
            p.drawLine(-27, 22, 27, 22)
        else:
            p.drawLine(0, 14, 0, 22)
            p.drawLine(-12, 22, 12, 22)
        screen.adjust(3.5, 3.5, -3.5, -3.5)
        p.setPen(Qt.NoPen)
        p.setBrush(gradient(screen, *blue))
        p.drawRoundedRect(screen, 2, 2)
        p.setPen(QPen(tint("#ffffff", 0.85), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.translate(screen.center())
        for _ in range(2):
            p.drawLine(-7, -3, 7, -3)
            p.drawLine(7, -3, 4, -6)
            p.rotate(180)
        p.restore()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.translate(w / 2, h / 2)
        s = min(w / 410, h / 87, 1.26)
        p.scale(s, s)
        animated = self.clock.state() == QAbstractAnimation.Running
        t = self.clock.currentValue() if animated else 0
        for j in range(-3, 4):
            path = QPainterPath(QPointF(-108, 0))
            wave = j * 10 + 5 * sin(t * 2 * pi + j)
            path.cubicTo(-60, wave, -40, wave, 0, 0)
            path.cubicTo(40, -wave, 60, -wave, 108, 0)
            line = QLinearGradient(-112, 0, 112, 0)
            alpha = 0.56 - abs(j) * 0.115
            line.setColorAt(0, tint("#08b59a", alpha))
            line.setColorAt(1, tint("#5599f2", alpha))
            pen = QPen(line, 1.3)
            if self.online is False:
                pen.setStyle(Qt.DotLine)
                p.setOpacity(0.42)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            if animated and j in (-2, 1):
                p.setBrush(QColor("#00b69e" if j == 1 else "#5698f8"))
                p.setPen(Qt.NoPen)
                p.drawEllipse(path.pointAtPercent(t if j == 1 else 1 - t), 2.7, 2.7)
        p.setOpacity(1)
        self.device(p, -146, 0, False)
        self.device(p, 146, 0, True)
        p.setPen(Qt.NoPen)
        p.setBrush(self.palette().base())
        p.drawEllipse(QPointF(), 19, 19)
        p.setBrush(tint("#7a9bb0" if self.online is False else "#15c3a6", 0.13))
        p.drawEllipse(QPointF(), 17, 17)
        if self.online is False:
            p.setPen(QPen(QColor("#d88837"), 2, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(-6, 6, 6, -6)
        elif self.busy or self.online is None:
            droplets(p, QPointF(), 4.3 * (1 - cos(2 * pi * t)), 4.6, QColor("#0cbeaa"))
        elif not self.verified:
            p.setBrush(QColor("#0fa68e"))
            p.drawEllipse(QPointF(), 5, 5)
        else:
            p.setPen(QPen(QColor("#13b092"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawLine(-7, 0, -2, 5)
            p.drawLine(-2, 5, 7, -5)
        p.end()
