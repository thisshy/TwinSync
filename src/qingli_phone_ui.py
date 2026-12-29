"""Short-lived phone access inside the existing manual calendar window."""

import ipaddress
import time

from PySide6.QtCore import QTimer, Signal
from PySide6.QtNetwork import QNetworkInterface
from PySide6.QtWidgets import QHBoxLayout, QInputDialog, QMenu, QMessageBox, QWidget

from appearance import button, label, mark
from qingli_phone import PhoneSession
from qingli_phone_identity import TAILNET, PhoneIdentity, android_nodes
from qingli_phone_store import PhoneStore
from qingli_store import Store

STATUS = {
    "read": "已连接手机，请在手机查看结果",
    "written": "已收到手机更新",
    "changed": "记录有变化，请在手机上再试一次",
    "invalid": "记录需要核对，请检查晴历",
    "busy": "晴历正在保存，请稍后重试",
    "denied": "身份不匹配，请核对手机授权",
    "expired": "连接已关闭",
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


class PhonePanel(QWidget):
    report = Signal(int, str)
    written = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.session = None
        self.generation = 0
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.tick)
        self.report.connect(self.event_received)
        bar = QHBoxLayout(self)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.addWidget(mark("phone", 0, 28, 17))
        bar.addWidget(label("手机同步", "strong"))
        self.state = label("未开启", "sub")
        self.state.setWordWrap(True)
        bar.addWidget(self.state, 1)
        self.countdown = label("", "small")
        bar.addWidget(self.countdown)
        self.toggle = button("开启")
        self.toggle.setAutoDefault(False)
        self.toggle.clicked.connect(self.switch)
        bar.addWidget(self.toggle)
        self.manage = button("管理")
        self.manage.setAutoDefault(False)
        self.manage.clicked.connect(self.options)
        bar.addWidget(self.manage)

    def switch(self):
        if self.session is not None:
            self.stop()
        elif self.toggle.text() == "选择手机":
            self.choose()
        else:
            self.begin()

    def begin(self):
        self.stop()
        if not self.isVisible():
            return
        try:
            identity = PhoneIdentity.local(create=False)
            if identity is None or not identity.device:
                self.state.setText("尚未授权手机")
                self.toggle.setText("选择手机")
                self.manage.hide()
                return
            self.manage.show()
            ip = tailscale_ip()
            if not ip:
                self.state.setText("连接 Tailscale 后点「开启」")
                return
            generation = self.generation
            self.session = PhoneSession(
                identity,
                PhoneStore(Store.local().root),
                lambda status: self.report.emit(generation, status),
            )
            self.session.start(ip)
        except Exception:
            self.stop()
            self.state.setText("暂时无法连接，请检查 Tailscale")
            return
        self.toggle.setText("暂停")
        self.state.setText("等待手机点「立即同步」")
        self.tick()
        self.timer.start()

    def event_received(self, generation, event):
        # A completed write still invalidates a PC preview after pausing.
        if event == "written":
            self.written.emit()
        if generation != self.generation:
            return
        if event == "expired":
            self.stop()
        self.state.setText(STATUS[event])

    def tick(self):
        if self.session:
            left = max(0, int(self.session.deadline - time.monotonic() + 0.99))
            self.countdown.setText(f"{left // 60}:{left % 60:02}")

    def stop(self):
        self.timer.stop()
        self.generation += 1
        if self.session is not None:
            self.session.close()
            self.session = None
        self.state.setText("连接已关闭")
        self.countdown.clear()
        self.toggle.setText("开启")

    def choose(self):
        try:
            devices = android_nodes()
            if not devices:
                self.state.setText("Tailscale 中没有同账号的安卓手机")
                return
            items = [f"{d['name']}  ·  {d['address']}" for d in devices]
            chosen, ok = QInputDialog.getItem(
                self, "手机授权", "只允许本人手机同步", items, 0, False
            )
            if ok:
                self.stop()
                PhoneIdentity.local().select(devices[items.index(chosen)])
                self.begin()
        except Exception:
            self.state.setText("请检查 Tailscale 和本机授权")

    def options(self):
        try:
            identity = PhoneIdentity.local(create=False)
            if not identity or not identity.device:
                self.choose()
                return
            menu = QMenu(self)
            menu.addAction(identity.device["name"]).setEnabled(False)
            menu.addSeparator()
            change = menu.addAction("更换手机")
            reset = menu.addAction("重置应用授权")
            forget = menu.addAction("移除手机")
            action = menu.exec(self.manage.mapToGlobal(self.manage.rect().bottomLeft()))
            menu.deleteLater()
            if action == change:
                self.choose()
                return
            if action not in (reset, forget):
                return
            note = (
                "手机重装晴历后，下次同步时会重新验证。"
                if action == reset
                else "停止允许这台手机同步。"
            )
            if (
                QMessageBox.question(
                    self,
                    action.text(),
                    note + "已有日历记录会保留。",
                    QMessageBox.Yes | QMessageBox.Cancel,
                    QMessageBox.Cancel,
                )
                == QMessageBox.Yes
            ):
                self.stop()
                identity.select(identity.device if action == reset else None)
                self.begin()
        except Exception:
            self.state.setText("未能修改本机授权，请重试")
