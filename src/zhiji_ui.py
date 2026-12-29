"""The direction is chosen explicitly for every manual Zhiji transfer."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QVBoxLayout

import zhiji_sync as zj
from appearance import button, label, mark, panel, recolor_buttons, tone
from cx_dialog import Work
from motion import FlowBar, dissolve
from sync import LABEL
from zhiji_store import SIDES


class OverwriteDialog(QDialog):
    def __init__(self, parent, source, summary, empty_source):
        super().__init__(parent)
        target = LABEL[zj.PEER[source]]
        self.setWindowTitle("知己 · 确认单向同步")
        self.setMinimumWidth(442)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        layout.addWidget(label(zj.DIRECTION[source], "h"))
        layout.addWidget(label(f"以{LABEL[source]}为准，以下变化只发生在{target}。", "sub"))
        frame, body = panel("panel", 14, 8)
        table = QGridLayout()
        table.setHorizontalSpacing(24)
        table.setVerticalSpacing(9)
        table.setColumnStretch(0, 1)
        body.addLayout(table)
        layout.addWidget(frame)
        for col, title in enumerate(("知己数据", "新增", "改写", "移除")):
            table.addWidget(label(title, "small"), 0, col, Qt.AlignRight if col else Qt.AlignLeft)
        row = 1
        for name, values in summary["counts"].items():
            if not any(values):
                continue
            table.addWidget(label(name), row, 0)
            for col, count in enumerate(values, 1):
                cell = label(str(count) if count else "—", "strong" if count else "small")
                if col == 3 and count:
                    cell.setStyleSheet(f"color:#{tone(5)[0]}")
                table.addWidget(cell, row, col, Qt.AlignRight)
            row += 1
        if summary["markers"]:
            body.addWidget(label(f"另有 {summary['markers']} 项删除标记需对齐。", "small"))
        _, changed, removed = summary["totals"]
        clearing = empty_source and removed > 0
        if changed or removed:
            warning = f"{target}将改写 {changed} 项、移除 {removed} 项，无法撤销。"
            if clearing:
                warning = (
                    f"{LABEL[source]}没有记录，将清空{target}全部 {removed} 项知己记录，无法撤销。"
                )
            notice = label(warning)
            notice.setWordWrap(True)
            color, bg = tone(5)
            notice.setStyleSheet(f"color:#{color};background:#{bg};padding:10px;border-radius:8px")
            layout.addWidget(notice)
        layout.addWidget(label("不改动 Codex 原始聊天、手机授权和本机设置。", "small"))
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        cancel.setDefault(True)
        actions.addWidget(cancel)
        if clearing:
            confirm = button(f"清空{target}的 {removed} 项知己记录", "", "danger")
        else:
            confirm = button("确认覆盖" + target, "", "primary")
        confirm.setAutoDefault(False)
        confirm.clicked.connect(self.accept)
        actions.addWidget(confirm)
        layout.addLayout(actions)
        cancel.setFocus()
        recolor_buttons(self)


def confirm_overwrite(parent, source, plan):
    dialog = OverwriteDialog(
        parent, source, plan["directions"][source], not plan["views"][source]["groups"]
    )
    try:
        return dialog.exec() == QDialog.Accepted
    finally:
        dialog.deleteLater()


class ZhijiDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("TwinSync  ·  知己同步")
        self.setMinimumWidth(552)
        self.resize(604, 416)
        self.work = self.plan = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        head = QHBoxLayout()
        head.addWidget(mark("chat", 2, 40, 22))
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(label("知己单向同步", "h"))
        heading.addWidget(label("先预览目标端的变化，确认后才会覆盖。", "small"))
        head.addLayout(heading, 1)
        self.route = label("检查连接中", "route")
        head.addWidget(self.route)
        layout.addLayout(head)

        self.stats = {}
        self.buttons = {}
        cards = QHBoxLayout()
        cards.setSpacing(12)
        for source in ("laptop", "desktop"):
            card, body = panel("card", 16, 9)
            head = QHBoxLayout()
            head.addWidget(mark(source, int(source == "laptop"), 28, 17))
            head.addWidget(label(zj.DIRECTION[source], "strong"), 1)
            body.addLayout(head)
            body.addSpacing(2)
            cells = []
            for title in ("新增对话", "补入消息", "其他新增", "改写已有记录", "移除目标端记录"):
                line = QHBoxLayout()
                line.addWidget(label(title, "sub"), 1)
                cell = label("—", "strong")
                line.addWidget(cell)
                cells.append(cell)
                body.addLayout(line)
            self.stats[source] = cells
            body.addStretch()
            body.addSpacing(3)
            go = button("预览覆盖" + LABEL[zj.PEER[source]], "", "primary")
            go.setAutoDefault(False)
            go.clicked.connect(lambda _=False, side=source: self.apply(side))
            go.setEnabled(False)
            self.buttons[source] = go
            body.addWidget(go)
            cards.addWidget(card, 1)
        layout.addLayout(cards, 1)
        self.bar = FlowBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        layout.addWidget(self.bar)
        self.status = label("", "strong")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.check = button("重新检查", "scan")
        self.check.clicked.connect(self.preview)
        self.dismiss = button("关闭")
        self.dismiss.clicked.connect(self.reject)
        actions.addWidget(self.check)
        actions.addStretch()
        actions.addWidget(self.dismiss)
        self.dismiss.setDefault(True)
        self.check.setAutoDefault(False)
        layout.addLayout(actions)
        recolor_buttons(self)

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():
            self.preview()

    def preview(self):
        if not self.work:
            self.plan = None
            for cells in self.stats.values():
                for cell in cells:
                    cell.setText("—")
                    cell.setStyleSheet("")
            self.run(zj.preview)

    def apply(self, source):
        plan = self.plan
        if self.work or not plan or not self.buttons[source].isEnabled():
            return
        if confirm_overwrite(self, source, plan):
            self.run(lambda session, _: zj.apply(session, plan, source))

    def run(self, action):
        for control in (self.check, self.dismiss, *self.buttons.values()):
            control.setEnabled(False)
        self.status.setStyleSheet("")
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
        plan, error = result
        self.route.setText((plan.get("route") or "仅本机") if plan else "待检查")
        if error or not plan or plan["issues"]:
            self.plan = None
            for cells in self.stats.values():
                for cell in cells:
                    cell.setText("—")
            if plan and plan.get("completed"):
                error = "目标端已写入，未能复查两端，请重新检查。"
            if not error and plan:
                error = "  ".join(LABEL[side] + " " + msg for side, msg in plan["issues"].items())
            self.status.setText(error or "未能检查知己，请重试。")
            return

        self.plan = plan
        for source in SIDES:
            summary = plan["directions"][source]
            threads = summary["counts"]["对话"][0]
            messages = summary["counts"]["消息"][0]
            added, changed, removed = summary["totals"]
            fields = (threads, messages, added - threads - messages, changed, removed)
            for cell, count, unit in zip(
                self.stats[source], fields, ("段", "条", "项", "项", "项")
            ):
                cell.setText(f"{count} {unit}")
            self.stats[source][-1].setStyleSheet(f"color:#{tone(5)[0]}" if removed else "")
            self.buttons[source].setEnabled(bool(plan["changes"]))
        if plan["changes"]:
            text = "请选择要保留的来源，另一台电脑将按它更新。"
            if plan.get("completed"):
                text = "已按确认的版本覆盖，期间又有新变化。"
            elif all(not any(d["totals"]) for d in plan["directions"].values()):
                text = "两端内容一致，仅有删除标记不同。"
            for source in SIDES:
                removed = plan["directions"][source]["totals"][2]
                if removed and not plan["views"][source]["groups"]:
                    target = LABEL[zj.PEER[source]]
                    text = f"{LABEL[source]}没有记录。以它为准将清空{target}全部 {removed} 项知己记录。"
                    self.status.setStyleSheet(f"color:#{tone(5)[0]}")
                    break
        elif plan.get("completed"):
            text = f"{zj.DIRECTION[plan['completed']]}  ·  已覆盖，两端知己记录一致。"
            dissolve(self.route)
        else:
            text = "两端知己记录已一致。"
        self.status.setText(text)

    def reject(self):
        if not self.work:
            super().reject()

    def closeEvent(self, event):
        if self.work:
            event.ignore()
        else:
            super().closeEvent(event)
