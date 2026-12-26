"""Interruptible Qt transitions. No animation is on the critical path of an action."""

from math import cos, pi, sin

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPointF,
    QRectF,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QProgressBar,
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QStylePainter,
    QTabBar,
    QTabWidget,
    QWidget,
)


def enabled():
    return not QApplication.instance().property("reduceMotion")


def tint(color, alpha):
    value = QColor(color)
    value.setAlphaF(max(0.0, min(1.0, alpha)))
    return value


def tween(owner, frame, duration, *, repeat=False):
    animation = QVariantAnimation(owner)
    animation.setStartValue(0.0)
    animation.setEndValue(1.0)
    animation.setDuration(duration)
    animation.setLoopCount(-1 if repeat else 1)
    animation.valueChanged.connect(frame)
    return animation


def edge(painter, rect, phase, radius, strength=1.0):
    """A pair of highlights follows the edge, never covering the button text."""
    ring = QConicalGradient(rect.center(), -360 * phase)
    for at, color, amount in (
        (0.0, "#53eacc", 0),
        (0.12, "#53eacc", 0.85),
        (0.16, "#f6ffff", 1),
        (0.24, "#7ec8ff", 0),
        (0.58, "#7ec8ff", 0),
        (0.67, "#91bbff", 0.85),
        (0.85, "#99b7ff", 0),
        (1.0, "#53eacc", 0),
    ):
        ring.setColorAt(at, tint(color, amount * strength))
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(ring, 1.65))
    painter.drawRoundedRect(rect, radius, radius)


class Emblem(QLabel):
    """The top-level dialog glyph settles in once without animating the form."""

    def __init__(self):
        super().__init__()
        self.played = False
        self.entry = tween(self, self.advance, 380)
        self.entry.setEasingCurve(QEasingCurve.OutBack)

    def advance(self, _):
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.played and enabled():
            self.entry.start()
        self.played = True

    def paintEvent(self, event):
        if self.entry.state() != QVariantAnimation.Running:
            return super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        img = self.pixmap()
        t = self.entry.currentValue()
        p.translate(self.width() / 2, self.height() / 2)
        p.rotate(-14 * (1 - t))
        scale = 0.56 + t * 0.44
        p.scale(scale, scale)
        p.drawPixmap(
            -img.deviceIndependentSize().width() / 2, -img.deviceIndependentSize().height() / 2, img
        )
        p.end()


class ActionButton(QPushButton):
    """Animate the painted face only. The hit target and focus never move."""

    def __init__(self, text):
        super().__init__(text)
        self.spring = tween(self, self.update_face, 310)
        self.glint = tween(self, self.update_face, 820)
        self.released.connect(self.rebound)

    def update_face(self, _):
        self.update()

    def enterEvent(self, event):
        super().enterEvent(event)
        if enabled() and self.isEnabled() and self.objectName() == "primary":
            self.glint.start()

    def rebound(self):
        if enabled() and self.isVisible() and self.isEnabled():
            self.spring.stop()
            self.spring.start()

    def paintEvent(self, event):
        if not (
            enabled()
            and self.isEnabled()
            and (
                self.isDown()
                or self.spring.state() == QVariantAnimation.Running
                or self.glint.state() == QVariantAnimation.Running
            )
        ):
            return super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        p = QStylePainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = self.spring.currentValue()
        offset = (
            1
            if self.isDown()
            else (1 - t) ** 3 * cos(3 * pi * t)
            if self.spring.state() == QVariantAnimation.Running
            else 0
        )
        p.translate(self.rect().center())
        p.scale(1 - 0.032 * offset, 1 - 0.09 * offset)
        p.translate(-self.rect().center())
        p.drawControl(QStyle.CE_PushButton, option)
        g = self.glint.currentValue()
        if self.objectName() == "primary" and 0 < g < 1:
            edge(p, QRectF(self.rect()).adjusted(1, 1, -1, -1), g, 9, sin(g * pi))
        p.end()


