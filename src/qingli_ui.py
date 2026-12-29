"""Manual-only QingLi dialog. Fetch details only for user-requested conflict review."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import qingli_sync as calendar
from appearance import button, label, mark, panel, recolor_buttons, tone
from cx_dialog import Work
from motion import FlowBar, dissolve
from qingli_calendar import ANNIVERSARY
from sync import LABEL

DELETED = {"已删除日程", "已清除纪念日", "已删除"}


def comparison(uid, versions):
    # The worker sends human-readable summaries only. Keep unfamiliar formats intact.
    lines = [text.split("\n") for text in versions]
    if any(text in DELETED for text in versions):
        return lines, set(), "删除与保留"
    changed = {
        i
        for i in range(max(map(len, lines)))
        if len({v[i] if i < len(v) else None for v in lines}) > 1
    }
    if not changed:
        return lines, changed, "摘要相同，请在晴历中核对"
    if uid == ANNIVERSARY:
        fields = "纪念日日期"
    elif all(len(v) == 4 and v[3].startswith("完成日期") for v in lines):
        names = ["标题", "时间", "日程选项", "完成日期"]
        properties = [v[2].split(" · ") for v in lines]
        if all(len(v) == 4 for v in properties):
            parts = ("类型", "分类", "重复", "提醒")
            names[2] = "、".join(parts[i] for i, (a, b) in enumerate(zip(*properties)) if a != b)
        fields = "、".join(names[i] for i in sorted(changed))
    else:
        fields = "、".join(f"第 {i + 1} 行" for i in sorted(changed))
    return lines, changed, "不同项  ·  " + fields


class ReviewDialog(QDialog):
    """Let the owner choose each divergent agenda item; no default choice."""

    def __init__(self, parent, details):
        super().__init__(parent)
        self.setWindowTitle("晴历  ·  核对冲突")
        self.resize(680, min(600, 134 + 172 * len(details["desktop"])))
        self.groups = {}
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        self.progress = label("", "strong")
        v.addWidget(self.progress)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 6, 8, 6)
        for i, uid in enumerate(details["desktop"], 1):
            item, stack = panel("card", 12, 6)
            rows.addWidget(item)
            texts = [details[side][uid] for side in calendar.SIDES]
            lines, changed, difference = comparison(uid, texts)
            kind = "恋爱纪念日" if uid == ANNIVERSARY else "日程与待办"
            title = label(f"{i}   {kind}     {difference}", "strong")
            title.setWordWrap(True)
            stack.addWidget(title)
            versions = QHBoxLayout()
            stack.addLayout(versions)
            group = QButtonGroup(self)
            self.groups[uid] = group
            for idx, side in enumerate(calendar.SIDES):
                col = QVBoxLayout()
                versions.addLayout(col, 1)
                deleted = texts[idx] in DELETED
                action = f"保留删除结果（{LABEL[side]}）" if deleted else f"保留{LABEL[side]}版本"
                pick = QRadioButton(action)
                pick.setAccessibleDescription(texts[idx])
                group.addButton(pick, idx)
                col.addWidget(pick)
                for line, value in enumerate(lines[idx]):
                    highlight = deleted or line in changed
                    description = label(value, "strong" if highlight else "sub")
                    if highlight:
                        fg, bg = tone(5 if deleted else 1)
                        description.setStyleSheet(
                            f"color:#{fg};background:#{bg};padding:3px;border-radius:4px"
                        )
                    description.setWordWrap(True)
                    description.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    col.addWidget(description)
                col.addStretch()
            group.idToggled.connect(self.update_button)
        rows.addStretch()
        area.setWidget(body)
        v.addWidget(area, 1)
        actions = QHBoxLayout()
        actions.addWidget(label("返回后点击「同步晴历」才会写入。", "small"))
        actions.addStretch()
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.accept_btn = button("确认选择", "check", "primary")
        self.update_button()
        self.accept_btn.clicked.connect(self.accept)
        actions.addWidget(self.accept_btn)
        v.addLayout(actions)
        recolor_buttons(self)

    def update_button(self):
        total = len(self.groups)
        remaining = sum(group.checkedId() < 0 for group in self.groups.values())
        self.progress.setText(
            f"共 {total} 处冲突    ·    已选 {total - remaining}    ·    待选择 {remaining}"
        )
        self.accept_btn.setEnabled(remaining == 0)

    def choices(self):
        return {
            uid: calendar.SIDES[group.checkedId()]
            for uid, group in self.groups.items()
            if group.checkedId() >= 0
        }


class QingLiDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("TwinSync  ·  晴历同步")
        self.setMinimumWidth(510)
        self.resize(600, 464)
        self.work = self.plan = None
        self.phone_changed = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)

        head = QHBoxLayout()
        head.addWidget(mark("calendar", 1, 40, 22))
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(label("晴历同步", "h"))
        heading.addWidget(label("手动合并两端的日程、纪念日和周期记录", "small"))
        head.addLayout(heading, 1)
        self.route = label("检查连接中", "route")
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
            body.addWidget(status)
            self.cards[side] = status
            devices.addWidget(card, 1)
        layout.addLayout(devices, 1)
        categories, row = panel("panel", 12, 10, False)
        self.counters = {}
        for key, name in calendar.LABELS.items():
            col = QVBoxLayout()
            col.setSpacing(4)
            col.addWidget(label(name, "small"), 0, Qt.AlignHCenter)
            self.counters[key] = label("—", "strong")
            self.counters[key].setAlignment(Qt.AlignCenter)
            col.addWidget(self.counters[key], 0, Qt.AlignHCenter)
            row.addLayout(col, 1)
        layout.addWidget(categories)
        from qingli_phone_ui import PhonePanel

        self.phone = PhonePanel(self)
        self.phone.written.connect(self.phone_write)
        layout.addWidget(self.phone)
        self.bar = FlowBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        layout.addWidget(self.bar)
        self.status = label("", "strong")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        note = label("天气、城市、生日、照片和个人设置只留在本机。", "small")
        note.setWordWrap(True)
        layout.addWidget(note)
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

    def showEvent(self, event):
        super().showEvent(event)
        self.phone.begin()

    def hideEvent(self, event):
        self.phone.stop()
        super().hideEvent(event)

    def phone_write(self):
        if not self.isVisible():
            return
        if self.work:
            self.phone_changed = True
        else:
            self.preview()

    def preview(self):
        if not self.work:
            self.plan = None
            self.choices = {}
            self.go.setText("同步晴历")
            for status in self.cards.values():
                status.setText("正在检查…")
            for counter in self.counters.values():
                counter.setText("—")
            self.run(calendar.preview)

    def apply(self):
        plan = self.plan
        if self.work or not plan or not any(plan["pending"].values()):
            return
        if set(self.choices) != set(plan["conflicts"]):
            self.run(lambda session, _: calendar.details(session, plan), compare=True)
        else:
            self.run(lambda session, _: calendar.apply(session, plan, self.choices))

    def run(self, action, compare=False):
        self.comparing = compare
        if self.plan is not None and self.phone.session:
            self.phone.stop()
        self.phone.setEnabled(self.plan is None)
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
        self.phone.setEnabled(True)
        if self.phone_changed:
            self.phone_changed = False
            self.preview()
            return
        self.check.setEnabled(True)
        self.dismiss.setEnabled(True)
        data, error = result
        if error or not data:
            self.plan = None
            self.route.clear()
            self.go.setText("同步晴历")
            for card in self.cards.values():
                card.setText("待重新检查")
            for counter in self.counters.values():
                counter.setText("—")
            self.status.setText(error or "未能检查晴历，请重试")
            return
        if self.comparing:
            dialog = ReviewDialog(self, data)
            if dialog.exec():
                self.choices = dialog.choices()
            dialog.deleteLater()
        else:
            self.plan = data
            self.choices = {}
        plan = self.plan
        self.route.setText(plan["route"] or "仅本机")
        for side, card in self.cards.items():
            count = plan["pending"].get(side)
            if count is None:
                card.setText("暂不可用")
            elif count:
                card.setText(f"待接收 {count} 项更新")
            else:
                card.setText("无需接收更新")
        conflicts = plan["conflicts"]
        anniversary = int(ANNIVERSARY in conflicts)
        per_kind = {"anniversary": anniversary, "agenda": len(conflicts) - anniversary}
        for kind, counter in self.counters.items():
            count = plan["counts"].get(kind, 0)
            if ("cycle" if kind == "cycle" else "calendar") in plan["issues"]:
                counter.setText("已跳过")
            else:
                value = f"{count} 项更新" if count else "已一致"
                if n := per_kind.get(kind):
                    state = "已选择" if self.choices else "待确认"
                    value += f"\n{n} 处冲突{state}"
                counter.setText(value)
        pending = any(plan["pending"].values())
        self.go.setText("同步晴历")
        if not plan["pending"]:
            text = ""
        elif "completed" in plan:
            text = f"已合并 {plan['completed']} 项更新。"
            if plan.get("conflict"):
                text += "周期记录有不同版本，请在晴历中核对。"
        elif plan["conflicts"] and not self.choices:
            text = f"有 {len(plan['conflicts'])} 处冲突，请先选择要保留的版本。"
            self.go.setText(f"核对冲突（{len(conflicts)}）")
        elif self.choices:
            text = "已选好保留版本，点击「同步晴历」确认写入。"
        elif pending:
            text = "点击「同步晴历」合并两端的新增、修改和删除。"
        else:
            text = "可同步的记录已一致。" if plan["issues"] else "两端记录已一致。"
        warnings = []
        for group, errors in plan["issues"].items():
            kind = "周期" if group == "cycle" else "日程和纪念日"
            for side, reason in errors.items():
                message = (
                    LABEL[side]
                    + " · "
                    + (kind + " · " if not reason.startswith("未连接") else "")
                    + reason
                )
                if message not in warnings:
                    warnings.append(message)
        self.status.setText("\n".join(([text] if text else []) + warnings))
        self.go.setEnabled(pending)
        if "completed" in plan and not warnings and not pending and not plan.get("conflict"):
            dissolve(self.route)

    def reject(self):
        if not self.work:
            super().reject()

    def closeEvent(self, event):
        if self.work:
            event.ignore()
        else:
            super().closeEvent(event)
