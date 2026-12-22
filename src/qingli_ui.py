"""Manual-only QingLi dialog. Keep personal dates out of the UI and journal."""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QProgressBar, QVBoxLayout

import qingli_sync as calendar
from appearance import button, label, mark, panel, recolor_buttons
from cx_dialog import Work
from sync import LABEL


class QingLiDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("TwinSync  ·  晴历同步")
        self.setMinimumWidth(510)
        self.resize(560, 318)
        self.work = self.plan = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)

        head = QHBoxLayout()
        head.addWidget(mark("calendar", 0, 40, 22))
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(label("晴历同步", "h"))
        heading.addWidget(label("仅手动合并周期记录和预测历史", "small"))
        head.addLayout(heading, 1)
        self.route = label("检查连接中", "small")
        head.addWidget(self.route)
        layout.addLayout(head)

        devices = QHBoxLayout()
        devices.setSpacing(12)
        self.cards = {}
        for side in calendar.SIDES:
            card, body = panel("card", 14, 7)
            line = QHBoxLayout()
            line.addWidget(mark(side, int(side == "laptop"), 28, 17))
            line.addWidget(label(LABEL[side], "strong"), 1)
            body.addLayout(line)
            status = label("正在检查…", "sub")
            status.setWordWrap(True)
            status.setMinimumHeight(status.fontMetrics().lineSpacing() * 2 + 3)
            body.addWidget(status)
            self.cards[side] = status
            devices.addWidget(card, 1)
        layout.addLayout(devices)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedHeight(3)
        self.bar.setTextVisible(False)
        layout.addWidget(self.bar)
        self.status = label("", "strong")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        note = label("包含修改和删除。日程、照片、天气及个人设置只留在本机。", "small")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        actions = QHBoxLayout()
        self.check = button("重新检查", "scan")
        self.check.clicked.connect(self.preview)
        self.dismiss = button("关闭")
        self.dismiss.clicked.connect(self.reject)
        self.go = button("同步晴历", "sync", "primary")
        self.go.clicked.connect(self.apply)
        for control in (self.check, self.dismiss, self.go):
            control.setAutoDefault(False)
        actions.addWidget(self.check)
        actions.addStretch()
        actions.addWidget(self.dismiss)
        actions.addWidget(self.go)
        layout.addLayout(actions)
        self.go.setEnabled(False)
        recolor_buttons(self)
        QTimer.singleShot(0, self, self.preview)

    def preview(self):
        if not self.work:
            self.plan = None
            for status in self.cards.values():
                status.setText("正在检查…")
            self.run(calendar.preview)

    def apply(self):
        plan = self.plan
        if not self.work and plan and any(plan["pending"].values()):
            self.run(lambda session, _: calendar.apply(session, plan))

    def run(self, action):
        self.go.setEnabled(False)
        self.check.setEnabled(False)
        self.dismiss.setEnabled(False)
        self.bar.show()
        self.route.setText("检查连接中")
        self.status.setText("正在连接另一台电脑…")
        self.work = Work(action)
        self.work.note.connect(self.status.setText)
        self.work.result.connect(self.show_result)
        self.work.start()

    def show_result(self, result):
        self.work.wait()
        self.work.deleteLater()
        self.work = None
        self.bar.hide()
        self.check.setEnabled(True)
        self.dismiss.setEnabled(True)
        self.plan, error = result
        if error or not self.plan:
            self.route.clear()
            for card in self.cards.values():
                card.setText("待重新检查")
            self.status.setText(error or "未能检查晴历，请重试")
            return
        plan = self.plan
        self.route.setText(plan["route"] or "仅本机")
        for side, card in self.cards.items():
            view = plan["views"][side]
            count = plan["pending"].get(side)
            if "issue" in view:
                card.setText(view["issue"])
            elif count is None:
                card.setText("已就绪")
            elif count:
                card.setText(f"待接收 {count} 项更新")
            else:
                card.setText("无需接收更新")
        if not plan["pending"]:
            text = "两台电脑都就绪后，请重新检查。"
        elif "completed" in plan:
            text = f"已合并 {plan['completed']} 项更新，两端一致。"
            if plan.get("conflict"):
                text += "有不同版本，请在晴历中核对。"
        elif any(plan["pending"].values()):
            text = "两端各自的修改都会保留，冲突可在晴历中核对。"
            self.go.setEnabled(True)
        else:
            text = "两端记录已一致。"
        self.status.setText(text)

    def reject(self):
        if not self.work:
            super().reject()

    def closeEvent(self, event):
        if self.work:
            event.ignore()
        else:
            super().closeEvent(event)