class FlowBar(QProgressBar):
    """Use one local clock while busy. Determinate progress tracks actual bytes."""

    def __init__(self):
        super().__init__()
        self.clock = tween(self, self.advance, 1450, repeat=True)

    def advance(self, _):
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if enabled():
            self.clock.start()

    def hideEvent(self, event):
        self.clock.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        radius = r.height() / 2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#34495b" if QApplication.instance().property("twDark") else "#dfece9"))
        p.drawRoundedRect(r, radius, radius)
        t = self.clock.currentValue() if enabled() else 0.5
        if self.maximum() == self.minimum():
            x = (t * 1.6 - 0.3) * r.width()
            length = 0.32 * r.width()
        else:
            progress = max(0, (self.value() - self.minimum()) / (self.maximum() - self.minimum()))
            r.setWidth(progress * r.width())
            x, length = t * r.width(), max(18, r.width() / 3)
        grad = QLinearGradient(x - length, 0, x + length, 0)
        base = "#34495b" if QApplication.instance().property("twDark") else "#dfece9"
        end = base if self.maximum() == self.minimum() else "#079687"
        for stop, color in (
            (0, end),
            (0.35, "#24baa4"),
            (0.52, "#72e5d0"),
            (0.7, "#459ded"),
            (1, end),
        ):
            grad.setColorAt(stop, QColor(color))
        p.setBrush(grad)
        p.drawRoundedRect(r, radius, radius)
        p.end()


class Dissolve(QWidget):
    """A small burst of points anchored to the completed control."""

    def __init__(self, source):
        root = source.window()
        super().__init__(root)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        middle = source.mapTo(root, source.rect().center())
        self.setGeometry(middle.x() - 99, middle.y() - 50, 198, 100)
        self.fade = tween(self, self.advance, 530)
        self.fade.finished.connect(self.hide)
        self.fade.finished.connect(self.deleteLater)
        self.show()
        self.fade.start()

    def advance(self, _):
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        t = self.fade.currentValue()
        for i in range(32):
            a = i * 2.4
            f = min(1.0, t * (1.02 + 0.09 * (i % 4)))
            radius = 14 + (1 - (1 - f) ** 3) * (16 + (i * 11 % 16))
            x, y = 99 + 2.1 * radius * cos(a), 50 + radius * sin(a) - 5 * f
            p.setBrush(tint(("#00b49b", "#5c9aea", "#21ceb8")[i % 3], (1 - f * f) * 0.9))
            s = (1 - f) * (1.5 + i % 3 * 0.6)
            p.drawEllipse(QPointF(x, y), s, s)
        p.end()


def dissolve(source):
    if enabled() and source.isVisible() and not source.window().isMinimized():
        Dissolve(source)


