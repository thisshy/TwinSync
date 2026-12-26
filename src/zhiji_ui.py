"""Manual Zhiji preview. Only an explicit conflict review requests private text."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QPlainTextEdit,
    QProgressBar,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import zhiji_sync as zj
from appearance import button, label, mark, panel, recolor_buttons, tone
from cx_dialog import Work
from sync import LABEL

SIDES = ("desktop", "laptop")
CATEGORIES = ("对话", "洞察与回顾", "回答与反馈", "记忆与归属", "偏好设置")


class ReviewDialog(QDialog):
    def __init__(self, parent, conflicts, details):
        super().__init__(parent)
        self.setWindowTitle("知己  ·  核对冲突")
        self.resize(720, min(580, 145 + 225 * len(conflicts)))
        self.setStyleSheet(
            "QRadioButton::indicator {width:12px;height:12px;border-radius:7px;"
            f"border:1px solid #{tone(4)[0]}}}"
            f"QRadioButton::indicator:checked {{background:#{tone(0)[0]}}}"
            f"QRadioButton:checked {{color:#{tone(0)[0]};font-weight:600}}"
        )
        self.groups = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.addWidget(label("两端都修改了同一项，请逐项选择要保留的版本。", "strong"))
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 6, 8, 6)
        for i, (key, kind) in enumerate(conflicts.items(), 1):
            card, stack = panel("card", 12, 6)
            rows.addWidget(card)
            stack.addWidget(label(f"{i}   {kind}", "strong"))
            versions = QHBoxLayout()
            stack.addLayout(versions)
            group = QButtonGroup(self)
            self.groups[key] = group
            for idx, side in enumerate(SIDES):
                col = QVBoxLayout()
                versions.addLayout(col, 1)
                pick = QRadioButton("保留" + LABEL[side] + "版本")
                group.addButton(pick, idx)
                col.addWidget(pick)
                text = QPlainTextEdit()
                text.setReadOnly(True)
                text.setMinimumHeight(130)
                text.setPlainText(details[side][key])
                col.addWidget(text)
            group.idToggled.connect(self.update_button)
        area.setWidget(body)
        layout.addWidget(area, 1)
        actions = QHBoxLayout()
        actions.addWidget(label("返回后点击「同步知己」才会写入。", "small"))
        actions.addStretch()
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.accept_btn = button("确认选择", "check", "primary")
        self.accept_btn.setEnabled(False)
        self.accept_btn.clicked.connect(self.accept)
        actions.addWidget(self.accept_btn)
        layout.addLayout(actions)
        recolor_buttons(self)

    def update_button(self):
        self.accept_btn.setEnabled(all(group.checkedId() >= 0 for group in self.groups.values()))

    def choices(self):
        return {
            key: SIDES[group.checkedId()]
            for key, group in self.groups.items()
            if group.checkedId() >= 0
        }


class ZhijiDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("TwinSync  ·  知己同步")
        self.setMinimumWidth(510)
        self.resize(568, 387)
        self.work = self.plan = None
        self.choices = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        head = QHBoxLayout()
        head.addWidget(mark("chat", 0, 40, 22))
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(label("知己同步", "h"))
        heading.addWidget(label("手动合并两端记录，无需退出知己", "small"))
        head.addLayout(heading, 1)
        self.route = label("", "small")
        head.addWidget(self.route)
        layout.addLayout(head)

        devices = QHBoxLayout()
        devices.setSpacing(12)
        self.cards = {}
        for side in SIDES:
            card, body = panel("card", 14, 7)
            line = QHBoxLayout()
            line.addWidget(mark(side, int(side == "laptop"), 28, 17))
            line.addWidget(label(LABEL[side], "strong"), 1)
            body.addLayout(line)
            status = label("", "sub")
            status.setWordWrap(True)
            body.addWidget(status)
            self.cards[side] = status
            devices.addWidget(card, 1)
        layout.addLayout(devices)
        categories, row = panel("stripe", 12, 10, False)
        self.counters = {}
        for name in CATEGORIES:
            col = QVBoxLayout()
            col.setSpacing(4)
            col.addWidget(label(name, "small"), 0, Qt.AlignHCenter)
            self.counters[name] = label("—", "strong")
            col.addWidget(self.counters[name], 0, Qt.AlignHCenter)
            row.addLayout(col, 1)
        layout.addWidget(categories)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedHeight(3)
        self.bar.setTextVisible(False)
        layout.addWidget(self.bar)
        self.status = label("", "strong")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        note = label("自动扫描、一键同步和切换设备都不会同步知己。", "small")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        actions = QHBoxLayout()
        self.check = button("重新检查", "scan")
        self.check.clicked.connect(self.preview)
        self.dismiss = button("关闭")
        self.dismiss.clicked.connect(self.reject)
        self.review = button("核对冲突", "alert")
        self.review.clicked.connect(self.compare)
        self.review.hide()
        self.go = button("同步知己", "sync", "primary")
        self.go.clicked.connect(self.apply)
        self.go.setEnabled(False)
        for control in (self.check, self.dismiss, self.review, self.go):
            control.setAutoDefault(False)
            actions.addWidget(control)
        actions.insertStretch(1)
        layout.addLayout(actions)
        recolor_buttons(self)

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():
            self.preview()

    def reset(self, message):
        self.plan = None
        self.choices = {}
        self.review.hide()
        self.go.setEnabled(False)
        for card in self.cards.values():
            card.setText(message)
        for counter in self.counters.values():
            counter.setText("—")

    def preview(self):
        if not self.work:
            self.reset("正在检查…")
            self.run(zj.preview)

    def compare(self):
        if not self.work and self.plan and self.review.isEnabled():
            self.run(lambda session, _: zj.details(session, self.plan), compare=True)

    def apply(self):
        if not self.work and self.plan and self.go.isEnabled():
            self.run(lambda session, _: zj.apply(session, self.plan, self.choices))

    def run(self, action, compare=False):
        self.comparing = compare
        for control in (self.check, self.dismiss, self.review, self.go):
            control.setEnabled(False)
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
        data, error = result
        if error or not data:
            self.reset("待重新检查")
            self.route.clear()
            self.status.setText(error or "未能检查知己，请重试。")
            return
        if self.comparing:
            dialog = ReviewDialog(self, self.plan["conflicts"], data)
            if dialog.exec():
                self.choices = dialog.choices()
            dialog.deleteLater()
        else:
            self.plan = data
            self.choices = {}
        plan = self.plan
        self.route.setText(plan["route"] or "仅本机")
        pending = plan["pending"]
        if plan["issues"] or any(side not in pending for side in SIDES):
            self.reset("待重新检查")
            for side, issue in plan["issues"].items():
                self.cards[side].setText(issue)
            self.status.setText("暂时无法比较两端记录，请重新检查。")
            return
        conflicts = plan["conflicts"]
        for side, card in self.cards.items():
            count = pending[side]
            if conflicts:
                card.setText(f"待接收 {count} 项更新（不含冲突）" if count else "仅需核对冲突")
            else:
                card.setText(f"待接收 {count} 项更新" if count else "无需接收更新")
        for name, counter in self.counters.items():
            count = plan["counts"].get(name, 0)
            counter.setText(f"{count} 项更新" if count or conflicts else "已一致")
        self.review.setVisible(bool(conflicts))
        self.review.setEnabled(bool(conflicts))
        ready = self.choices.keys() == conflicts.keys()
        self.go.setEnabled(ready and (bool(conflicts) or any(pending.values())))
        if not ready:
            text = f"有 {len(conflicts)} 处冲突，请先核对并选择要保留的版本。"
        elif self.choices:
            text = "已选好保留版本，点击「同步知己」确认写入。"
        elif any(pending.values()):
            text = "点击「同步知己」合并两端的更新。"
        elif "completed" in plan:
            text = f"已合并 {plan['completed']} 项更新，两端记录已一致。"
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
