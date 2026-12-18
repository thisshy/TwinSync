"""Review only explicit file or chat decisions, outside automatic sync."""

import threading
import time

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QProgressBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

import manual_sync as manual
from appearance import Picker, button, label, mark, panel, recolor_buttons, tone
from cx_dialog import Work
from sync import LABEL, size
from sync_confirmation import confirm_sync


class ManualDialog(QDialog):
    def __init__(self, parent, scope, chat=False):
        super().__init__(parent)
        self.scope = list(scope)
        self.changed_data = False
        self.busy = False
        self.snapshot = None
        self.items = {}
        self.setWindowTitle("TwinSync  ·  手动同步")
        self.resize(1100, 700)
        self.setMinimumSize(910, 580)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        head = QHBoxLayout()
        layout.addLayout(head)
        head.addWidget(mark("sync", 0, 40, 22))
        head.addWidget(label("手动同步", "h"))
        self.chats_only = chat
        self.kind = Picker()
        self.kind.addItem("普通文件", "files")
        self.kind.addItem("Codex 聊天", "chats")
        self.kind.setCurrentIndex(int(chat))
        self.kind.currentIndexChanged.connect(self.preview)
        head.addWidget(self.kind)
        head.addStretch()
        self.scan = button("重新扫描", "scan")
        self.scan.clicked.connect(self.preview)
        head.addWidget(self.scan)
        self.go = button("执行所选操作", "sync", "primary")
        self.go.clicked.connect(self.apply)
        head.addWidget(self.go)
        self.hint = label("", "sub")
        self.hint.setTextFormat(Qt.PlainText)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.tools, bar = panel("toolbar", 9, 8, False)
        layout.addWidget(self.tools)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索名称或路径")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_rows)
        bar.addWidget(self.search, 1)
        bar.addWidget(label("批量设置可见项", "small"))
        for side in LABEL:
            btn = button(LABEL[side] + " → " + LABEL[manual.PEER[side]])
            btn.setToolTip("只勾选来源端存在的可见项，目标独有项保留，删除须单独勾选")
            btn.clicked.connect(lambda _, s=side: self.batch(s))
            bar.addWidget(btn)
        clear = button("清空选择")
        clear.clicked.connect(lambda: self.batch(""))
        bar.addWidget(clear)
        tree = self.tree = QTreeWidget()
        tree.setHeaderLabels(["名称", "台式机", "笔记本", "操作"])
        tree.setUniformRowHeights(True)
        tree.setStyleSheet("QTreeWidget::item { height: 40px; }")
        tree.itemCollapsed.connect(lambda _: self.count())
        tree.itemExpanded.connect(lambda _: self.count())
        tree.setIndentation(17)
        tree.setAllColumnsShowFocus(True)
        tree.setSelectionMode(QTreeWidget.NoSelection)
        tree.header().setStretchLastSection(False)
        tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col, width in [(1, 169), (2, 169), (3, 201)]:
            tree.setColumnWidth(col, width)
        tree.itemChanged.connect(self.ticked)
        layout.addWidget(tree, 1)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        layout.addWidget(self.bar)
        self.info = label("", "strong")
        self.info.setTextFormat(Qt.PlainText)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        foot = QHBoxLayout()
        layout.addLayout(foot)
        self.wait = QCheckBox("等待需写入的设备退出 Codex 后继续")
        self.wait.setChecked(True)
        foot.addWidget(self.wait)
        self.note = label("", "small")
        foot.addWidget(self.note)
        foot.addStretch()
        self.stop = button("取消同步")
        self.stop.clicked.connect(self.cancel_run)
        foot.addWidget(self.stop)
        self.close_btn = button("关闭")
        self.close_btn.clicked.connect(self.reject)
        foot.addWidget(self.close_btn)
        self.find = QShortcut(QKeySequence.Find, self)
        self.find.activated.connect(self.search.setFocus)
        self.refresh = QShortcut(QKeySequence("F5"), self)
        self.refresh.activated.connect(self.preview)
        self.set_busy(False)
        self.wait.setVisible(chat)
        recolor_buttons(self)
        QTimer.singleShot(0, self, self.preview)

    def set_busy(self, busy):
        self.busy = busy
        for w in (self.kind, self.scan, self.tools, self.tree, self.wait, self.close_btn):
            w.setEnabled(not busy)
        self.kind.setEnabled(not busy and not self.chats_only)
        self.go.setEnabled(False)
        self.go.setText("执行所选操作")
        self.bar.setVisible(busy)
        self.bar.setRange(0, 0)
        self.stop.hide()

    def run(self, fn, applying=False):
        self.set_busy(True)
        self.applying = applying
        self.stop.setEnabled(True)
        self.stop.setVisible(applying)
        self.note.clear()
        self.work = Work(fn)
        self.work.note.connect(self.info.setText)
        self.work.waiting.connect(self.info.setText)
        self.work.progress.connect(self.progress)
        self.work.result.connect(self.finished_work)
        self.work.start()

    def progress(self, data):
        sent, total, rate = data
        if total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(min(1000, int(1000 * sent / total)))
            self.note.setText(f"{size(sent)} / {size(total)}   {size(rate)}/s")

    def preview(self, *_):
        if self.busy:
            return
        self.snapshot = None
        self.items.clear()
        self.tree.clear()
        self.search.clear()
        kind = self.kind.currentData()
        chat = kind == "chats"
        self.wait.setVisible(chat)
        scope = (
            "近 14 天主对话，随来源同步项目归属"
            if chat
            else "普通文件 · " + ("、".join(self.scope) or "全部目录")
        )
        self.hint.setToolTip(scope)
        if len(scope) > 62:
            scope = scope[:59] + "…"
        self.hint.setText(
            scope + "    ·    仅执行勾选项，可用旧版本覆盖新版。删除需逐项勾选，不操作 Git。"
        )
        self.info.setStyleSheet("")
        self.info.setText("正在读取两端差异…")
        self.run(lambda session, _: manual.scan(session, kind, self.scope))

    def finished_work(self, result):
        data, error = result
        self.work.wait()
        self.set_busy(False)
        self.note.clear()
        if error:
            self.info.setText("已取消等待，未执行本次操作。" if error == "cancelled" else error)
            if error == "cancelled":
                self.count()
                self.note.setText("已取消等待")
            else:
                self.snapshot = None
                self.items.clear()
                self.tree.clear()
            return
        self.show_plan(data)
        if self.applying:
            self.note.setText("已执行并复查")

    def show_plan(self, data):
        self.snapshot = None
        self.items.clear()
        self.tree.clear()
        self.search.clear()
        self.groups = {}
        self.snapshot = data
        with QSignalBlocker(self.tree):
            for label_text, sides in (
                ("双方都有", set(LABEL)),
                ("仅台式机", {manual.D}),
                ("仅笔记本", {manual.L}),
            ):
                keys = [k for k, row in data["rows"].items() if set(row["meta"]) == sides]
                if not keys:
                    continue
                root = QTreeWidgetItem(self.tree, [label_text + f"    ·    {len(keys)} 项"])
                self.groups[label_text] = (root, keys)
                root.setFirstColumnSpanned(True)
                root.setExpanded(True)
                root.setBackground(0, QColor("#" + tone(4)[1]))
                font = root.font(0)
                font.setBold(True)
                root.setFont(0, font)
                for key in keys:
                    self.add_row(root, key, data["rows"][key])
        self.count()

    def add_row(self, root, key, row):
        values = []
        tips = []
        for s in LABEL:
            meta = row["meta"].get(s)
            if meta is None:
                values.append("—")
                continue
            if self.snapshot["kind"] == "files":
                date, n = meta[2] / 1e9, meta[1]
                extra = ""
            else:
                date, n = meta["date"], meta["bytes"]
                extra = f" · {meta['count']} 轮 · {meta['project'] or '无项目'} · {meta['title']}"
            stamp = time.localtime(date)
            values.append(time.strftime("%m-%d %H:%M", stamp) + "  " + size(n))
            tips.append(
                LABEL[s]
                + "  "
                + time.strftime("%Y-%m-%d %H:%M:%S", stamp)
                + " · "
                + size(n)
                + extra
            )
        name = ("仅归属 · " if row.get("project_only") else "") + row["title"]
        item = QTreeWidgetItem(root, [name, *values, ""])
        item.setCheckState(0, Qt.Unchecked)
        tooltip = "\n".join(
            [name, *tips, key] if self.snapshot["kind"] == "chats" else [name, *tips]
        )
        for i in range(3):
            item.setToolTip(i, tooltip)
        item.setData(0, Qt.UserRole, key)
        pick = Picker()
        pick.addItem("选择操作", "")
        for code in row["copies"]:
            pick.addItem(manual.caption(code), code)
        for s in row["meta"]:
            code = "drop_" + s
            pick.addItem(manual.caption(code), code)
            pick.setItemData(pick.count() - 1, QColor("#c43737"), Qt.ForegroundRole)
        pick.setFixedHeight(34)
        self.tree.setItemWidget(item, 3, pick)
        self.items[key] = (item, pick)
        pick.currentIndexChanged.connect(lambda _: self.decide(key))

    def decide(self, key):
        item, pick = self.items[key]
        code = pick.currentData()
        for key_code in manual.REMOVE:
            idx = pick.findData(key_code)
            if idx >= 0:
                pick.setItemText(idx, manual.caption(key_code))
        with QSignalBlocker(self.tree):
            item.setCheckState(0, Qt.Checked if code else Qt.Unchecked)
        self.count()

    def ticked(self, item, col):
        if col == 0 and item.checkState(0) == Qt.Checked:
            key = item.data(0, Qt.UserRole)
            if key in self.items and not self.items[key][1].currentData():
                pick = self.items[key][1]
                pick.setFocus()
                pick.showPopup()
        self.count()

    def filter_rows(self, *_):
        if not self.snapshot:
            return
        term = self.search.text().strip().casefold()
        for group, keys in self.groups.values():
            for k in keys:
                item, _ = self.items[k]
                item.setHidden(term not in item.text(0).casefold())
            group.setHidden(all(self.items[k][0].isHidden() for k in keys))
        self.count()

    def batch(self, side):
        with QSignalBlocker(self.tree):
            for k, (item, pick) in self.items.items():
                if side and (item.isHidden() or not item.parent().isExpanded()):
                    continue
                row = self.snapshot["rows"][k]
                select = side in row["copies"]
                code = (
                    side
                    if select
                    else ("drop_" + manual.PEER[side] if side and side not in row["meta"] else "")
                )
                with QSignalBlocker(pick):
                    pick.setCurrentIndex(pick.findData(code))
                item.setCheckState(0, Qt.Checked if select else Qt.Unchecked)
        self.count()

    def choices(self):
        return {
            k: p.currentData()
            for k, (i, p) in self.items.items()
            if i.checkState(0) == Qt.Checked and p.currentData()
        }

    def count(self):
        if self.busy or not self.snapshot:
            return
        selected = self.choices()
        pending = 0
        hidden = 0
        for k, (item, pick) in self.items.items():
            action = selected.get(k)
            if action and (item.isHidden() or not item.parent().isExpanded()):
                hidden += 1
            if not action and item.checkState(0) == Qt.Checked:
                pending += 1
            danger = action in manual.REMOVE
            code = pick.currentData()
            if code in manual.REMOVE:
                desc = (
                    manual.caption(code) if danger else "勾选删除 · " + LABEL[manual.REMOVE[code]]
                )
                if pick.currentText() != desc:
                    with QSignalBlocker(pick):
                        pick.setItemText(pick.currentIndex(), desc)
            if bool(pick.property("danger")) != danger:
                pick.setProperty("danger", danger)
                pick.setStyleSheet("QComboBox {color:#c43737;font-weight:600;}" if danger else "")
        n = len(selected)
        counts = [
            f"{manual.caption(a)} {list(selected.values()).count(a)} 项"
            for a in LABEL
            if a in selected.values()
        ]
        deletes = sum(a in manual.REMOVE for a in selected.values())
        if deletes:
            counts.append(f"永久删除 {deletes} 项")
        if hidden:
            counts.append(f"含隐藏 {hidden} 项")
        if pending:
            counts.append(f"{pending} 项待选操作")
        if self.snapshot["skipped"]:
            counts.append(f"跳过 {self.snapshot['skipped']} 项")
        self.info.setText(
            "    ·    ".join(counts)
            or ("选择一行的操作，或批量指定来源。" if self.items else "当前范围没有可处理的差异。")
        )
        self.info.setStyleSheet("color:#c43737" if deletes else "")
        self.go.setText(f"执行所选操作（{n}）")
        self.go.setEnabled(bool(n) and not pending)

    def apply(self):
        choices = self.choices()
        if self.busy or not choices or not self.go.isEnabled():
            return
        snap = self.snapshot
        wait = self.wait.isChecked()
        details = []
        deletes = []
        dual = False
        for k, a in choices.items():
            row = snap["rows"][k]
            name = row["title"]
            if snap["kind"] == "chats":
                name += " · " + k[-8:]
            line = manual.caption(a) + " · " + name
            details.append(line)
            if a in manual.REMOVE:
                deletes.append(line)
                dual |= len(row["meta"]) == 2
        msg = [self.info.text(), "指定来源优先，即使版本更旧。覆盖和删除均不留备份。"]
        if dual:
            msg.append("只删除指定设备上的副本。另一端仍有副本时，后续自动同步可能重新补回。")
        need = manual.receivers(snap["kind"], choices)
        if need:
            msg.append(
                ("等待退出后继续，请退出" if wait else "请先退出")
                + "、".join(LABEL[s] for s in sorted(need))
                + "的 Codex。"
            )
        if not confirm_sync(
            self,
            "确认手动同步",
            f"执行所选的 {len(choices)} 项操作？",
            "\n".join(msg),
            details,
            deletes,
            True,
        ):
            return
        self.changed_data = True
        self.cancel = threading.Event()
        self.run(
            lambda s, notify: manual.execute(s, snap, choices, wait, self.cancel, notify), True
        )

    def cancel_run(self):
        self.cancel.set()
        self.stop.setEnabled(False)
        self.info.setText("正在停止，已完成的操作保留。")

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)