class Transition(QWidget):
    """Short-lived in-memory layers. Input, hiding or resizing removes them immediately."""

    def __init__(self, host, pixmap, mode, reverse=False):
        super().__init__(host)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_OpaquePaintEvent, mode == "fold")
        self.setGeometry(host.rect())
        self.mode, self.reverse, self.pixmap = mode, reverse, pixmap
        self.time = tween(self, self.advance, 390 if mode == "mirror" else 220)
        self.time.finished.connect(self.finish)
        self.time.setEasingCurve(
            QEasingCurve.InOutCubic if mode == "mirror" else QEasingCurve.OutCubic
        )
        QApplication.instance().installEventFilter(self)
        self.show()
        self.time.start()

    @classmethod
    def capture(cls, host):
        for layer in host.findChildren(cls):
            layer.finish()
        if enabled() and host.isVisible() and not host.window().isMinimized():
            # Limit raster work on very large, high-DPI desktops.
            if host.width() * host.height() * host.devicePixelRatioF() ** 2 <= 9_000_000:
                return host.grab()
        return None

    def advance(self, _):
        self.update()

    def finish(self):
        QApplication.instance().removeEventFilter(self)
        self.time.stop()
        self.hide()
        self.pixmap = QPixmap()
        self.deleteLater()

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind in (QEvent.MouseButtonPress, QEvent.Wheel, QEvent.KeyPress, QEvent.TouchBegin) or (
            kind in (QEvent.Hide, QEvent.Resize) and obj is self.parentWidget()
        ):
            self.finish()
        return False

    def paintEvent(self, event):
        t = self.time.currentValue()
        p = QPainter(self)
        w, h = self.width(), self.height()
        if self.mode == "mirror":
            # The old surface retreats behind a thin mirrored, illuminated bevel.
            x = int((w + 44) * (t if self.reverse else 1 - t)) - 22
            p.setClipRect(x if self.reverse else 0, 0, w if self.reverse else max(0, x), h)
            p.drawPixmap(0, 0, self.pixmap)
            p.setClipRect(x - 14 if self.reverse else x, 0, 14, h)
            p.setOpacity(0.38)
            p.translate(2 * x, 0)
            p.scale(-1, 1)
            p.drawPixmap(0, 0, self.pixmap)
            p.resetTransform()
            p.setClipping(False)
            p.setOpacity(1)
            sheen = QLinearGradient(x - 20, 0, x + 20, 0)
            for i, alpha in ((0, 0), (0.43, 0.3), (0.5, 0.92), (0.57, 0.3), (1, 0)):
                sheen.setColorAt(i, tint("#b9fff2", alpha))
            p.fillRect(x - 20, 0, 40, h, sheen)
        else:
            p.fillRect(self.rect(), self.palette().window())
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            # Hinge each half of the incoming page toward the same central seam.
            depth = (1 - t) * min(36, h * 0.105)
            mid = w // 2
            for left in (True, False):
                x1, x2 = (0, mid) if left else (mid, w)
                a, b = (0, depth) if left else (depth, 0)
                src = QPolygonF([QPointF(x1, 0), QPointF(x2, 0), QPointF(x2, h), QPointF(x1, h)])
                dst = QPolygonF(
                    [
                        QPointF(x1 + a * 0.45, a),
                        QPointF(x2 + b * 0.45, b),
                        QPointF(x2 + b * 0.45, h - b),
                        QPointF(x1 + a * 0.45, h - a),
                    ]
                )
                transform = QTransform()
                if QTransform.quadToQuad(src, dst, transform):
                    p.save()
                    p.setTransform(transform)
                    p.setClipRect(x1, 0, x2 - x1, h)
                    p.setOpacity(0.67 + 0.33 * t)
                    p.drawPixmap(0, 0, self.pixmap)
                    shade = QLinearGradient(0 if left else w, 0, mid, 0)
                    shade.setColorAt(0, Qt.transparent)
                    shade.setColorAt(1, tint("#122842" if left else "#ffffff", 0.17 * (1 - t)))
                    p.fillRect(x1, 0, x2 - x1, h, shade)
                    p.restore()
        p.end()


class Track(QTabBar):
    def __init__(self):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.setDrawBase(False)
        self.previous = -1
        self.move_line = tween(self, self.advance, 270)
        self.currentChanged.connect(self.navigate)

    def advance(self, _):
        self.update()

    def navigate(self, index):
        self.move_line.stop()
        if enabled() and self.isVisible() and self.previous >= 0:
            self.start_box = self.tabRect(self.previous)
            self.move_line.start()
        self.previous = index

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.currentIndex() < 0:
            return
        r = self.tabRect(self.currentIndex())
        x, y = r.left() + 10, r.right() - 10
        if self.move_line.state() == QVariantAnimation.Running:
            t = self.move_line.currentValue()
            early, late = (1 - t) ** 4, (1 - t) ** 2
            left_speed, right_speed = (late, early) if self.start_box.x() < r.x() else (early, late)
            x += (self.start_box.left() - r.left()) * left_speed
            y += (self.start_box.right() - r.right()) * right_speed
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#5cdec5" if QApplication.instance().property("twDark") else "#008976"))
        p.drawRoundedRect(QRectF(x, self.height() - 3, y - x, 3), 1.5, 1.5)
        p.end()


class MotionTabs(QTabWidget):
    def __init__(self):
        super().__init__()
        self.setTabBar(Track())
        self.currentChanged.connect(self.transition)

    def transition(self, index):
        if index >= 0 and self.isVisible():
            page = self.currentWidget()
            picture = Transition.capture(page)
            if picture is not None:
                Transition(page, picture, "fold")
