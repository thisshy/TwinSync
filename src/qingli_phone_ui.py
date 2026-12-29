"""Manual phone pairing and exchange, owned by the existing QingLi window."""

import ipaddress
import time

import qrcode
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtNetwork import QNetworkInterface
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QMessageBox, QVBoxLayout

import core
from appearance import button, label, mark, panel, recolor_buttons
from qingli_phone import TAILNET, PhoneSession
from qingli_phone_identity import PhoneIdentity
from qingli_phone_store import PhoneStore
from qingli_store import Store

STATUS = {
    "paired": "已配对，正在等待手机同步",
    "read": "手机已核对电脑记录，请在手机查看结果",
    "written": "已接收手机更新",
    "changed": "记录有新变化，请在手机上重新同步",
    "invalid": "记录需要核对，请检查晴历",
    "busy": "晴历正在保存，请稍后重试",
    "expired": "本次连接已关闭",
}


def tailscale_ip():
    for link in QNetworkInterface.allInterfaces():
        if "tailscale" not in link.humanReadableName().casefold():
            continue
        if not link.flags() & QNetworkInterface.InterfaceFlag.IsUp:
            continue
        for entry in link.addressEntries():
            ip = entry.ip().toString()
            if ipaddress.ip_address(ip) in TAILNET:
                return ip
    return None


def qr_image(code, density=1.0):
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    qr.add_data(code, optimize=0)
    qr.make(fit=True)
    rows = qr.get_matrix()
    size = len(rows)
    scale = max(2, round(298 * density / size))
    image = QPixmap(scale * size, scale * size)
    image.fill(Qt.white)
    with QPainter(image) as paint:
        ink = QColor("#092b30")
        for y, row in enumerate(rows):
            for x, black in enumerate(row):
                if black:
                    paint.fillRect(x * scale, y * scale, scale, scale, ink)
    image.setDevicePixelRatio(density)
    return image


class PhoneDialog(QDialog):
    report = Signal(int, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("TwinSync  ·  晴历手机同步")
        self.setMinimumWidth(404)
        self.device = "笔记本" if core.SIDE == "laptop" else "台式机"
        self.identity = self.session = None
        self.generation = 0
        self.changed = False
        self.report.connect(self.event_received)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.setInterval(500)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        header = QHBoxLayout()
        header.addWidget(mark("phone", 0, 40, 22))
        header.addWidget(label("手机同步", "h"), 1)
        self.countdown = label("", "route")
        header.addWidget(self.countdown)
        layout.addLayout(header)
        area, body = panel("panel", 16, 12)
        body.setSpacing(10)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignCenter)
        self.qr.setAccessibleName("本人手机配对码")
        self.badge = mark("calendar", 0, 62, 32)
        self.title = label("", "strong")
        self.help = label("", "sub")
        for widget in (self.qr, self.badge, self.title, self.help):
            body.addWidget(widget, 0, Qt.AlignCenter)
        self.title.setAlignment(Qt.AlignCenter)
        self.help.setAlignment(Qt.AlignCenter)
        layout.addWidget(area)

        self.state = label("", "small")
        self.state.setWordWrap(True)
        self.state.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.state)
        buttons = QHBoxLayout()
        self.unpair = button("解除配对", "", "link")
        self.unpair.clicked.connect(self.forget)
        buttons.addWidget(self.unpair)
        buttons.addStretch()
        self.retry = button("重新连接")
        self.retry.clicked.connect(self.begin)
        buttons.addWidget(self.retry)
        close = button("关闭", "", "primary")
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        for control in (self.unpair, self.retry, close):
            control.setAutoDefault(False)
        recolor_buttons(self)
        self.finished.connect(self.stop)
        self.begin()

    def begin(self):
        self.stop()
        self.qr.clear()
        self.qr.hide()
        self.badge.show()
        self.retry.show()
        self.countdown.setText(self.device)
        self.unpair.hide()
        self.title.setText("连接手机晴历")
        self.state.setText("关闭窗口即停止连接")
        ip = tailscale_ip()
        if not ip:
            self.help.setText("请先连接 Tailscale，再点「重新连接」")
            return
        try:
            self.identity = PhoneIdentity.local()
            self.unpair.setVisible(self.identity.paired)
            generation = self.generation
            self.session = PhoneSession(
                self.identity,
                PhoneStore(Store.local().root),
                lambda status: self.report.emit(generation, status),
            )
            self.session.start(self.device, ip)
        except Exception:
            self.stop()
            self.help.setText("暂时无法连接，请检查 Tailscale 和本机授权")
            return
        self.retry.hide()
        if self.session.code:
            self.badge.hide()
            self.qr.setPixmap(qr_image(self.session.code, self.devicePixelRatioF()))
            self.qr.show()
            self.title.setText("用手机晴历扫码")
            self.help.setText("设置 → TwinSync 同步 → 扫码配对")
            self.state.setText("仅限本人扫码，关闭窗口后配对码失效")
        else:
            self.ready()
        self.tick()
        self.timer.start()
        self.adjustSize()

    def ready(self):
        self.qr.clear()
        self.qr.hide()
        self.badge.show()
        self.unpair.show()
        self.title.setText(f"已配对  ·  {self.device}")
        self.help.setText(f"在手机晴历的「TwinSync 同步」里\n点「{self.device}」旁的「立即同步」")
        self.state.setText("仅本次窗口有效，关闭即停止连接")
        self.adjustSize()

    def event_received(self, generation, event):
        if generation != self.generation:
            return
        if event == "written":
            self.changed = True
        if event == "paired":
            self.ready()
        if event == "expired":
            self.stop()
            self.qr.clear()
            self.qr.hide()
            self.badge.show()
            self.retry.show()
            self.countdown.setText("已关闭")
            self.title.setText("本次连接已结束")
            self.help.setText("需要继续同步时，请点「重新连接」")
            self.adjustSize()
        self.state.setText(STATUS[event])

    def tick(self):
        if not self.session:
            return
        left = max(0, int(self.session.deadline - time.monotonic() + 0.99))
        self.countdown.setText(f"Tailscale  ·  {left // 60}:{left % 60:02}")

    def stop(self):
        self.timer.stop()
        self.generation += 1
        if self.session is not None:
            self.session.close()
            self.session = None
        self.qr.clear()

    def forget(self):
        if (
            QMessageBox.question(
                self,
                "解除手机配对",
                "解除后需重新扫码，两端的日历记录会保留。",
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            != QMessageBox.Yes
        ):
            return
        self.stop()
        try:
            self.identity.forget()
        except Exception:
            self.state.setText("未能修改本机授权，请重试")
            return
        self.begin()
